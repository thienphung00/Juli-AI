"""Celery: keep every Shopee grant fresh, and clear AMS terms when the seller accepted them.

``juli_backend.shopee_credential_refresh`` (queue ``credentials``, beat every 30 min, minutes
11 and 41): every ACTIVE grant whose access token ends within 1 h
(``shopee_credential_refresh.REFRESH_BUFFER``) is refreshed through the one door,
``refresh_shopee_grant``, under its shop's scope, with its own app's partner key. The function
never raises on a vendor failure; any other exception of one row is counted and the loop goes on.

``juli_backend.shopee_ams_terms_probe`` (queue ``credentials``, daily 00:47 UTC = 07:47 VN):
for each ``ams`` grant with ``terms_pending``, ``ams.get_shop_suggested_rate``; a success clears
the flag (spec v3 §6.6 "AMS terms"). Nothing manual after connect (G-AUTO).

A grant whose app has no partner env is skipped (``transient``), so an environment without the
Shopee secrets is a no-op. Enumeration: ``list_active_grants`` (SECURITY DEFINER, no token).
Boundary note: ``workers -> integrations`` is not an edge in ``.importlinter.toml``; the
``ShopeeAuth`` builder and the probe live in ``integrations.shopee`` (core may not import it),
imported here at the package root.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.security import shopee_credential_refresh as refresh
from juli_backend.core.security.credential_refresh import RefreshStatus
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.integrations.shopee import grants as shopee_grants
from juli_backend.repositories._base import utc_now_naive
from juli_backend.workers.celery_app import celery_app
from juli_backend.workers.tasks.database import get_async_database_url

logger = logging.getLogger(__name__)

SHOPEE_REFRESH_TASK = "juli_backend.shopee_credential_refresh"
SHOPEE_AMS_TERMS_TASK = "juli_backend.shopee_ams_terms_probe"

RefreshFn = Callable[..., Awaitable[refresh.ShopeeRefreshOutcome]]
ProbeFn = Callable[..., Awaitable[bool | None]]


@dataclass(frozen=True)
class ShopeeRefreshCycleSummary:
    scanned: int
    refreshed: int
    skipped_locked: int
    failed: int


@dataclass(frozen=True)
class AmsTermsCycleSummary:
    scanned: int
    still_pending: int
    cleared: int
    unknown: int


async def run_shopee_refresh_cycle(
    session: AsyncSession,
    *,
    auth_for_app: refresh.AuthForApp,
    now: datetime | None = None,
    refresh_fn: RefreshFn | None = None,
) -> ShopeeRefreshCycleSummary:
    do_refresh = refresh_fn if refresh_fn is not None else refresh.refresh_shopee_grant
    cutoff = (now or utc_now_naive()) + refresh.REFRESH_BUFFER
    due = [g for g in await refresh.list_active_grants(session) if g.access_expires_at <= cutoff]
    await session.commit()
    refreshed = locked = failed = 0
    for grant in due:
        async with with_shop_scope(session, grant.shop_id):
            try:
                outcome = await do_refresh(session, grant.grant_id, auth_for_app=auth_for_app)
            except Exception:
                failed += 1
                logger.exception(
                    "shopee_refresh_cycle_row_failed", extra={"grant_id": str(grant.grant_id)}
                )
                continue
        if outcome.status is RefreshStatus.LOCKED:
            locked += 1
        elif outcome.status in (RefreshStatus.TRANSIENT, RefreshStatus.NEEDS_REAUTH):
            failed += 1
        else:
            refreshed += 1
    summary = ShopeeRefreshCycleSummary(len(due), refreshed, locked, failed)
    logger.info(
        "shopee_refresh_cycle_complete",
        extra={
            "scanned": summary.scanned,
            "refreshed": summary.refreshed,
            "skipped_locked": summary.skipped_locked,
            "failed": summary.failed,
        },
    )
    return summary


async def run_ams_terms_cycle(
    session: AsyncSession, *, probe: ProbeFn = shopee_grants.probe_ams_terms
) -> AmsTermsCycleSummary:
    pending = [
        g for g in await refresh.list_active_grants(session) if g.app == "ams" and g.terms_pending
    ]
    await session.commit()
    still = cleared = unknown = 0
    for grant in pending:
        shop_id: uuid.UUID = grant.shop_id
        async with with_shop_scope(session, shop_id):
            try:
                result = await probe(session, shop_id, grant.environment)
                await session.commit()
            except Exception:
                result = None
                logger.exception(
                    "shopee_ams_terms_probe_row_failed", extra={"shop_id": str(shop_id)}
                )
        if result is True:
            still += 1
        elif result is False:
            cleared += 1
        else:
            unknown += 1
    summary = AmsTermsCycleSummary(len(pending), still, cleared, unknown)
    logger.info(
        "shopee_ams_terms_cycle_complete",
        extra={
            "scanned": summary.scanned,
            "still_pending": summary.still_pending,
            "cleared": summary.cleared,
            "unknown": summary.unknown,
        },
    )
    return summary


def _session_factory():
    from juli_backend.database.database import ensure_worker_session_factory

    return ensure_worker_session_factory(get_async_database_url())


async def _refresh_async() -> None:
    async with _session_factory()() as session:
        await run_shopee_refresh_cycle(session, auth_for_app=shopee_grants.env_auth_for_app)
        await session.commit()


async def _ams_terms_async() -> None:
    async with _session_factory()() as session:
        await run_ams_terms_cycle(session)
        await session.commit()


@celery_app.task(name=SHOPEE_REFRESH_TASK)
def shopee_credential_refresh() -> None:
    asyncio.run(_refresh_async())


@celery_app.task(name=SHOPEE_AMS_TERMS_TASK)
def shopee_ams_terms_probe() -> None:
    asyncio.run(_ams_terms_async())
