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

The five agent tables (ETL-G4, D693; ``read_agent`` and the ``read_*`` functions below) follow the
same rules, with one status filter; the seller-facing basis sentence is written once, in
``labels.AGENT_BASIS_VI`` (catalogue #18, D693 Q3):

- Basis: the PRODUCT basis, paid sale lines that are not cancelled and not refunded or returned
  (``counts_in_product_sales``, D672). A band total therefore equals the product table's sum, not
  the shop GMV headline (which keeps paid-then-cancelled orders).
- Channel: the line's own affiliate flag (Shopee ``ttlk`` / ``other``); TikTok is ``unknown``
  (D695, D696): never a guess, never a 0.
- Pack: the seller's rule, else the line name, else single (a TikTok variation with no pack word
  is a single, D700); an unknown pack is NULL, counted, and left out of a price per pack unit.
- One query per table read (G-SPEED): the database groups the stored days, Python only merges
  the groups. A window with no stored row is "no data" (an empty result), never 0 orders.
- Ratios (AOV of a band, price per pack unit, multi-product share) are evaluated by the registry
  at read, never stored (D500).
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from juli_backend.models.agent_tables import (
    BasketMixDaily,
    OrderValueBandDaily,
    PackPriceDaily,
    ProductPairDaily,
    SalesByHourDaily,
)
from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.models.shopee_metrics import (
    ShopeeProductMetricsDaily,
    ShopeeShopMetricsDaily,
    ShopeeSourceMetricsDaily,
)
from juli_backend.services.metrics.registry import (
    AGENT_BAND_STEP_VND,
    METRICS,
    Level,
    Platform,
    multi_product_share,
    orders_at_or_above,
    price_per_pack_unit,
)
from juli_backend.services.metrics.window_sum import window_value
from juli_backend.services.shopee_analytics.loaders import PLACED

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


# ---------------------------------------------------------------------------------------------
# The five agent tables (ETL-G4): basket mix, order value bands, product pairs, sales by hour,
# pack prices. Each read is one grouped query over the stored day rows of one shop.

BASKET_MIX = "basket_mix"
ORDER_VALUE_BANDS = "order_value_bands"
PRODUCT_PAIRS = "product_pairs"
SALES_BY_HOUR = "sales_by_hour"
PACK_PRICES = "pack_prices"
AGENT_KINDS = (BASKET_MIX, ORDER_VALUE_BANDS, PRODUCT_PAIRS, SALES_BY_HOUR, PACK_PRICES)
#: the rows of a "top" list
DEFAULT_TOP = 5
#: Shopee's own ads-by-hour rows (``platform_daily_metrics``): dataset and the hour-0 segment
ADS_HOURLY_DATASET = "ads_hourly"
ADS_HOUR_ZERO = "ads_hour_00"
_CHANNELS = ("ttlk", "other", "unknown")


@dataclass(frozen=True)
class AgentRead:
    """One agent-table read: ``rows`` (plain dicts, shape per ``kind``), ``totals`` (the window's
    sums across every row, before any top cut), the scope back (business and platform included,
    D467) and, for the hour read of a Shopee shop, ``ads`` (Shopee's ads by hour, never mixed
    into the rows). ``rows`` empty = no stored day in the window: unknown, not 0."""

    kind: str
    window: ReadWindow
    scope: ReadScope
    rows: tuple[dict[str, Any], ...]
    totals: Mapping[str, Any]
    ads: Mapping[str, Any] | None = None
    #: the newest day this table holds for the shop (up to the window's end), whatever the window's
    #: start: the day "Số liệu đến hết" states. None = the table holds no day (unknown)
    last_day: date | None = None


def _last_day_col(model: Any, window: ReadWindow, scope: ReadScope) -> Any:
    """The table's own newest stored day of the shop, as a scalar column of the read's one
    statement (an alias, not correlated to the outer rows): the read stays one query."""
    a = aliased(model)
    return (
        select(func.max(a.day))
        .where(a.shop_id == scope.shop_id, a.platform == scope.platform.value, a.day <= window.end)
        .correlate(None)
        .scalar_subquery()
        .label("last_day")
    )


