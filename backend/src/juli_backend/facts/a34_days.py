"""TikTok A-34 analytics rows (``analytics_performance_intervals``): ONE typed loader (R4, D669).

The only place L4-L6 code reads the product and SKU day rows of TikTok's Analytics performance
report. The basis is the report's own, unchanged: GMV is TikTok's placed figure (cancelled and
refunded orders included), not gold's order-line figure; gold carries no impressions, clicks or
content-type split, so switching only ``gmv`` would mix two bases inside one row (D669, one
calculation). This module moves the read, it does not change a number: the queries, the column
list and the SKU-day sums are the ones the readers ran before.

Shape (as :mod:`juli_backend.facts.ads_hours`): :class:`A34Row` is a Protocol of the fields the
readers use, so callers type against it and never import the model; the loader holds the SQL.
A column no row states stays ``None`` (unknown), never 0.

Imports only ``models`` (L1); never ``services``.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Protocol

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from juli_backend.models.models import AnalyticsPerformanceInterval

PRODUCT_GRAIN = "product"
SKU_GRAIN = "sku"


class A34Row(Protocol):
    """The fields of an ``analytics_performance_intervals`` row the readers use; a Protocol, so
    callers never import the model."""

    @property
    def start_date(self) -> date: ...
    @property
    def end_date(self) -> date | None: ...
    @property
    def tiktok_product_id(self) -> str | None: ...
    @property
    def sku_orders(self) -> int | None: ...
    @property
    def gmv(self) -> Decimal | None: ...
    @property
    def items_sold(self) -> int | None: ...
    @property
    def orders_count(self) -> int | None: ...
    @property
    def impressions(self) -> int | None: ...
    @property
    def clicks(self) -> int | None: ...
    @property
    def ctr(self) -> Decimal | None: ...
    @property
    def conversion_rate(self) -> Decimal | None: ...
    @property
    def click_to_order_rate(self) -> Decimal | None: ...
    @property
    def traffic_breakdown(self) -> Mapping[str, Any] | None: ...
    @property
    def sales_breakdown(self) -> Mapping[str, Any] | None: ...


@dataclass(frozen=True)
class SkuDaySum:
    """One product's SKU rows summed over one stored window (Postgres does the sum).

    The values are the sums as the database returned them (``None`` = no SKU row stated it)."""

    tiktok_product_id: str | None
    start_date: date
    end_date: date | None
    sku_orders: Any
    gmv: Any
    items_sold: Any


#: D72.3: the only product-row columns :func:`load_product_day_rows` reads. The window read
#: runs on every scoring pass (60+ days); the rest of the row -- ``snapshot_key``, rates,
#: currency, timestamps -- was egress nobody used.
_PRODUCT_DAY_COLUMNS = (
    AnalyticsPerformanceInterval.grain,
    AnalyticsPerformanceInterval.start_date,
    AnalyticsPerformanceInterval.end_date,
    AnalyticsPerformanceInterval.tiktok_product_id,
    AnalyticsPerformanceInterval.sku_orders,
    AnalyticsPerformanceInterval.gmv,
    AnalyticsPerformanceInterval.items_sold,
    AnalyticsPerformanceInterval.impressions,
    AnalyticsPerformanceInterval.clicks,
    AnalyticsPerformanceInterval.orders_count,
    AnalyticsPerformanceInterval.traffic_breakdown,
    AnalyticsPerformanceInterval.sales_breakdown,
)


async def load_product_rows(
    session: AsyncSession,
    shop_id: uuid.UUID,
    products: Collection[str],
    start: date,
    end: date,
) -> list[A34Row]:
    """The product-grain rows of ``products`` with ``start <= start_date <= end``, whole rows,
    one query (every stored window: the caller picks the daily ones)."""
    api = AnalyticsPerformanceInterval
    rows = await session.execute(
        select(api).where(
            api.shop_id == shop_id,
            api.grain == PRODUCT_GRAIN,
            api.tiktok_product_id.in_(list(products)),
            api.start_date >= start,
            api.start_date <= end,
        )
    )
    return list(rows.scalars())


async def load_product_day_rows(
    session: AsyncSession, shop_id: uuid.UUID, first: date, last: date
) -> tuple[list[A34Row], list[SkuDaySum]]:
    """Every product's day rows over ``[first, last]`` (no hour rows): the product-grain rows
    (only :data:`_PRODUCT_DAY_COLUMNS` loaded) and the SKU rows summed per (product, start, end).

    D72.3: SKU rows are only ever summed per (product, day), so Postgres sums them: one row per
    product-day-window instead of one per SKU-day, three numbers wide. Grouped on ``end_date``
    too, so the caller's daily check sees the same windows."""
    api = AnalyticsPerformanceInterval
    in_window = (
        api.shop_id == shop_id,
        api.hour_index.is_(None),
        api.tiktok_product_id.isnot(None),
        api.start_date >= first,
        api.start_date <= last,
    )
    product_stmt = (
        select(api)
        .options(load_only(*_PRODUCT_DAY_COLUMNS))
        .where(api.grain == PRODUCT_GRAIN, *in_window)
    )
    sku_stmt = (
        select(
            api.tiktok_product_id.label("tiktok_product_id"),
            api.start_date.label("start_date"),
            api.end_date.label("end_date"),
            func.sum(api.sku_orders).label("sku_orders"),
            func.sum(api.gmv).label("gmv"),
            func.sum(api.items_sold).label("items_sold"),
        )
        .where(api.grain == SKU_GRAIN, *in_window)
        .group_by(api.tiktok_product_id, api.start_date, api.end_date)
    )
    products: list[A34Row] = list((await session.execute(product_stmt)).scalars().all())
    skus = [
        SkuDaySum(
            tiktok_product_id=r.tiktok_product_id,
            start_date=r.start_date,
            end_date=r.end_date,
            sku_orders=r.sku_orders,
            gmv=r.gmv,
            items_sold=r.items_sold,
        )
        for r in (await session.execute(sku_stmt)).all()
    ]
    return products, skus


__all__ = [
    "A34Row",
    "SkuDaySum",
    "load_product_day_rows",
    "load_product_rows",
]
