"""GAP-c1-shop-writable-tiktok-log: the connect callbacks' "shop writable by user" check is
platform-neutral.

- G1: the function lives in ``services/shop_connect_access.py``; ``auth_shopee.py`` imports no
  ``services.tiktok`` module;
- G2: a refusal logs ONE neutral event ``shop_connect_refused`` with ``platform``; the old
  TikTok-named event is gone, so a Shopee refusal never logs it;
- G3: the owner is allowed and a non-owner refused, with the same answers as before (Shopee 302
  to Cài đặt, TikTok 401); the owner's full route path stays covered by
  ``test_shopee_connect_routes.py`` and ``test_r0_tiktok_grant_save.py``.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

from juli_backend.core.security import shopee_oauth
from juli_backend.core.security.exceptions import Unauthorized
from juli_backend.core.security.oauth_state import mint_oauth_state
from juli_backend.services.shop_connect_access import ensure_shop_writable_by
from juli_backend.services.tiktok.business_oauth_start import ADVERTISER_FLOW
from tests.support.api import client_for
from tests.support.builders import make_tenant

SRC = Path(__file__).resolve().parents[2] / "backend/src/juli_backend"
OLD_EVENT = "tiktok_business_advertiser_shop_refused"
EVENT = "shop_connect_refused"
TIKTOK_SECRET = "test_business_app_secret"
SHOPEE_KEY = "erp-key-SECRET"


@pytest.fixture(autouse=True)
def connect_env(monkeypatch):
    monkeypatch.setenv("TIKTOK_BUSINESS_APP_ID", "test_business_app_id")
    monkeypatch.setenv("TIKTOK_BUSINESS_APP_SECRET", TIKTOK_SECRET)
    monkeypatch.setenv("TIKTOK_TOKEN_ENCRYPTION_KEY", "unit-test-token-key")
    monkeypatch.setenv("SELLER_APP_BASE_URL", "https://seller.example.test/")
    monkeypatch.delenv("SHOPEE_RETURN_URL", raising=False)
    monkeypatch.setenv("SHOPEE_TEST_API_BASE_URL", "https://sandbox.example.test")
    monkeypatch.setenv("SHOPEE_REDIRECT_URI", "https://api.example.test/v1/auth/shopee/callback")
    monkeypatch.setenv("SHOPEE_TEST_PARTNER_ID", "1000001")
    monkeypatch.setenv("SHOPEE_TEST_PARTNER_KEY", SHOPEE_KEY)


def _refusals(caplog, event: str):
    return [r for r in caplog.records if r.getMessage() == event]


def _shopee_state(user_id, shop_id) -> str:
    return shopee_oauth.mint_state(
        shopee_oauth.CONNECT, user_id=user_id, shop_id=shop_id, app="erp", partner_key=SHOPEE_KEY
    )


def _tiktok_state(user_id, shop_id) -> str:
    return mint_oauth_state(
        user_id, secret=TIKTOK_SECRET, flow=ADVERTISER_FLOW, business_id=shop_id
    )


def test_g1_auth_shopee_imports_nothing_from_services_tiktok():
    route = (SRC / "api/routes/auth_shopee.py").read_text("utf-8")
    assert "services.tiktok" not in route
    assert "services.shop_connect_access" in route
    store = (SRC / "services/tiktok/advertiser_oauth_store.py").read_text("utf-8")
    assert "def ensure_shop_writable_by" not in store


async def test_the_owner_is_allowed_and_gets_the_shop(session, tenant):
    user, shop = tenant
    for platform in ("shopee", "tiktok"):
        got = await ensure_shop_writable_by(
            session, user_id=user.id, shop_id=shop.id, platform=platform
        )
        assert got.id == shop.id


async def test_platform_is_required_with_no_default(session, tenant):
    user, shop = tenant
    with pytest.raises(TypeError):
        no_platform: dict[str, Any] = {"user_id": user.id, "shop_id": shop.id}
        await ensure_shop_writable_by(session, **no_platform)


@pytest.mark.parametrize("platform", ["shopee", "tiktok"])
async def test_g2_a_non_owner_is_refused_with_one_neutral_event(session, tenant, caplog, platform):
    user, _ = tenant
    _, other_shop = await make_tenant(session)
    with caplog.at_level(logging.WARNING), pytest.raises(Unauthorized):
        await ensure_shop_writable_by(
            session, user_id=user.id, shop_id=other_shop.id, platform=platform
        )
    records = _refusals(caplog, EVENT)
    assert len(records) == 1
    assert records[0].platform == platform
    assert records[0].user_id == str(user.id)
    assert records[0].shop_id == str(other_shop.id)
    assert _refusals(caplog, OLD_EVENT) == []


async def test_g2_g3_shopee_route_refuses_a_non_owner_and_logs_a_shopee_event(
    app, session, tenant, caplog
):
    user, _ = tenant
    _, other_shop = await make_tenant(session)
    async with client_for(app) as client:
        with caplog.at_level(logging.WARNING):
            resp = await client.get(
                "/v1/auth/shopee/callback",
                params={
                    "code": "C",
                    "shop_id": 2000002,
                    "state": _shopee_state(user.id, other_shop.id),
                },
            )
    assert resp.status_code == 302
    assert resp.headers["location"] == "https://seller.example.test/settings"
    records = _refusals(caplog, EVENT)
    assert [r.platform for r in records] == ["shopee"]
    assert _refusals(caplog, OLD_EVENT) == []


async def test_g2_g3_tiktok_route_refuses_a_non_owner_and_logs_a_tiktok_event(
    app, session, tenant, caplog
):
    user, _ = tenant
    _, other_shop = await make_tenant(session)
    async with client_for(app) as client:
        with caplog.at_level(logging.WARNING):
            resp = await client.get(
                "/v1/auth/tiktok/business/callback",
                params={"auth_code": "ac-1", "state": _tiktok_state(user.id, other_shop.id)},
            )
    assert resp.status_code == 401
    records = _refusals(caplog, EVENT)
    assert [r.platform for r in records] == ["tiktok"]
    assert _refusals(caplog, OLD_EVENT) == []