def _last_of(rows: Sequence[Any]) -> date | None:
    return next((r["last_day"] for r in rows if r["last_day"] is not None), None)


def _agent_where(model: Any, window: ReadWindow, scope: ReadScope) -> list[Any]:
    conds = [
        model.shop_id == scope.shop_id,
        model.platform == scope.platform.value,
        model.day <= window.end,
    ]
    if window.start is not None:
        conds.append(model.day >= window.start)
    return conds


def _item_filter(model: Any, scope: ReadScope) -> Any:
    """The shop's rows (``item_id`` NULL) or one product's."""
    return model.item_id.is_(None) if scope.item_id is None else model.item_id == scope.item_id


def _int(v: Any) -> int | None:
    return None if v is None else int(v)


def product_basket(key: str) -> list[tuple[str, int]]:
    """A stored basket key (sorted ``item:variation×qty`` joined by ``+``) as (item, qty) pairs:
    the variation is dropped and an item held in two variations is one item."""
    qty: dict[str, int] = {}
    for part in key.split("+"):
        head, _, n = part.rpartition("×")
        item = head.split(":", 1)[0]
        qty[item] = qty.get(item, 0) + (int(n) if n.isdigit() else 1)
    return sorted(qty.items())


async def read_basket_mix(
    session: AsyncSession, window: ReadWindow, scope: ReadScope, *, top: int | None = DEFAULT_TOP
) -> AgentRead:
    """What an order holds: the window's orders per product basket (variations merged), the most
    ordered first. ``totals``: orders (all baskets), per channel, units, GMV. A basket's
    ``pack_units`` sums the known packs only; ``pack_unknown_orders`` counts the orders left out."""
    m = BasketMixDaily
    stmt = (
        select(
            m.basket_key,
            m.channel,
            func.sum(m.orders).label("orders"),
            func.sum(m.units).label("units"),
            func.sum(m.pack_units).label("pack_units"),
            func.sum(case((m.pack_units.is_(None), m.orders), else_=0)).label("unknown"),
            func.sum(m.gmv).label("gmv"),
            _last_day_col(m, window, scope),
        )
        .where(*_agent_where(m, window, scope))
        .group_by(m.basket_key, m.channel)
    )
    last: date | None = None
    merged: dict[tuple[tuple[str, int], ...], dict[str, Any]] = {}
    channels = dict.fromkeys(_CHANNELS, 0)
    for r in (await session.execute(stmt)).mappings():
        last = r["last_day"]
        row = merged.setdefault(
            tuple(product_basket(r["basket_key"])),
            {"orders": 0, "units": 0, "pack_units": None, "pack_unknown_orders": 0, "gmv": None},
        )
        row["orders"] += int(r["orders"])
        row["units"] += int(r["units"])
        row["pack_unknown_orders"] += int(r["unknown"] or 0)
        if r["pack_units"] is not None:
            row["pack_units"] = (row["pack_units"] or 0) + int(r["pack_units"])
        row["gmv"] = (row["gmv"] or Decimal(0)) + Decimal(str(r["gmv"]))
        channels[r["channel"]] = channels.get(r["channel"], 0) + int(r["orders"])
    ranked = sorted(merged.items(), key=lambda kv: (-kv[1]["orders"], kv[0]))
    rows = tuple({"items": list(k), **v} for k, v in ranked[: top or None])
    totals = {
        "orders": sum(v["orders"] for v in merged.values()) if merged else None,
        "baskets": len(merged),
        "channels": channels if merged else None,
    }
    return AgentRead(BASKET_MIX, window, scope, rows, totals, last_day=last)


