"""Chat's typed reads of gold: (registry id, window, scope) -> stored day values (D670, ETL-R4).

Chat reads business numbers only through these functions: no free SQL and no read of order
lines (L1). Each read names registry ids (a ``METRICS`` id, or a registry component that is a
stored gold column, e.g. ``line_gmv``), a window and a scope; the result carries the scope back,
business and platform included, so an answer states whose numbers it shows (D467, D469). The
gold tables are the stored day rows (``shop_metrics_daily``, ``product_metrics_daily``,
``source_metrics_daily``); which column holds which id is the one table below.

Rules (each has a test in ``tests/unit/analytics_agent/test_gold_reads.py``):

- Missing is not zero: a column no row states is ``None``; a product sum over rows that all
  leave it NULL is ``None`` (SQL ``sum`` of NULLs), never 0.
- A product read of the whole shop leaves out the SKU-only rows (``sku:*``) and the residual row
  (``__residual__``): they are not products (the stored split's own bookkeeping).
- A window value is the registry's (``window_sum.window_value``) over the window's summed gold
  days; a day with no order data (``orders`` NULL) is no day of the window (P100-A, D468b).
- No formula lives here: the database sums stored days; the registry evaluates.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.shopee_metrics import (
    ShopeeProductMetricsDaily,
    ShopeeShopMetricsDaily,
    ShopeeSourceMetricsDaily,
)
from juli_backend.services.metrics.registry import METRICS, Level, Platform
from juli_backend.services.metrics.window_sum import window_value

#: ``order_type`` of the stored day rows Chat reads (the screens' confirmed basis)
ORDER_TYPE_CONFIRMED = "confirmed"
#: product rows that are not products: SKU-only rows and the stored residual
SKU_ROW_PREFIX = "sku:"
RESIDUAL_ITEM = "__residual__"

#: registry id -> (gold column, registry component it states). A ``METRICS`` id whose formula is
#: one component reads that component's column; a component id reads its own column.
SHOP_COLUMNS: Mapping[str, tuple[str, str]] = {
    "gmv": ("gmv", "gmv"),
    "orders": ("orders", "orders"),
    "units": ("units", "units"),
    "views": ("views", "views"),
    "clicks": ("product_clicks", "clicks"),
    "cost_ads": ("ads_spend", "ads_spend"),
    "placed_ad_gmv": ("ads_gmv", "ads_gmv_platform"),
    "cost_offer_voucher": ("offer_voucher", "offer_voucher"),
    "cost_affiliate": ("affiliate_commission", "affiliate_commission"),
    "affiliate_gmv": ("affiliate_gmv", "affiliate_gmv"),
    "line_gmv": ("line_gmv", "line_gmv"),
    "line_orders": ("line_orders", "line_orders"),
}
PRODUCT_COLUMNS: Mapping[str, tuple[str, str]] = {
    "gmv": ("gmv", "gmv"),
    "orders": ("orders", "orders"),
    "units": ("units", "units"),
    "cost_ads": ("ads_spend", "ads_spend"),
    "cost_offer_voucher": ("offer_voucher", "offer_voucher"),
    "cost_affiliate": ("affiliate_commission", "affiliate_commission"),
    "affiliate_gmv": ("affiliate_gmv", "affiliate_gmv"),
    "line_gmv": ("line_gmv", "line_gmv"),
    "line_orders": ("line_orders", "line_orders"),
}
#: one traffic source of the shop or of one product (Level.channel here: the source rows)
SOURCE_COLUMNS: Mapping[str, tuple[str, str]] = {
    "gmv": ("gmv", "gmv"),
    "orders": ("orders", "orders"),
    "views": ("views", "views"),
    "clicks": ("clicks", "clicks"),
}
COLUMNS: Mapping[Level, Mapping[str, tuple[str, str]]] = {
    Level.shop: SHOP_COLUMNS,
    Level.product: PRODUCT_COLUMNS,
    Level.channel: SOURCE_COLUMNS,
}
_MODELS: Mapping[Level, Any] = {
    Level.shop: ShopeeShopMetricsDaily,
    Level.product: ShopeeProductMetricsDaily,
    Level.channel: ShopeeSourceMetricsDaily,
}

Value = Decimal | int | None


class UnreadableId(ValueError):
    """A registry id gold does not store at the scope's level (never answered as 0)."""

    def __init__(self, metric_id: str, level: Level) -> None:
        super().__init__(f"{metric_id} is not stored at level {level.value}")
        self.metric_id, self.level = metric_id, level


@dataclass(frozen=True)
class ReadScope:
    """Whose numbers: one shop (D467 v1: one shop), its platform and business, the level, and
    optionally one product (``item_id``)."""

    shop_id: uuid.UUID
    platform: Platform
    business_id: uuid.UUID | None
    level: Level = Level.shop
    item_id: str | None = None


