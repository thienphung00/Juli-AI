"""D712: turn a seeded shop's shop totals (``shop_overview``) day into a Connector post, so the
real marker (``read_days.untrusted_overview_days``) decides it. The seeded rows of that day and
order types are replaced by :func:`tests.support.overview_trust.one_day_extension_post` rows with
the same figures, so only the post's provenance changes. Synthetic shop data only."""

from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.ingest import PlatformDailyMetric
from tests.support.overview_trust import one_day_extension_post
from tests.support.shopee_analytics import DAILY_SHOP_GMV

#: the seeded shop totals figures of one day (``tests.support.shopee_analytics.daily_rows``)
SEEDED_ORDERS = 5
GOLD_TYPES = ("placed", "confirmed")


async def connector_day(
    session: AsyncSession,
    shop_id: uuid.UUID,
    day: date,
    *,
    version: str = "0.3.53",
    row_version: str | None = None,
    order_types: tuple[str, ...] = GOLD_TYPES,
    period_start: date | None = None,
    period_end: date | None = None,
    platform: str = "shopee",
    gmv: int | None = None,
    orders: int | None = None,
) -> None:
    """Replace ``day``'s seeded shop totals rows of ``order_types`` with one Connector post."""
    await session.execute(
        delete(PlatformDailyMetric).where(
            PlatformDailyMetric.shop_id == shop_id,
            PlatformDailyMetric.platform == platform,
            PlatformDailyMetric.dataset == "shop_overview",
            PlatformDailyMetric.day == day,
            PlatformDailyMetric.order_type.in_(order_types),
        )
    )
    one_day_extension_post(
        session,
        shop_id=shop_id,
        day=day,
        version=version,
        gmv=int(DAILY_SHOP_GMV) if gmv is None else gmv,
        orders=SEEDED_ORDERS if orders is None else orders,
        row_version=row_version,
        period_start=period_start,
        period_end=period_end,
        order_types=order_types,
        platform=platform,
    )
    await session.flush()