async def read_order_value_bands(
    session: AsyncSession, window: ReadWindow, scope: ReadScope
) -> AgentRead:
    """Orders per 50k order-value band (the shop's whole order, or one product's own lines when
    ``scope.item_id`` is set), floor ascending. Each row: orders, multi-product orders, GMV, and
    the registry's AOV and multi-product share. ``totals``: the same sums over all bands."""
    m = OrderValueBandDaily
    stmt = (
        select(
            m.band_floor,
            func.sum(m.orders).label("orders"),
            func.sum(m.multi_product_orders).label("multi"),
            func.sum(m.gmv).label("gmv"),
            _last_day_col(m, window, scope),
        )
        .where(*_agent_where(m, window, scope), _item_filter(m, scope))
        .group_by(m.band_floor)
        .order_by(m.band_floor)
    )
    rows = []
    last: date | None = None
    for r in (await session.execute(stmt)).mappings():
        last = r["last_day"]
        rows.append(_band_row(int(r["band_floor"]), int(r["orders"]), int(r["multi"]), r["gmv"]))
    if not rows:
        return AgentRead(ORDER_VALUE_BANDS, window, scope, (), {"orders": None})
    orders = sum(r["orders"] for r in rows)
    multi = sum(r["multi_product_orders"] for r in rows)
    gmv = sum((r["gmv"] for r in rows), Decimal(0))
    totals = _band_row(0, orders, multi, gmv)
    totals.pop("band_floor")
    return AgentRead(ORDER_VALUE_BANDS, window, scope, tuple(rows), totals, last_day=last)


def _band_row(floor: int, orders: int, multi: int, gmv: Any) -> dict[str, Any]:
    value = Decimal(str(gmv))
    return {
        "band_floor": floor,
        "band_ceil": floor + AGENT_BAND_STEP_VND,
        "orders": orders,
        "multi_product_orders": multi,
        "gmv": value,
        "aov": window_value("aov", {"gmv": value, "orders": Decimal(orders)}),
        "multi_product_share": multi_product_share(multi, orders),
    }


def orders_from_threshold(read: AgentRead, threshold: Decimal) -> tuple[int, int] | None:
    """``(orders, floor used)`` of the orders at or above ``threshold`` in a band read (the
    registry's ``orders_at_or_above``: the threshold rounds UP to a band floor); None = no band."""
    return orders_at_or_above({r["band_floor"]: r["orders"] for r in read.rows}, threshold)


async def read_product_pairs(
    session: AsyncSession, window: ReadWindow, scope: ReadScope, *, top: int | None = DEFAULT_TOP
) -> AgentRead:
    """The products bought in the same order, the most frequent pair first (pairs that never
    occurred have no row). With ``scope.item_id``, only the pairs holding that product."""
    m = ProductPairDaily
    conds = _agent_where(m, window, scope)
    if scope.item_id is not None:
        conds.append(or_(m.item_a == scope.item_id, m.item_b == scope.item_id))
    stmt = (
        select(
            m.item_a,
            m.item_b,
            func.sum(m.orders).label("orders"),
            func.sum(m.gmv).label("gmv"),
            _last_day_col(m, window, scope),
        )
        .where(*conds)
        .group_by(m.item_a, m.item_b)
        .order_by(func.sum(m.orders).desc(), func.sum(m.gmv).desc(), m.item_a, m.item_b)
    )
    if top:
        stmt = stmt.limit(top)
    got = list((await session.execute(stmt)).mappings())
    rows = tuple(
        {
            "item_a": r["item_a"],
            "item_b": r["item_b"],
            "orders": int(r["orders"]),
            "gmv": Decimal(str(r["gmv"])),
        }
        for r in got
    )
    return AgentRead(
        PRODUCT_PAIRS,
        window,
        scope,
        rows,
        {"pairs": len(rows) if rows else None},
        last_day=_last_of(got),
    )


