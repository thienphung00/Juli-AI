"""SAPI-C1 A2 / A14 (unit half): the one Shopee refresh function (spec v3 §6.1 row 2, §9, ADR-081).

``refresh_shopee_grant`` refreshes ONE grant with ITS app's partner key, stores the new
single-use refresh token, never raises on a vendor failure, and turns an invalid grant into
``needs_reauth``. The advisory-lock race (two workers, one vendor call) is Postgres-only:
``tests/integration/test_shopee_credentials_pg.py``.

The refresher double binds to the real ``ShopeeAuth.refresh_access_token`` signature
(positional ``refresh_token``, ``shopee_shop_id``), and the errors it raises are the real
integration error classes, so the transient/needs_reauth split is the one production sees.
"""

from __future__ import annotations

import inspect
import logging
from datetime import timedelta

import httpx
import pytest

from juli_backend.core.security import shopee_credential_refresh as scr
from juli_backend.core.security.credential_refresh import RefreshStatus
from juli_backend.integrations.shopee.auth import ShopeeAuth
from juli_backend.integrations.shopee.errors import (
    ShopeeApiError,
    ShopeeAuthError,
    ShopeeBusyError,
    error_from_body,
)
from juli_backend.repositories._base import utc_now_naive
from juli_backend.repositories.shopee_credentials import ShopeeCredentialRepo
from tests.support.builders import make_tenant


@pytest.fixture(autouse=True)
def _token_key(monkeypatch):
    monkeypatch.setenv("TIKTOK_TOKEN_ENCRYPTION_KEY", "unit-test-token-key")


class Refresher:
    def __init__(self, *, error: Exception | None = None, expire_in: int | None = 14400):
        self.calls: list[tuple[str, int]] = []
        self._error = error
        self._expire_in = expire_in

    def refresh_access_token(self, refresh_token: str, shopee_shop_id: int) -> dict:
        self.calls.append((refresh_token, shopee_shop_id))
        if self._error is not None:
            raise self._error
        body = {"access_token": "NEW-ACC", "refresh_token": "NEW-REF", "request_id": "r"}
        if self._expire_in is not None:
            body["expire_in"] = self._expire_in
        return body


def test_the_double_binds_to_the_real_signature():
    real = inspect.signature(ShopeeAuth.refresh_access_token)
    fake = inspect.signature(Refresher.refresh_access_token)
    assert list(real.parameters) == list(fake.parameters)


async def _grant(session, app="erp", *, expires_in=timedelta(minutes=30)):
    _, shop = await make_tenant(session)
    repo = ShopeeCredentialRepo(session)
    grant = await repo.save_grant(
        shop.id,
        app=app,
        environment="sandbox",
        shopee_shop_id=2000002,
        access_token="OLD-ACC",
        refresh_token="OLD-REF",
        access_expires_at=utc_now_naive() + expires_in,
    )
    await session.commit()
    return shop, grant


def _for(refresher, seen=None):
    def auth_for_app(app: str, environment: str):
        if seen is not None:
            seen.append((app, environment))
        return refresher

    return auth_for_app


@pytest.mark.asyncio
async def test_a_due_grant_is_refreshed_and_both_new_tokens_are_stored(session):
    shop, grant = await _grant(session)
    refresher, seen = Refresher(), []
    outcome = await scr.refresh_shopee_grant(session, grant.id, auth_for_app=_for(refresher, seen))
    assert outcome.status is RefreshStatus.REFRESHED
    assert refresher.calls == [("OLD-REF", 2000002)] and seen == [("erp", "sandbox")]
    stored = await ShopeeCredentialRepo(session).active(shop.id, "erp", "sandbox")
    assert stored.access_token == "NEW-ACC" and stored.refresh_token == "NEW-REF"
    assert stored.access_expires_at > utc_now_naive() + timedelta(hours=3)
    assert outcome.grant.access_token == "NEW-ACC"


@pytest.mark.asyncio
async def test_a_fresh_grant_makes_no_vendor_call(session):
    _, grant = await _grant(session, expires_in=timedelta(hours=3))
    refresher = Refresher()
    outcome = await scr.refresh_shopee_grant(session, grant.id, auth_for_app=_for(refresher))
    assert outcome.status is RefreshStatus.FRESH and refresher.calls == []
    assert outcome.grant.access_token == "OLD-ACC"


@pytest.mark.asyncio
async def test_force_refreshes_a_fresh_grant(session):
    _, grant = await _grant(session, expires_in=timedelta(hours=3))
    refresher = Refresher()
    outcome = await scr.refresh_shopee_grant(
        session, grant.id, auth_for_app=_for(refresher), force=True
    )
    assert outcome.status is RefreshStatus.REFRESHED and len(refresher.calls) == 1


