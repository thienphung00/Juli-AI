"""Per-product Shopee ads per day (ETL-B9, D651): the ONE item-day read of ``ads_campaign_period``.

The Connector posts Shopee's own per-item ads rows (the group campaigns' table and the GMV Max
table) into ``platform_period_metrics``, dataset ``ads_campaign_period``: one row per campaign x
item x report window. :func:`product_ads_days` turns the 1-day rows of a window into one
:class:`ProductAdsDay` per (item, day):

- only rows whose window is exactly one day are per-day facts; longer windows (the page's own
  3 / 7 / 30-day range) are left out, never split;
- the campaigns of one item-day are summed (sums only: ratios stay in the metrics registry);
- a campaign posted with its Shopee id and again as an older name-keyed row (before F4.5, no
  ``campaign_id``) counts once, the id row;
- a field one contributing row lacks is unknown (``None``) for the item-day, never 0;
- an item-day with no row is absent from the answer, never 0; shop-level rows (item ``""``) are
  not products.

The caller planned for this read is ETL-B2's engine adapter. One query per read.
L2 (module ``data``), beside ``models.platform_data``: the layers contract (D603, D608) keeps
``facts`` (L1) from importing the table model. ``ads_campaign_period`` is written only by the
Shopee Connector path (``services.ingest``), so the read needs no platform filter.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.platform_data import PlatformPeriodMetric

DATASET = "ads_campaign_period"
#: The ads section counts placed orders (D85.3); every row of the dataset is ``placed``.
ORDER_TYPE = "placed"


@dataclass(frozen=True)
class ProductAdsDay:
    """One item's ads figures on one finished day; ``None`` = unknown."""

    cost: Decimal | None
    clicks: Decimal | None
    impressions: Decimal | None
    gmv_broad: Decimal | None
    orders_broad: Decimal | None
    gmv_direct: Decimal | None
    orders_direct: Decimal | None


#: ProductAdsDay field -> (where the stored row keeps it, its name there).
_FIELDS: dict[str, tuple[str, str]] = {
    "cost": ("extra", "ads_expense"),
    "clicks": ("column", "clicks"),
    "impressions": ("column", "impressions"),
    "gmv_broad": ("column", "gmv"),
    "orders_broad": ("column", "orders"),
    "gmv_direct": ("extra", "direct_sales"),
    "orders_direct": ("extra", "direct_conversions"),
}


def _number(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int | float):
        return Decimal(str(value))
    return None


def _value(row: PlatformPeriodMetric, field: str) -> Decimal | None:
    where, name = _FIELDS[field]
    if where == "column":
        return _number(getattr(row, name))
    return _number((row.extra or {}).get(name))


def _campaign_id(row: PlatformPeriodMetric) -> str | None:
    value = (row.extra or {}).get("campaign_id")
    return str(value) if value not in (None, "") else None


def _counted(rows: list[PlatformPeriodMetric]) -> list[PlatformPeriodMetric]:
    """The rows of one item-day that count: an id-less row whose campaign name an id row of the
    same item-day carries is the same campaign read before F4.5, so it is dropped."""
    named = {row.platform_source for row in rows if _campaign_id(row) is not None}
    return [r for r in rows if _campaign_id(r) is not None or r.platform_source not in named]


def _sum(rows: list[PlatformPeriodMetric]) -> ProductAdsDay:
    totals: dict[str, Decimal | None] = {}
    for field in _FIELDS:
        known = [v for v in (_value(row, field) for row in rows) if v is not None]
        totals[field] = sum(known, Decimal(0)) if len(known) == len(rows) else None
    return ProductAdsDay(**totals)


def sum_product_ads_days(
    rows: Iterable[PlatformPeriodMetric],
) -> dict[tuple[str, date], ProductAdsDay]:
    """The item-days of ``ads_campaign_period`` rows (pure; see the module rules)."""
    by_day: dict[tuple[str, date], list[PlatformPeriodMetric]] = {}
    for row in rows:
        if row.dataset != DATASET or row.period_start != row.period_end or not row.item_id:
            continue
        by_day.setdefault((row.item_id, row.period_start), []).append(row)
    return {key: _sum(_counted(group)) for key, group in sorted(by_day.items())}


async def product_ads_days(
    session: AsyncSession, shop_id: uuid.UUID, start: date, end: date
) -> dict[tuple[str, date], ProductAdsDay]:
    """Per-product Shopee ads of each day in ``[start, end]`` (one query)."""
    stmt = select(PlatformPeriodMetric).where(
        PlatformPeriodMetric.shop_id == shop_id,
        PlatformPeriodMetric.dataset == DATASET,
        PlatformPeriodMetric.order_type == ORDER_TYPE,
        PlatformPeriodMetric.period_start >= start,
        PlatformPeriodMetric.period_start <= end,
        PlatformPeriodMetric.period_end == PlatformPeriodMetric.period_start,
    )
    rows = (await session.execute(stmt)).scalars().all()
    return sum_product_ads_days(rows)
