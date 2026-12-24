"""R0-tiktok-ads (R0.T8): the read-only TikTok ads connection status.

``GET /v1/tiktok-ads/status`` for the seller's active shop and
``GET /v1/ops/shops/{id}/tiktok-ads`` for the Juli team (Xem+): connected / not_connected /
error, the linked ad-account count and the newest stored day. No token or advertiser id
leaves the server. Synthetic shops, tokens and campaign ids only.
"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal

import pytest

from juli_backend.models.shopee_metrics import CampaignMetricsDaily
from juli_backend.repositories.tiktok_business import TikTokAdsLinkRepo, TikTokBusinessGrantRepo
from juli_backend.services.ingest import tiktok_ads
from tests.support.api import authenticated_client, client_for
from tests.support.builders import make_tenant
from tests.unit.test_ops_shopee_dashboards import _ops_client

pytestmark = pytest.mark.asyncio

TOKEN = "synthetic-advertiser-token-SENTINEL"
ADVERTISER = "7000000000000000001"


async def _connect(session, user, shop, *, link: bool = True):
    grant = await TikTokBusinessGrantRepo(session).add_advertiser(
        shop.id, TOKEN, authorized_by_user_id=user.id
    )
    if link:
        await TikTokAdsLinkRepo(session).add_if_missing(
            shop.id, ADVERTISER, grant_id=grant.id, linked_by=str(user.id)
        )
    await session.flush()
    return grant


def _day(shop, day: dt.date, *, source: str | None, platform: str) -> CampaignMetricsDaily:
    return CampaignMetricsDaily(
        id=uuid.uuid4(),
        shop_id=shop.id,
        day=day,
        campaign_id=f"cmp-{day.isoformat()}",
        ad_type=tiktok_ads.AD_TYPE_GMV_MAX_PRODUCT,
        spend=Decimal("10"),
        source=source,
        platform=platform,
        derivation_version=tiktok_ads.DERIVATION_VERSION,
    )


async def test_a_shop_with_no_grant_is_not_connected(session):
    _user, shop = await make_tenant(session)
    status = await tiktok_ads.ads_status(session, shop.id)
    assert (status.status, status.advertiser_count, status.last_sync_day) == (
        tiktok_ads.STATUS_NOT_CONNECTED,
        0,
        None,
    )


async def test_connected_reports_the_newest_api_day_only(session):
    user, shop = await make_tenant(session)
    await _connect(session, user, shop)
    session.add_all(
        [
            _day(shop, dt.date(2026, 12, 12), source="api", platform="tiktok"),
            _day(shop, dt.date(2026, 12, 13), source="api", platform="tiktok"),
            # a Connector row (source NULL) is not a TikTok sync, however new (platform is NOT
            # NULL since migration 164, D559)
            _day(shop, dt.date(2026, 12, 14), source=None, platform="tiktok"),
        ]
    )
    await session.flush()
    status = await tiktok_ads.ads_status(session, shop.id)
    assert status.status == tiktok_ads.STATUS_CONNECTED
    assert status.advertiser_count == 1
    assert status.last_sync_day == dt.date(2026, 12, 13)


async def test_a_revoked_grant_or_no_linked_account_is_an_error(session):
    user, shop = await make_tenant(session)
    await _connect(session, user, shop, link=False)
    assert (await tiktok_ads.ads_status(session, shop.id)).status == tiktok_ads.STATUS_ERROR

    user2, shop2 = await make_tenant(session)
    grant = await _connect(session, user2, shop2)
    grant.status = "revoked"
    await session.flush()
    assert (await tiktok_ads.ads_status(session, shop2.id)).status == tiktok_ads.STATUS_ERROR


async def test_the_seller_route_reads_the_active_shop_and_leaks_no_token(session):
    user, shop = await make_tenant(session)
    await _connect(session, user, shop)
    await session.commit()
    async with authenticated_client(session, user=user, shop=shop) as client:
        response = await client.get("/v1/tiktok-ads/status")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "connected" and body["advertiser_count"] == 1
    assert TOKEN not in response.text and ADVERTISER not in response.text


async def test_the_ops_route_is_for_a_viewer_and_read_only(session, monkeypatch):
    user, shop = await make_tenant(session)
    await _connect(session, user, shop)
    await session.commit()
    app = await _ops_client(session, monkeypatch, "viewer")
    async with client_for(app) as client:
        response = await client.get(f"/v1/ops/shops/{shop.id}/tiktok-ads")
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "connected"
        assert TOKEN not in response.text and ADVERTISER not in response.text
        # no write verb on the Ops status
        assert (await client.post(f"/v1/ops/shops/{shop.id}/tiktok-ads")).status_code == 405
        assert (await client.get(f"/v1/ops/shops/{uuid.uuid4()}/tiktok-ads")).status_code == 404
    app.dependency_overrides.clear()


async def test_a_shopee_shop_is_not_tiktok_on_both_routes(session, monkeypatch):
    """D399: no TikTok channel name on a Shopee shop. The Ops line hides on ``not_tiktok``."""
    user, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await session.commit()
    status = await tiktok_ads.ads_status(session, shop.id, platform=shop.platform)
    assert (status.status, status.advertiser_count, status.last_sync_day) == (
        tiktok_ads.STATUS_NOT_TIKTOK,
        0,
        None,
    )
    async with authenticated_client(session, user=user, shop=shop) as client:
        seller = await client.get("/v1/tiktok-ads/status")
    assert seller.status_code == 200, seller.text
    assert seller.json()["status"] == "not_tiktok"
    app = await _ops_client(session, monkeypatch, "viewer")
    async with client_for(app) as client:
        ops = await client.get(f"/v1/ops/shops/{shop.id}/tiktok-ads")
    assert ops.status_code == 200, ops.text
    assert ops.json()["status"] == "not_tiktok"
    app.dependency_overrides.clear()
