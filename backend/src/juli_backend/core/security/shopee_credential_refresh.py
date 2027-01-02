"""One guarded door for refreshing a Shopee grant, every app (spec v3 §6.1 row 2, ADR-081).

The Shopee twin of ``credential_refresh.refresh_credential``, with the same contract:

- an advisory lock per grant (``shopee_grant:<id>``, Postgres session-level, on a connection
  dedicated to the lock), so two workers refreshing one grant make ONE vendor call;
- the new single-use refresh token is committed BEFORE the lock is released;
- never raises on a vendor failure: a transient answer (busy, transport) leaves the grant as
  it was, any other refusal marks it ``needs_reauth`` (the seller connects again);
- each grant is refreshed with ITS OWN app's partner key (``auth_for_app(app, environment)``);
  one app's grant is never read or written by another app's refresh.

``core`` may not import ``integrations`` (``.importlinter.toml``), so the vendor call is the
:class:`ShopeeTokenRefresher` protocol (``integrations.shopee.ShopeeAuth`` satisfies it) and
errors are classified by their ``transient`` attribute, which every ``ShopeeError`` carries.

Shopee: access token 4 h (the old one stays valid 5 min after a refresh); refresh token 30 days,
single use. ``REFRESH_BUFFER`` = 1 h, shared with the beat's scan (spec v3 §6.3).
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.security.credential_refresh import (
    RefreshStatus,
    _release_advisory_lock,
    _try_advisory_lock,
)
from juli_backend.database.exceptions import NotFound
from juli_backend.database.tenant_context import reapply_shop_scope
from juli_backend.models.shopee_credentials import ShopeeCredential
from juli_backend.repositories._base import utc_now_naive
from juli_backend.repositories.shopee_credentials import ShopeeCredentialRepo, open_tokens

logger = logging.getLogger(__name__)

REFRESH_BUFFER = timedelta(hours=1)
_LOCK_POLL_INTERVAL_SECONDS = 0.1
_LOCK_POLL_TIMEOUT_SECONDS = 2.0

_NEEDS_REAUTH_MESSAGE = (
    "Shopee refused the refresh token for this grant; the seller connects the app again "
    "(Cài đặt > Kết nối Shopee)."
)


class ShopeeTokenRefresher(Protocol):
    """Structural counterpart of ``integrations.shopee.auth.ShopeeAuth``."""

    def refresh_access_token(
        self, refresh_token: str, shopee_shop_id: int
    ) -> Mapping[str, Any]: ...


#: ``(app, environment)`` -> that app's refresher, or ``None`` when its partner env is unset
AuthForApp = Callable[[str, str], ShopeeTokenRefresher | None]


@dataclass(frozen=True)
class ShopeeRefreshOutcome:
    grant: ShopeeCredential
    status: RefreshStatus
    error: Exception | None = None


def _log_extra(grant: ShopeeCredential) -> dict[str, str]:
    """Identifiers only, never token material."""
    return {"shop_id": str(grant.shop_id), "grant_id": str(grant.id), "shopee_app": grant.app}


async def _fetch(session: AsyncSession, grant_id: uuid.UUID) -> ShopeeCredential:
    grant = await session.get(ShopeeCredential, grant_id, populate_existing=True)
    if grant is None:
        raise NotFound(f"Shopee grant {grant_id} not found")
    return grant


async def _settle(session: AsyncSession, shop_id: uuid.UUID) -> None:
    await session.commit()
    await reapply_shop_scope(session, shop_id)


def _lock_key(grant: ShopeeCredential) -> str:
    return f"shopee_grant:{grant.id}"


async def _poll_for_refresh(
    session: AsyncSession, grant_id: uuid.UUID, baseline: datetime, shop_id: uuid.UUID
) -> ShopeeCredential | None:
    """Lock loser: wait briefly for the winner's commit instead of a second vendor call."""
    deadline = time.monotonic() + _LOCK_POLL_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        await asyncio.sleep(_LOCK_POLL_INTERVAL_SECONDS)
        current = await _fetch(session, grant_id)
        await _settle(session, shop_id)
        if current.access_expires_at != baseline:
            return current
    return None