async def read_sales_by_hour(
    session: AsyncSession, window: ReadWindow, scope: ReadScope
) -> AgentRead:
    """Orders, units and GMV per GMT+7 hour (the shop, or one product's own lines), hour
    ascending; channels summed (``totals["channels"]`` keeps the split)."""
    m = SalesByHourDaily
    stmt = (
        select(
            m.hour,
            m.channel,
            func.sum(m.orders).label("orders"),
            func.sum(m.units).label("units"),
            func.sum(m.gmv).label("gmv"),
            _last_day_col(m, window, scope),
        )
        .where(*_agent_where(m, window, scope), _item_filter(m, scope))
        .group_by(m.hour, m.channel)
    )
    last: date | None = None
    by_hour: dict[int, dict[str, Any]] = {}
    channels = dict.fromkeys(_CHANNELS, 0)
    for r in (await session.execute(stmt)).mappings():
        last = r["last_day"]
        row = by_hour.setdefault(
            int(r["hour"]), {"hour": int(r["hour"]), "orders": 0, "units": 0, "gmv": Decimal(0)}
        )
        row["orders"] += int(r["orders"])
        row["units"] += int(r["units"])
        row["gmv"] += Decimal(str(r["gmv"]))
        channels[r["channel"]] = channels.get(r["channel"], 0) + int(r["orders"])
    rows = tuple(by_hour[h] for h in sorted(by_hour))
    totals = {
        "orders": sum(r["orders"] for r in rows) if rows else None,
        "channels": channels if rows else None,
    }
    return AgentRead(SALES_BY_HOUR, window, scope, rows, totals, last_day=last)


async def read_ads_by_hour(
    session: AsyncSession, window: ReadWindow, scope: ReadScope
) -> dict[str, Any] | None:
    """Shopee's own ads by GMT+7 hour, whole shop, as Shopee reports it (``platform_daily_metrics``
    dataset ``ads_hourly``; Shopee's attributed orders and GMV, and the cost it states). Never
    subtracted from the line totals. A day whose only row is ``ads_hour_00`` (Connector 0.3.46
    posted a whole day as one hour) is skipped and counted. None = not a Shopee shop or no usable
    day: unknown, not 0."""
    if scope.platform is not Platform.shopee:
        return None
    m = PlatformDailyMetric
    conds = [
        m.shop_id == scope.shop_id,
        m.platform == scope.platform.value,
        m.dataset == ADS_HOURLY_DATASET,
        m.item_id == "",
        m.day <= window.end,
    ]
    if window.start is not None:
        conds.append(m.day >= window.start)
    stmt = select(m.day, m.segment, m.order_type, m.orders, m.gmv, m.extra).where(*conds)
    # one row per (day, hour): the placed-orders row when a day has both bases (the rule of
    # `shopee_recommendations.measure.campaign_days_of`), so a switched setting never doubles it
    chosen: dict[tuple[date, str], Any] = {}
    for r in (await session.execute(stmt)).mappings():
        slot = (r["day"], r["segment"])
        if slot not in chosen or r["order_type"] == PLACED:
            chosen[slot] = r
    by_day: dict[date, list[Any]] = {}
    for (day, _), r in chosen.items():
        by_day.setdefault(day, []).append(r)
    hours: dict[int, dict[str, Any]] = {}
    used = skipped = 0
    for rows in by_day.values():
        if {r["segment"] for r in rows} == {ADS_HOUR_ZERO}:
            skipped += 1
            continue
        used += 1
        for r in rows:
            if not str(r["segment"]).startswith("ads_hour_"):
                continue
            h = int(str(r["segment"]).rsplit("_", 1)[1])
            row = hours.setdefault(h, {"hour": h, "orders": None, "gmv": None, "cost": None})
            cost = (r["extra"] or {}).get("cost")
            for key, v in (("orders", r["orders"]), ("gmv", r["gmv"]), ("cost", cost)):
                if v is not None:
                    row[key] = (row[key] or Decimal(0)) + Decimal(str(v))
    if not hours:
        return None
    return {"hours": [hours[h] for h in sorted(hours)], "days": used, "days_skipped": skipped}


