"""SAPI-C1: ``ShopeeCredentialRepo`` against the real model (SQLite ``session`` fixture).

Tokens are sealed at rest (``token_crypto``), opened for the caller without dirtying the row;
one row per (shop, app, environment): a reconnect updates it in place; refreshing one app's
grant never touches another app's grant (A14); revoke and needs_reauth flip status only.
RLS and the definer enumerator are Postgres claims:
``tests/integration/test_shopee_credentials_pg.py``.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select, text

from juli_backend.models.shopee_credentials import ShopeeCredential
from juli_backend.repositories.shopee_credentials import ShopeeCredentialRepo
from tests.support.builders import make_tenant

NOW = datetime(2026, 12, 19, 3, 0, 0)


@pytest.fixture(autouse=True)
def _token_key(monkeypatch):
    monkeypatch.setenv("TIKTOK_TOKEN_ENCRYPTION_KEY", "unit-test-token-key")


async def _save(repo, shop_id, app, access="ACC-", refresh="REF-", **kw):
    return await repo.save_grant(
        shop_id,
        app=app,
        environment="sandbox",
        shopee_shop_id=2000002,
        access_token=access + app,
        refresh_token=refresh + app,
        access_expires_at=NOW + timedelta(hours=4),
        **kw,
    )


@pytest.mark.asyncio
async def test_tokens_are_sealed_at_rest_and_opened_for_the_caller(session):
    _, shop = await make_tenant(session)
    repo = ShopeeCredentialRepo(session)
    grant = await _save(repo, shop.id, "erp")
    assert grant.access_token == "ACC-erp" and grant.status == "active"
    raw = (
        await session.execute(
            text("SELECT access_token, refresh_token FROM shopee_credentials WHERE id = :i"),
            {"i": grant.id.hex},
        )
    ).one()
    assert raw[0].startswith("enc:v1:") and raw[1].startswith("enc:v1:")
    assert "ACC-erp" not in raw[0] and "REF-erp" not in raw[1]


@pytest.mark.asyncio
async def test_one_row_per_app_and_a_reconnect_updates_in_place(session):
    _, shop = await make_tenant(session)
    repo = ShopeeCredentialRepo(session)
    erp = await _save(repo, shop.id, "erp")
    ads = await _save(repo, shop.id, "ads")
    await repo.mark_needs_reauth(erp.id, "refused")
    again = await _save(repo, shop.id, "erp", access="NEW-")
    assert again.id == erp.id and again.status == "active" and again.last_error is None
    assert again.access_token == "NEW-erp"
    rows = (await session.execute(select(ShopeeCredential))).scalars().all()
    assert len(rows) == 2 and {r.app for r in rows} == {"erp", "ads"}
    assert ads.id != erp.id


@pytest.mark.asyncio
async def test_refreshing_one_app_never_touches_another_apps_grant(session):
    _, shop = await make_tenant(session)
    repo = ShopeeCredentialRepo(session)
    erp = await _save(repo, shop.id, "erp")
    ams = await _save(repo, shop.id, "ams")
    before = (ams.access_expires_at, ams.last_refreshed_at)
    await repo.mark_refreshed(erp.id, "ACC2", "REF2", NOW + timedelta(hours=8), refreshed_at=NOW)
    opened = await repo.active(shop.id, "ams", "sandbox")
    assert opened is not None and opened.access_token == "ACC-ams"
    assert (opened.access_expires_at, opened.last_refreshed_at) == before
    erp_now = await repo.active(shop.id, "erp", "sandbox")
    assert erp_now.access_token == "ACC2" and erp_now.refresh_token == "REF2"


@pytest.mark.asyncio
async def test_revoke_and_needs_reauth_hide_the_grant_from_active(session):
    _, shop = await make_tenant(session)
    repo = ShopeeCredentialRepo(session)
    await _save(repo, shop.id, "erp")
    ads = await _save(repo, shop.id, "ads")
    assert await repo.revoke(shop.id, "erp", "sandbox") is True
    assert await repo.revoke(shop.id, "ams", "sandbox") is False  # nothing to revoke
    await repo.mark_needs_reauth(ads.id, "invalid grant")
    assert await repo.active(shop.id, "erp", "sandbox") is None
    assert await repo.active(shop.id, "ads", "sandbox") is None
    statuses = {g.app: g.status for g in await repo.list_for_shop(shop.id)}
    assert statuses == {"erp": "revoked", "ads": "needs_reauth"}


@pytest.mark.asyncio
async def test_terms_pending_and_grant_expiry_setters(session):
    _, shop = await make_tenant(session)
    repo = ShopeeCredentialRepo(session)
    ams = await _save(repo, shop.id, "ams")
    await repo.set_terms_pending(ams.id, True)
    end = NOW + timedelta(days=300)
    await repo.set_grant_expires_at(ams.id, end)
    (row,) = await repo.list_for_shop(shop.id)
    assert row.terms_pending is True and row.grant_expires_at == end


@pytest.mark.asyncio
async def test_another_shops_grant_is_invisible(session):
    _, shop_a = await make_tenant(session)
    _, shop_b = await make_tenant(session)
    repo = ShopeeCredentialRepo(session)
    await _save(repo, shop_a.id, "erp")
    assert await repo.list_for_shop(shop_b.id) == []
    assert await repo.active(shop_b.id, "erp", "sandbox") is None
    assert await repo.revoke(shop_b.id, "erp", "sandbox") is False
