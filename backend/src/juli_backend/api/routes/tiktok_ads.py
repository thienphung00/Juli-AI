"""TikTok ads connection status (R0-tiktok-ads, read only).

- ``GET /v1/tiktok-ads/status``                 the seller's active shop (``X-Shop-Id``): the
  connect button shows "Đã kết nối" / "Kết nối lại" from it
- ``GET /v1/ops/shops/{shop_id}/tiktok-ads``    the same read for the Juli team (Xem+), the
  Ops shop page's status line; no action

Both answer the grant status (``connected`` | ``not_connected`` | ``needs_reauth`` | ``error``,
or ``not_tiktok`` for a Shopee shop, on which the Ops line shows nothing: D399),
the number of linked ad accounts and the newest day the daily job stored. No token, advertiser id or
figure leaves the server here.
"""

from __future__ import annotations

import datetime as dt
import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.api.dependencies import get_active_shop
from juli_backend.api.routes.ops import MaskedRoute, OpsContext, _view_shop, viewer
from juli_backend.database import get_session
from juli_backend.models.models import Shop
from juli_backend.services.ingest import tiktok_ads

router = APIRouter(prefix="/tiktok-ads", tags=["tiktok-ads"])
ops_router = APIRouter(prefix="/ops", tags=["ops"], route_class=MaskedRoute)


class TikTokAdsStatusOut(BaseModel):
    status: str
    advertiser_count: int
    last_sync_day: dt.date | None
    connected_at: dt.datetime | None


def _out(status: tiktok_ads.TikTokAdsStatus) -> TikTokAdsStatusOut:
    return TikTokAdsStatusOut(
        status=status.status,
        advertiser_count=status.advertiser_count,
        last_sync_day=status.last_sync_day,
        connected_at=status.connected_at,
    )


@router.get("/status", response_model=TikTokAdsStatusOut)
async def tiktok_ads_status(
    shop: Shop = Depends(get_active_shop),
    session: AsyncSession = Depends(get_session),
) -> TikTokAdsStatusOut:
    return _out(await tiktok_ads.ads_status(session, shop.id, platform=shop.platform))


@ops_router.get("/shops/{shop_id}/tiktok-ads", response_model=TikTokAdsStatusOut)
async def ops_tiktok_ads_status(
    shop_id: uuid.UUID,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
) -> TikTokAdsStatusOut:
    shop = await _view_shop(session, shop_id)
    return _out(await tiktok_ads.ads_status(session, shop.id, platform=shop.platform))