async def refresh_shopee_grant(
    session: AsyncSession,
    grant_id: uuid.UUID,
    *,
    auth_for_app: AuthForApp,
    force: bool = False,
) -> ShopeeRefreshOutcome:
    """Refresh one grant; see the module docstring. Run inside the grant's shop scope."""
    grant = await _fetch(session, grant_id)
    shop_id = grant.shop_id
    baseline = grant.access_expires_at
    is_fresh = not force and baseline > utc_now_naive() + REFRESH_BUFFER
    await _settle(session, shop_id)
    if is_fresh:
        return ShopeeRefreshOutcome(grant=open_tokens(grant), status=RefreshStatus.FRESH)

    auth = auth_for_app(grant.app, grant.environment)
    if auth is None:
        logger.warning("shopee_grant_refresh_not_configured", extra=_log_extra(grant))
        return ShopeeRefreshOutcome(grant=open_tokens(grant), status=RefreshStatus.TRANSIENT)

    lock_key = _lock_key(grant)
    acquired, lock_conn = await _try_advisory_lock(session, lock_key)
    if not acquired:
        winner = await _poll_for_refresh(session, grant_id, baseline, shop_id)
        if winner is not None:
            return ShopeeRefreshOutcome(grant=open_tokens(winner), status=RefreshStatus.REFRESHED)
        current = await _fetch(session, grant_id)
        await _settle(session, shop_id)
        return ShopeeRefreshOutcome(grant=open_tokens(current), status=RefreshStatus.LOCKED)

    try:
        current = await _fetch(session, grant_id)
        await _settle(session, shop_id)
        if current.access_expires_at != baseline:
            return ShopeeRefreshOutcome(grant=open_tokens(current), status=RefreshStatus.REFRESHED)
        if current.status != "active":
            return ShopeeRefreshOutcome(grant=current, status=RefreshStatus.NEEDS_REAUTH)
        opened = open_tokens(current)
        refresh_token = opened.refresh_token
        shopee_shop_id = opened.shopee_shop_id
        # No transaction is open here: the HTTP call never holds a pooled DB connection.
        try:
            data = await asyncio.to_thread(auth.refresh_access_token, refresh_token, shopee_shop_id)
        except Exception as exc:  # classified by `.needs_reauth`, never re-raised
            return await _vendor_failure(session, opened, exc)

        new_access = data.get("access_token")
        new_refresh = data.get("refresh_token")
        expire_in = data.get("expire_in")
        if not new_access or not new_refresh or not isinstance(expire_in, int) or expire_in <= 0:
            # Refuse to invent an expiry or keep a half pair (ADR-081 decision 3).
            logger.warning("shopee_grant_refresh_incomplete_response", extra=_log_extra(opened))
            return ShopeeRefreshOutcome(grant=opened, status=RefreshStatus.TRANSIENT)

        now = utc_now_naive()
        updated = await ShopeeCredentialRepo(session).mark_refreshed(
            grant_id,
            str(new_access),
            str(new_refresh),
            now + timedelta(seconds=expire_in),
            refreshed_at=now,
        )
        await _settle(session, shop_id)
        logger.info(
            "shopee_grant_refreshed",
            extra={**_log_extra(updated), "shopee_request_id": data.get("request_id")},
        )
        return ShopeeRefreshOutcome(grant=updated, status=RefreshStatus.REFRESHED)
    finally:
        await _release_advisory_lock(lock_conn, lock_key)