@dataclass(frozen=True)
class ReadWindow:
    """The days read, both ends included; ``start`` None = from the first stored day."""

    start: date | None
    end: date


@dataclass(frozen=True)
class DayValues:
    """One gold day of the scope: ``entity`` is the product (per-product reads) or the traffic
    source (channel reads), else None; ``complete`` is the shop row's flag (shop level only)."""

    day: date
    entity: str | None
    complete: bool | None
    values: Mapping[str, Value]


@dataclass(frozen=True)
class MetricRead:
    """One registry value of one window and scope; ``value`` None = not known (``reason``)."""

    metric_id: str
    window: ReadWindow
    scope: ReadScope
    value: Decimal | None
    days_with_data: int
    reason: str | None = None


def _columns(ids: Sequence[str], level: Level) -> dict[str, str]:
    table = COLUMNS[level]
    missing = [i for i in ids if i not in table]
    if missing:
        raise UnreadableId(missing[0], level)
    return {i: table[i][0] for i in ids}


def _where(model: Any, window: ReadWindow, scope: ReadScope) -> list[Any]:
    conds = [model.shop_id == scope.shop_id, model.day <= window.end]
    if window.start is not None:
        conds.append(model.day >= window.start)
    if scope.level is not Level.channel:
        conds.append(model.order_type == ORDER_TYPE_CONFIRMED)
    if scope.level is Level.product:
        if scope.item_id is not None:
            conds.append(model.item_id == scope.item_id)
        else:
            conds += [~model.item_id.startswith(SKU_ROW_PREFIX), model.item_id != RESIDUAL_ITEM]
    if scope.level is Level.channel:
        conds.append(
            model.item_id.is_(None) if scope.item_id is None else model.item_id == scope.item_id
        )
    return conds


async def read_days(
    session: AsyncSession,
    ids: Sequence[str],
    window: ReadWindow,
    scope: ReadScope,
    *,
    per_entity: bool = False,
) -> list[DayValues]:
    """The scope's gold days in ``window``, oldest first, each with the asked ids' values.

    Shop: one row per day. Product: the product rows summed per day (per day and product with
    ``per_entity``). Channel: one row per day and traffic source (``entity`` = the source)."""
    cols = _columns(ids, scope.level)
    model = _MODELS[scope.level]
    if scope.level is Level.shop:
        stmt = select(
            model.day, model.complete, *(getattr(model, c).label(i) for i, c in cols.items())
        )
    elif scope.level is Level.channel:
        stmt = select(
            model.day, model.source, *(getattr(model, c).label(i) for i, c in cols.items())
        )
    else:
        keys = [model.day, model.item_id] if per_entity else [model.day]
        stmt = select(
            *keys, *(func.sum(getattr(model, c)).label(i) for i, c in cols.items())
        ).group_by(*keys)
    stmt = stmt.where(*_where(model, window, scope)).order_by(model.day)
    out = []
    for row in (await session.execute(stmt)).mappings():
        entity = row.get("source") if scope.level is Level.channel else row.get("item_id")
        out.append(
            DayValues(
                day=row["day"],
                entity=entity,
                complete=row.get("complete"),
                values={i: row[i] for i in ids},
            )
        )
    return out


async def read_window(
    session: AsyncSession, ids: Sequence[str], window: ReadWindow, scope: ReadScope
) -> dict[str, MetricRead]:
    """Each id's value over the window: the stored days summed by the database (days without
    order data left out), then the registry's own evaluation (``window_value``)."""
    if scope.level is Level.channel:
        raise UnreadableId(ids[0] if ids else "", scope.level)
    cols = _columns(ids, scope.level)
    model = _MODELS[scope.level]
    stmt = select(
        func.count(func.distinct(model.day)).label("__days"),
        *(func.sum(getattr(model, c)).label(i) for i, c in cols.items()),
    ).where(*_where(model, window, scope), model.orders.is_not(None))
    row = (await session.execute(stmt)).mappings().one()
    days = int(row["__days"] or 0)
    table = COLUMNS[scope.level]
    out = {}
    for i in ids:
        summed = row[i]
        comp = table[i][1]
        value: Decimal | None
        reason: str | None
        if summed is None:
            value, reason = None, "no_stated_day"
        elif i in METRICS:
            value = window_value(i, {comp: Decimal(str(summed))})
            reason = None if value is not None else "not_computable"
        else:  # a registry component read as itself (a stored gold column)
            value, reason = Decimal(str(summed)), None
        out[i] = MetricRead(i, window, scope, value, days, reason)
    return out


__all__ = [
    "COLUMNS",
    "DayValues",
    "MetricRead",
    "ReadScope",
    "ReadWindow",
    "UnreadableId",
    "read_days",
    "read_window",
]
