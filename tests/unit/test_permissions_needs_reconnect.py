"""GAP-tiktok-active-shop-no-credential (a): an ACTIVE shop that cannot poll asks the seller to
reconnect, per platform. The rule lives in the seller permissions path only; the Ops overview's
permissions cell (``status_from_credentials``) is unchanged."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest

from juli_backend.models.ingest import IngestToken
from juli_backend.models.shopee_credentials import ShopeeCredential
from juli_backend.services.ops import scopes
from tests.support.api import authenticated_client
from tests.support.builders import make_credential, make_tenant, utc_now_naive

ALL = ",".join(scopes.DEFAULT_REQUIRED_SCOPES)


async def _tiktok(session, shop, *, status="active", scope=ALL, refresh_in_days=None):
    expires = None if refresh_in_days is None else utc_now_naive() + timedelta(days=refresh_in_days)
    await make_credential(
        session, shop, status=status, scopes=scope, refresh_token_expires_at=expires
    )


async def _token(session, shop, *, revoked=False, expired=False):
    now = utc_now_naive()
    session.add(
        IngestToken(
            id=uuid.uuid4(),
            shop_id=shop.id,
            token_hash=uuid.uuid4().hex * 2,
            platform="shopee",
            created_at=now - timedelta(days=5),
            expires_at=now - timedelta(days=1) if expired else now + timedelta(days=60),
            revoked_at=now if revoked else None,
        )
    )
    await session.flush()


async def _grant(session, shop, *, status="active", expires_in_days=None):
    now = utc_now_naive()
    session.add(
        ShopeeCredential(
            id=uuid.uuid4(),
            shop_id=shop.id,
            app="erp",
            shopee_shop_id=1001,
            access_token="a",
            refresh_token="r",
            access_expires_at=now + timedelta(hours=4),
            grant_expires_at=None
            if expires_in_days is None
            else now + timedelta(days=expires_in_days),
            status=status,
            environment="live",
        )
    )
    await session.flush()


async def _none(session, shop):
    return None


async def _tt_live(session, shop):
    await _tiktok(session, shop)


async def _tt_all_reauth(session, shop):
    await _tiktok(session, shop, status="needs_reauth")


async def _tt_refresh_expired(session, shop):
    await _tiktok(session, shop, refresh_in_days=-1)


async def _tt_scope_missing(session, shop):
    await _tiktok(session, shop, scope="seller.order.info")


async def _sp_token(session, shop):
    await _token(session, shop)


async def _sp_grant(session, shop):
    await _grant(session, shop)


async def _sp_grant_no_expiry_field_future(session, shop):
    await _grant(session, shop, expires_in_days=30)


async def _sp_revoked_token_and_grant(session, shop):
    await _token(session, shop, revoked=True)
    await _grant(session, shop, status="revoked")


async def _sp_expired_token_needs_reauth_grant(session, shop):
    await _token(session, shop, expired=True)
    await _grant(session, shop, status="needs_reauth")


async def _sp_grant_expired(session, shop):
    await _grant(session, shop, expires_in_days=-1)


CASES = [
    ("tiktok", "live", _tt_live, False),
    ("tiktok", "no credential row", _none, True),
    ("tiktok", "all needs_reauth", _tt_all_reauth, True),
    ("tiktok", "active but refresh expired", _tt_refresh_expired, True),
    ("tiktok", "live but scope missing", _tt_scope_missing, True),
    ("shopee", "live connector token", _sp_token, False),
    ("shopee", "active API grant", _sp_grant, False),
    ("shopee", "active API grant, unexpired", _sp_grant_no_expiry_field_future, False),
    ("shopee", "nothing at all", _none, True),
    ("shopee", "revoked token and revoked grant", _sp_revoked_token_and_grant, True),
    ("shopee", "expired token and needs_reauth grant", _sp_expired_token_needs_reauth_grant, True),
    ("shopee", "grant expired, no live token", _sp_grant_expired, True),
]


@pytest.mark.parametrize(
    ("platform", "state", "arrange", "expected"),
    CASES,
    ids=[f"{platform}-{state}" for platform, state, _, _ in CASES],
)
async def test_active_shop_needs_reconnect_when_it_cannot_poll(
    session, platform, state, arrange, expected
):
    owner, shop = await make_tenant(session, platform=platform)
    await arrange(session, shop)
    async with authenticated_client(session, user=owner, shop=shop) as client:
        response = await client.get("/v1/shops/me/permissions")
    assert response.status_code == 200
    assert response.json()["data"]["needs_reconnect"] is expected


@pytest.mark.parametrize("platform", ["tiktok", "shopee"])
async def test_an_inactive_shop_keeps_todays_answer(session, platform):
    owner, shop = await make_tenant(session, platform=platform, is_active=False)
    async with authenticated_client(session, user=owner, shop=shop) as client:
        data = (await client.get("/v1/shops/me/permissions")).json()["data"]
    assert data["needs_reconnect"] is False


async def test_the_permissions_body_keeps_its_keys(session):
    owner, shop = await make_tenant(session)
    async with authenticated_client(session, user=owner, shop=shop) as client:
        data = (await client.get("/v1/shops/me/permissions")).json()["data"]
    assert set(data) == {
        "status",
        "missing",
        "needs_reconnect",
        "connection_state",
        "needs_reauth",
        "reauth_reason",
        "reauth_label",
        "capabilities_needing_reauth",
    }


async def test_the_ops_permissions_cell_is_unchanged_for_these_states(session):
    """``status_from_credentials`` (the Ops overview's cell) still says what it said: no row is
    not_connected without a reconnect ask, and a live row reads from its scopes alone."""
    none = scopes.status_from_credentials([]).to_json()
    assert none["status"] == "not_connected" and none["needs_reconnect"] is False
    live = scopes.status_from_credentials([(ALL, "active")]).to_json()
    assert live["status"] == "complete" and live["needs_reconnect"] is False
    lapsed = scopes.status_from_credentials([(ALL, "needs_reauth")]).to_json()
    assert lapsed["status"] == "not_connected" and lapsed["needs_reconnect"] is True
    _, shop = await make_tenant(session)
    bare = (await scopes.shop_scope_status(session, shop.id)).to_json()
    assert bare["status"] == "not_connected" and bare["needs_reconnect"] is False


SAMPLE_STATES = [
    ("nothing at all", _none),
    ("revoked token and revoked grant", _sp_revoked_token_and_grant),
    ("expired token and needs_reauth grant", _sp_expired_token_needs_reauth_grant),
    ("grant expired, no live token", _sp_grant_expired),
    ("live connector token", _sp_token),
]


@pytest.mark.parametrize(("state", "arrange"), SAMPLE_STATES, ids=[s for s, _ in SAMPLE_STATES])
async def test_the_sample_shop_never_asks_to_reconnect(session, state, arrange):
    """GAP-sample-shop-reconnect-strip (live 2026-12-31): the sample shop is fed by its nightly
    loader, not by a Connector token or a Shopee grant, so it never shows the strip, whatever its
    credential state."""
    from juli_backend.services.sample_shop.catalog import SAMPLE_SHOPEE_SHOP_ID_MIN

    owner, shop = await make_tenant(session, platform="shopee")
    shop.shopee_shop_id = str(SAMPLE_SHOPEE_SHOP_ID_MIN)
    await session.flush()
    await arrange(session, shop)
    async with authenticated_client(session, user=owner, shop=shop) as client:
        data = (await client.get("/v1/shops/me/permissions")).json()["data"]
    assert data["needs_reconnect"] is False