async def read_pack_prices(
    session: AsyncSession, window: ReadWindow, scope: ReadScope, *, top: int | None = DEFAULT_TOP
) -> AgentRead:
    """Per product and variation: orders, sold units, GMV, single units (units x pack) and the
    registry's price per single unit, the largest GMV first. A row's price uses only the sold
    units whose pack is known: ``pack_unknown_units`` are counted and left out of it (the price is
    None when no unit has a known pack, never 0). With ``scope.item_id``, that product only."""
    m = PackPriceDaily
    conds = _agent_where(m, window, scope)
    if scope.item_id is not None:
        conds.append(m.item_id == scope.item_id)
    stmt = (
        select(
            m.item_id,
            m.variation_id,
            func.sum(m.orders).label("orders"),
            func.sum(m.units).label("units"),
            func.sum(m.gmv).label("gmv"),
            func.sum(m.pack_units).label("pack_units"),
            func.sum(case((m.pack_units.is_(None), m.units), else_=0)).label("unknown_units"),
            func.sum(case((m.pack_units.is_(None), 0), else_=m.gmv)).label("known_gmv"),
            func.min(m.pack_count).label("pack_min"),
            func.max(m.pack_count).label("pack_max"),
            _last_day_col(m, window, scope),
        )
        .where(*conds)
        .group_by(m.item_id, m.variation_id)
        .order_by(func.sum(m.gmv).desc(), m.item_id, m.variation_id)
    )
    # the top cut is made here, after the products of the whole window are counted
    got = list((await session.execute(stmt)).mappings())
    total_products = len({r["item_id"] for r in got})
    rows = []
    last: date | None = _last_of(got)
    for r in got[: top or None]:
        packs, known_gmv = _int(r["pack_units"]), Decimal(str(r["known_gmv"] or 0))
        unknown_units = int(r["unknown_units"] or 0)
        # one pack figure only when every day states the same pack (a NULL day is not a pack)
        same = r["pack_min"] is not None and r["pack_min"] == r["pack_max"] and not unknown_units
        rows.append(
            {
                "item_id": r["item_id"],
                "variation_id": r["variation_id"],
                "orders": int(r["orders"]),
                "units": int(r["units"]),
                "gmv": Decimal(str(r["gmv"])),
                "pack_units": packs,
                "pack_unknown_units": unknown_units,
                "pack_count": int(r["pack_min"]) if same else None,
                "price_per_pack_unit": price_per_pack_unit(
                    known_gmv if packs is not None else None, packs
                ),
            }
        )
    return AgentRead(
        PACK_PRICES, window, scope, tuple(rows), {"products": total_products or None}, last_day=last
    )


async def read_agent(
    session: AsyncSession, kind: str, window: ReadWindow, scope: ReadScope
) -> AgentRead:
    """The read of one agent kind (the one dispatch Chat's data port calls). The hour read of a
    Shopee shop also carries Shopee's shop-level ads by hour (``ads``): a second table, a second
    query, never mixed into the rows, and none for a product (it has no ads part)."""
    if kind == BASKET_MIX:
        return await read_basket_mix(session, window, scope)
    if kind == ORDER_VALUE_BANDS:
        return await read_order_value_bands(session, window, scope)
    if kind == PRODUCT_PAIRS:
        return await read_product_pairs(session, window, scope)
    if kind == PACK_PRICES:
        return await read_pack_prices(session, window, scope)
    if kind == SALES_BY_HOUR:
        got = await read_sales_by_hour(session, window, scope)
        if scope.item_id is None:
            got = AgentRead(
                got.kind,
                got.window,
                got.scope,
                got.rows,
                got.totals,
                await read_ads_by_hour(session, window, scope),
                got.last_day,
            )
        return got
    raise KeyError(kind)


__all__ = [
    "AGENT_KINDS",
    "BASKET_MIX",
    "COLUMNS",
    "ORDER_VALUE_BANDS",
    "PACK_PRICES",
    "PRODUCT_PAIRS",
    "SALES_BY_HOUR",
    "AgentRead",
    "DayValues",
    "MetricRead",
    "ReadScope",
    "ReadWindow",
    "UnreadableId",
    "orders_from_threshold",
    "product_basket",
    "read_ads_by_hour",
    "read_agent",
    "read_basket_mix",
    "read_days",
    "read_order_value_bands",
    "read_pack_prices",
    "read_product_pairs",
    "read_sales_by_hour",
    "read_window",
]