@pytest.mark.asyncio
async def test_an_invalid_grant_becomes_needs_reauth_and_never_raises(session):
    shop, grant = await _grant(session)
    # Shopee's own answer for a spent / invalid refresh token, through the one mapping
    invalid = error_from_body(
        {"error": "error_param", "message": "Invalid refresh_token", "request_id": "r1"}, 403
    )
    assert isinstance(invalid, ShopeeAuthError)
    refresher = Refresher(error=invalid)
    outcome = await scr.refresh_shopee_grant(session, grant.id, auth_for_app=_for(refresher))
    assert outcome.status is RefreshStatus.NEEDS_REAUTH
    (row,) = await ShopeeCredentialRepo(session).list_for_shop(shop.id)
    assert row.status == "needs_reauth" and "OLD-REF" not in (row.last_error or "")


@pytest.mark.asyncio
async def test_an_auth_error_after_the_retry_becomes_needs_reauth(session):
    shop, grant = await _grant(session)
    refresher = Refresher(error=ShopeeAuthError("error_auth", "Invalid partner shop", "r9"))
    outcome = await scr.refresh_shopee_grant(session, grant.id, auth_for_app=_for(refresher))
    assert outcome.status is RefreshStatus.NEEDS_REAUTH
    (row,) = await ShopeeCredentialRepo(session).list_for_shop(shop.id)
    assert row.status == "needs_reauth"


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("programming error carrying OLD-REF"),
        httpx.ConnectError("network down"),
        ShopeeApiError("error_param", "partner_id is wrong", "r3"),
        ShopeeBusyError("error_system_busy", "busy", "r4"),
    ],
    ids=["runtime", "network", "other-shopee-error", "busy"],
)
@pytest.mark.asyncio
async def test_anything_but_an_auth_error_leaves_the_grant_active(session, caplog, error):
    """Rework 2: only Shopee's auth answer ends a grant; a bug, the network or a busy vendor
    keeps it active with its tokens, is logged without the secret, and the next beat retries."""
    shop, grant = await _grant(session)
    caplog.set_level(logging.DEBUG)
    outcome = await scr.refresh_shopee_grant(
        session, grant.id, auth_for_app=_for(Refresher(error=error))
    )
    assert outcome.status is RefreshStatus.TRANSIENT
    stored = await ShopeeCredentialRepo(session).active(shop.id, "erp", "sandbox")
    assert stored is not None and stored.status == "active"
    assert stored.refresh_token == "OLD-REF" and stored.last_error is None
    assert "shopee_grant_refresh_transient" in caplog.text
    logged = caplog.text + " ".join(str(vars(r)) for r in caplog.records)
    assert "OLD-REF" not in logged and "OLD-ACC" not in logged


@pytest.mark.asyncio
async def test_a_busy_vendor_is_transient_and_keeps_the_tokens(session):
    shop, grant = await _grant(session)
    refresher = Refresher(error=ShopeeBusyError("error_system_busy", "busy", "r2"))
    outcome = await scr.refresh_shopee_grant(session, grant.id, auth_for_app=_for(refresher))
    assert outcome.status is RefreshStatus.TRANSIENT
    stored = await ShopeeCredentialRepo(session).active(shop.id, "erp", "sandbox")
    assert stored.refresh_token == "OLD-REF" and stored.status == "active"


@pytest.mark.asyncio
async def test_a_response_without_expiry_is_not_stored(session):
    shop, grant = await _grant(session)
    outcome = await scr.refresh_shopee_grant(
        session, grant.id, auth_for_app=_for(Refresher(expire_in=None))
    )
    assert outcome.status is RefreshStatus.TRANSIENT
    stored = await ShopeeCredentialRepo(session).active(shop.id, "erp", "sandbox")
    assert stored.refresh_token == "OLD-REF"


@pytest.mark.asyncio
async def test_an_app_without_partner_env_is_transient_not_an_exception(session):
    _, grant = await _grant(session)
    outcome = await scr.refresh_shopee_grant(session, grant.id, auth_for_app=lambda a, e: None)
    assert outcome.status is RefreshStatus.TRANSIENT


@pytest.mark.asyncio
async def test_each_grant_is_refreshed_with_its_own_apps_auth_only(session):
    shop, erp = await _grant(session, "erp")
    repo = ShopeeCredentialRepo(session)
    ads = await repo.save_grant(
        shop.id,
        app="ads",
        environment="sandbox",
        shopee_shop_id=2000002,
        access_token="ADS-ACC",
        refresh_token="ADS-REF",
        access_expires_at=utc_now_naive() + timedelta(minutes=10),
    )
    await session.commit()
    seen: list[tuple[str, str]] = []
    await scr.refresh_shopee_grant(session, ads.id, auth_for_app=_for(Refresher(), seen))
    assert seen == [("ads", "sandbox")]
    still = await repo.active(shop.id, "erp", "sandbox")
    assert still.access_token == "OLD-ACC" and still.refresh_token == "OLD-REF"
    assert still.id == erp.id