async def _vendor_failure(
    session: AsyncSession, grant: ShopeeCredential, exc: Exception
) -> ShopeeRefreshOutcome:
    extra = {
        **_log_extra(grant),
        "error_type": type(exc).__name__,
        "shopee_error": getattr(exc, "error", None),
        "shopee_request_id": getattr(exc, "request_id", None),
    }
    if getattr(exc, "needs_reauth", False) is not True:
        # Only Shopee refusing the grant (an auth error after the client's one retry, or an
        # invalid refresh token) ends it. A bug, the network, a busy vendor or any other
        # answer keeps the grant active with its tokens; the next beat retries. The log
        # carries the error type and Shopee's code / request id, never the exception text.
        logger.warning("shopee_grant_refresh_transient", extra=extra)
        return ShopeeRefreshOutcome(grant=grant, status=RefreshStatus.TRANSIENT, error=exc)
    shop_id = grant.shop_id
    updated = await ShopeeCredentialRepo(session).mark_needs_reauth(grant.id, _NEEDS_REAUTH_MESSAGE)
    await _settle(session, shop_id)
    logger.error("shopee_grant_refresh_needs_reauth", extra=extra)
    return ShopeeRefreshOutcome(grant=updated, status=RefreshStatus.NEEDS_REAUTH, error=exc)


@dataclass(frozen=True)
class ActiveGrant:
    """One active grant as the cross-shop jobs see it: identifiers and dates, no token."""

    grant_id: uuid.UUID
    shop_id: uuid.UUID
    app: str
    environment: str
    access_expires_at: datetime
    grant_expires_at: datetime | None
    terms_pending: bool


async def list_active_grants(session: AsyncSession) -> list[ActiveGrant]:
    """Every ACTIVE Shopee grant of every shop, oldest access token first.

    On Postgres through ``enumerate_shopee_grants()`` (SECURITY DEFINER, migration 159: the only
    cross-tenant read, no token column); on SQLite (unit tests, no RLS) the same predicate.
    """
    if session.get_bind().dialect.name == "postgresql":
        rows = (
            await session.execute(
                text(
                    "SELECT out_grant_id, out_shop_id, out_app, out_environment, "
                    "out_access_expires_at, out_grant_expires_at, out_terms_pending "
                    "FROM public.enumerate_shopee_grants()"
                )
            )
        ).all()
    else:
        c = ShopeeCredential
        rows = (
            await session.execute(
                select(
                    c.id,
                    c.shop_id,
                    c.app,
                    c.environment,
                    c.access_expires_at,
                    c.grant_expires_at,
                    c.terms_pending,
                )
                .where(c.status == "active")
                .order_by(c.access_expires_at)
            )
        ).all()
    return [ActiveGrant(*row) for row in rows]


@dataclass(frozen=True)
class GrantProblem:
    """A live-environment Shopee grant of one shop that stops its API pull: ``status`` is not
    ``active`` (``needs_reauth`` / ``revoked``), or the affiliate app still waits on the AMS
    terms (``terms_pending``)."""

    app: str
    status: str
    terms_pending: bool


async def shop_grant_problems(session: AsyncSession, shop_id: uuid.UUID) -> list[GrantProblem]:
    """The shop's live Shopee grants that stop the API pull (the freshness alert, t6a). Read in
    the shop's own scope (tenant-scoped table); sandbox grants are never reported."""
    c = ShopeeCredential
    rows = (
        await session.execute(
            select(c.app, c.status, c.terms_pending)
            .where(
                c.shop_id == shop_id,
                c.environment == "live",
                (c.status != "active") | c.terms_pending.is_(True),
            )
            .order_by(c.app)
        )
    ).all()
    return [GrantProblem(app, status, bool(terms)) for app, status, terms in rows]


async def has_live_shopee_grant(session: AsyncSession, shop_id: uuid.UUID, now: datetime) -> bool:
    """The shop holds an active Shopee API grant that has not expired (``grant_expires_at``
    unset or after ``now``, naive UTC): it can still be polled through the API."""
    return await ShopeeCredentialRepo(session).has_live_grant(shop_id, now)
