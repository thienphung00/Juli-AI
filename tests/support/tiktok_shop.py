"""The W3 t2 TikTok shop (``tests/unit/test_w3_t2_routes_golden.py``, ETL-G7 E19): the synthetic
shop of ``tests.support.shopee_analytics`` after the build, its daily Shopee table emptied, its rows
TikTok rows, the shop a TikTok shop and its shop rows the four-source total of decision #7 (the
shop tab and the Shopee residual are not part of it). Every figure is invented.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.database import Shop
from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.models.platform_data import (
    PlatformItem,
    PlatformPeriodMetric,
    PlatformPromotion,
)
from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily, ShopeeSourceMetricsDaily
from juli_backend.models.shopee_profit import PlatformItemSnapshot, ShopeeOrderLine
from tests.support.shopee_analytics import Seeded, seed_shopee_shop

IN_TOTAL = ("the_san_pham_khac", "video", "live", "lien_ket")


async def seed_tiktok_shop(session: AsyncSession) -> Seeded:
    """The W3 t2 TikTok shop: the synthetic Shopee shop after the build, its daily Shopee table
    emptied, its rows TikTok rows, its shop rows the four-source total of decision #7."""
    seeded = await seed_shopee_shop(session, rules=True)
    sid = seeded.shop_id
    # the shop's order lines are its own platform's rows (canonical ``order_lines``)
    await session.execute(
        update(ShopeeOrderLine).where(ShopeeOrderLine.shop_id == sid).values(platform="tiktok")
    )
    for model in (PlatformItem, PlatformItemSnapshot, PlatformPeriodMetric, PlatformPromotion):
        await session.execute(update(model).where(model.shop_id == sid).values(platform="tiktok"))
    await session.execute(delete(PlatformDailyMetric).where(PlatformDailyMetric.shop_id == sid))
    await session.execute(
        delete(ShopeeSourceMetricsDaily).where(
            ShopeeSourceMetricsDaily.shop_id == sid,
            ShopeeSourceMetricsDaily.source == "chenh_lech_nguon",
        )
    )
    await session.execute(update(Shop).where(Shop.id == sid).values(platform="tiktok"))
    sources = (
        await session.execute(
            ShopeeSourceMetricsDaily.__table__.select().where(
                ShopeeSourceMetricsDaily.shop_id == sid,
                ShopeeSourceMetricsDaily.item_id.is_(None),
            )
        )
    ).all()
    per_day: dict[Any, tuple[int, int]] = {}
    for row in sources:
        if row.source in IN_TOTAL:
            gmv, orders = per_day.get(row.day, (0, 0))
            per_day[row.day] = (gmv + int(row.gmv), orders + int(row.orders))
    for day, (gmv, orders) in per_day.items():
        await session.execute(
            update(ShopeeShopMetricsDaily)
            .where(ShopeeShopMetricsDaily.shop_id == sid, ShopeeShopMetricsDaily.day == day)
            .values(gmv=gmv, orders=orders, aov=gmv / orders if orders else None)
        )
    await session.commit()
    await session.refresh(seeded.shop)
    return seeded


__all__ = ["IN_TOTAL", "seed_tiktok_shop"]
