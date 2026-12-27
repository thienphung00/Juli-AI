"""Read side of the materialized metrics (P97 D85.2): the daily rows summed over a window.

``shopee_shop_metrics_daily`` / ``shopee_product_metrics_daily`` are rebuilt by
:mod:`.materialize` after each ingest write. A window is *usable* only when every one of its days
has a ``complete`` shop row (the day's totals are Shopee's own daily numbers); otherwise the
caller computes the window from the raw tables as before. Pure data classes plus two small
queries; no business rule here.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, NamedTuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.money import ZERO
from juli_backend.facts import anchor as facts_anchor
from juli_backend.facts.anchor import ORDER_TYPE_CONFIRMED
from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.models.shopee_metrics import (
    RESIDUAL_ITEM,
    ShopeeProductMetricsDaily,
    ShopeeShopMetricsDaily,
)
from juli_backend.models.shopee_profit import ShopeeOrderLine
from juli_backend.services.metrics.window_sum import (
    DAY_COMPONENTS,
    GATE_DAY_COMPONENTS,
    sum_days,
)
from juli_backend.services.shopee_analytics import tiktok_days
from juli_backend.services.shopee_analytics.windows import Window

ORDER_TYPE = ORDER_TYPE_CONFIRMED
#: the daily Shopee datasets a day's row is built from (``materialize.DAILY_DATASETS``)
DAILY_DATASETS = ("shop_overview", "traffic_overview", "shop_traffic")
#: = ``materialize.MATERIALIZED_PLATFORMS`` (P101 W3; the days a rebuild writes)
MATERIALIZED_PLATFORMS = frozenset({"shopee", "tiktok"})
#: = ``materialize.KNOWN_COST_GMV_KEY``: the day's known-cost GMV in ``detail`` (the R1 gate)
KNOWN_COST_GMV_KEY = "known_cost_gmv"
ROWS_MISSING_CODE = "rows_not_materialized"
ROWS_MISSING_TEXT = "Chưa có số liệu theo ngày cho khoảng này — đang tính lại."


class RowsNotMaterialized(Exception):
    """P99b (owner 2026-11-10): a window some of whose data days have no stored daily row. The
    screens show this state instead of numbers -- the raw-table path for a multi-day window is
    the old unspread period split and is never shown."""

    code = ROWS_MISSING_CODE
    message = ROWS_MISSING_TEXT

    def __init__(self, window: Window, missing: list[date]) -> None:
        super().__init__(f"{ROWS_MISSING_CODE}: {window.start}..{window.end}")
        self.window = window
        self.missing = missing

    def json(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "window": {"from": self.window.start.isoformat(), "to": self.window.end.isoformat()},
            "missing_days": len(self.missing),
            "first_missing": self.missing[0].isoformat() if self.missing else None,
        }


def _sum(values: list[Decimal | None]) -> Decimal | None:
    known = [v for v in values if v is not None]
    return sum(known, ZERO) if known else None


def _isum(values: list[int | None]) -> int | None:
    known = [v for v in values if v is not None]
    return sum(known) if known else None


@dataclass
class StoredProduct:
    item_id: str
    gmv: Decimal = ZERO
    orders: int = 0
    units: int = 0
    line_gmv: Decimal = ZERO
    line_orders: int = 0
    source: str = "order_lines"
    scaled: bool = False
    #: GAP-walk-n3: the product's settlement commission over its stored days (the gold rows'
    #: ``affiliate_commission``), the one figure its TTLK tile and column show; ``None`` = no
    #: stored day of the product states it
    affiliate_commission: Decimal | None = None


#: B5-3: Shopee's cancelled / returned day totals, as the stored day detail names them
OUTCOME_FIGURES = ("cancelled_gmv", "cancelled_orders", "returned_gmv", "returned_orders")


class OutcomeCover(NamedTuple):
    """One figure over a window's counted days: the sum of the days that carry it (``None`` when
    none does: unknown, never 0), the days that carry it and the counted days. ``covered ==
    counted`` is the full total, ``0 < covered < counted`` a partial one."""

    total: Decimal | None
    covered: int
    counted: int


def outcome_cover(values: list[Decimal | None]) -> OutcomeCover:
    """THE rule: a day carries the figure when its value is stated (a stated 0 included)."""
    got = [v for v in values if v is not None]
    return OutcomeCover(sum(got, ZERO) if got else None, len(got), len(values))


def outcome_rollup(rows: Any) -> dict[str, OutcomeCover]:
    """The window's four figures from the stored day rows' ``detail``. A day carries a figure
    when its key is PRESENT (``"0"`` = Shopee stated 0); an absent key (no Shopee total, or a row
    built before the marker existed) is not covered, never read as 0."""
    # the counted days are the live path's: a day with a Shopee day-total row (sources.gmv =
    # shop_totals); an order-line-only day has no total to carry the key
    days = [r for r in rows if (getattr(r, "sources", None) or {}).get("gmv") == "shop_totals"]
    return {
        name: outcome_cover(
            [
                None if (r.detail or {}).get(name) is None else Decimal(str(r.detail[name]))
                for r in days
            ]
        )
        for name in OUTCOME_FIGURES
    }


@dataclass
class StoredWindow:
    window: Window
    days_stored: int
    days_complete: int
    gmv: Decimal | None
    orders: int | None
    units: int | None
    views: int | None
    clicks: int | None
    ads_spend: Decimal | None
    ads_gmv: Decimal | None
    profit: Decimal | None
    margin_profit: Decimal | None
    buyer_paid_known: Decimal | None
    line_gmv: Decimal | None
    line_orders: int | None
    aov_sc_net_gmv: Decimal | None
    profit_partial: bool
    products: dict[str, StoredProduct] = field(default_factory=dict)
    residual_gmv: Decimal = ZERO
    #: owner #103 10a: the cancelled-after-confirmation share of the stored days (detail keys)
    cancelled_gmv: Decimal = ZERO
    cancelled_orders: int = 0
    #: B5-3: per figure (cancelled_gmv / cancelled_orders / returned_gmv / returned_orders) the sum
    #: over the stored days that carry it, and (covered days, counted days); empty = not tracked
    #: (read as full). A key absent from a day's detail is NOT covered, never 0.
    outcomes: dict[str, OutcomeCover] = field(default_factory=dict)
    sources: dict[str, str] = field(default_factory=dict)

    #: the days of the window that have a stored row (complete or not)
    days: frozenset[date] = frozenset()
    #: P100-A (B.17): the stored days whose order data arrived (shop đơn not NULL); only these
    #: days are in the sums -- a day without order data is "chưa có dữ liệu", never 0
    data_days: frozenset[date] = frozenset()
    #: product rows over their shop's đơn / GMV that day (stale period stamps), capped on read
    capped_rows: int = 0
    #: T5: a stored day has ad GMV but a NULL ``ads_spend`` (its source stated no cost): the
    #: summed ``ads_spend`` is a partial sum, never a spend
    ads_spend_unknown: bool = False
    #: R3 (D468b): the window's gold components, the sum of its day rows by
    #: ``metrics.window_sum.sum_days``; what a screen's profit, ladder and margins read
    components: dict[str, Decimal | None] = field(default_factory=dict)
    #: a day of the window whose profit the materializer withheld by rule (TikTok without an
    #: ads spend source, ``detail.profit_reason``): the window keeps the line computation
    profit_withheld: bool = False
    #: GAP-walk-e3: each stored day's gold components (:func:`day_components`), what a day shown
    #: as its own window reads (``gold_window.day_profit_shown``)
    day_components: dict[date, dict[str, Decimal | None]] = field(default_factory=dict)

    @property
    def days_with_data(self) -> int:
        return len(self.data_days)

    @property
    def usable(self) -> bool:
        return self.days_complete == self.window.days and self.gmv is not None

    def missing(self, data_days: frozenset[date]) -> list[date]:
        """The window's data days (order lines or daily Shopee rows) with no stored row."""
        return sorted(d for d in data_days if d not in self.days)


async def load_stored(
    session: AsyncSession, shop_id: uuid.UUID, window: Window
) -> StoredWindow | None:
    """The window's stored rows summed; None when no day of it is stored."""
    rows = (
        (
            await session.execute(
                select(ShopeeShopMetricsDaily).where(
                    ShopeeShopMetricsDaily.shop_id == shop_id,
                    ShopeeShopMetricsDaily.order_type == ORDER_TYPE,
                    ShopeeShopMetricsDaily.day >= window.start,
                    ShopeeShopMetricsDaily.day <= window.end,
                )
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return None
    all_rows = rows
    rows = [r for r in rows if r.orders is not None]  # P100-A: the days with order data only
    shop_day = {r.day: r for r in rows}
    prows = (
        (
            await session.execute(
                select(ShopeeProductMetricsDaily).where(
                    ShopeeProductMetricsDaily.shop_id == shop_id,
                    ShopeeProductMetricsDaily.order_type == ORDER_TYPE,
                    ShopeeProductMetricsDaily.day >= window.start,
                    ShopeeProductMetricsDaily.day <= window.end,
                )
            )
        )
        .scalars()
        .all()
    )
    products: dict[str, StoredProduct] = {}
    residual = ZERO
    n_capped = 0
    for p in prows:
        day = shop_day.get(p.day)
        if day is None:  # no order data that day: a stale stamp, never part of a window
            continue
        if p.item_id == RESIDUAL_ITEM:
            residual += p.gmv
            continue
        orders, gmv = capped(p.orders, p.gmv, day)
        n_capped += (orders, gmv) != (p.orders, p.gmv)
        acc = products.setdefault(p.item_id, StoredProduct(p.item_id))
        acc.gmv += gmv
        acc.orders += orders
        acc.units += p.units
        acc.line_gmv += p.line_gmv
        acc.line_orders += p.line_orders
        acc.source = p.source
        acc.scaled = acc.scaled or p.scaled_to_totals
        if p.affiliate_commission is not None:
            acc.affiliate_commission = (acc.affiliate_commission or ZERO) + p.affiliate_commission
    by_col: dict[str, set[str]] = defaultdict(set)
    for r in rows:
        for col, tag in (r.sources or {}).items():
            by_col[col].add(str(tag))
    sources = {c: "+".join(sorted(tags)) for c, tags in by_col.items()}
    net = [
        None
        if (r.detail or {}).get("aov_sc_net_gmv") is None
        else Decimal(str(r.detail["aov_sc_net_gmv"]))
        for r in rows
    ]
    outcomes = outcome_rollup(rows)
    gold_days = [day_components(r) for r in all_rows]
    return StoredWindow(
        window=window,
        days_stored=len(all_rows),
        days_complete=sum(1 for r in rows if r.complete),
        gmv=_sum([r.gmv for r in rows]),
        orders=_isum([r.orders for r in rows]),
        units=_isum([r.units for r in rows]),
        views=_isum([r.views for r in rows]),
        clicks=_isum([r.product_clicks for r in rows]),
        ads_spend=_sum([r.ads_spend for r in rows]),
        ads_gmv=_sum([r.ads_gmv for r in rows]),
        ads_spend_unknown=any(r.ads_gmv is not None and r.ads_spend is None for r in rows),
        profit=_sum([known_profit(r) for r in rows]),
        margin_profit=_sum([r.margin_profit for r in rows]),
        buyer_paid_known=_sum([r.buyer_paid_known for r in rows]),
        line_gmv=_sum([r.line_gmv for r in rows]),
        line_orders=_isum([r.line_orders for r in rows]),
        aov_sc_net_gmv=_sum(net),
        profit_partial=any((r.detail or {}).get("profit_partial") for r in rows),
        products=products,
        residual_gmv=residual,
        cancelled_gmv=outcomes["cancelled_gmv"].total or ZERO,
        cancelled_orders=int(outcomes["cancelled_orders"].total or 0),
        outcomes=outcomes,
        sources=sources,
        days=frozenset(r.day for r in all_rows),
        data_days=frozenset(shop_day),
        capped_rows=n_capped,
        components=sum_days(gold_days),
        profit_withheld=any((r.detail or {}).get(tiktok_days.PROFIT_REASON_KEY) for r in rows),
        day_components={r.day: c for r, c in zip(all_rows, gold_days, strict=True)},
    )


def day_components(row: ShopeeShopMetricsDaily) -> dict[str, Decimal | None]:
    """One gold day as the additive figures :func:`metrics.window_sum.sum_days` sums.

    ``profit`` is the stored figure as written (a day without a known-cost order stores
    ``-spend``: the window charges every day's ad spend, owner 02/12). ``other_marketing`` has no
    writer: the profit engine charges 0 (``shop_profit``'s ``other_marketing_costs`` is never
    passed), so a day with order data states 0 -- derived here, in memory, so the window's
    ``cost_other`` / ``cost_total`` keep it (prod probe 2026-12-21: the column is 100 % NULL)."""
    detail = row.detail or {}
    known = detail.get(KNOWN_COST_GMV_KEY)
    out: dict[str, Decimal | None] = {c: getattr(row, c, None) for c in DAY_COMPONENTS}
    out["orders"] = None if row.orders is None else Decimal(row.orders)
    out["known_cost_gmv"] = None if known is None else Decimal(str(known))
    for comp in GATE_DAY_COMPONENTS:  # absent on a row built before ROWS_VERSION 24
        raw = detail.get(comp)
        out[comp] = None if raw is None else Decimal(str(raw))
    if out["other_marketing"] is None and row.orders is not None:
        out["other_marketing"] = ZERO
    return out


def no_costed_order(row: ShopeeShopMetricsDaily) -> bool:
    """The stored day has orders but no costed line (``buyer_paid_known`` empty): the one test
    behind :func:`known_profit`, public so a reader of the day (Đo lường) never keeps a copy."""
    return bool(row.orders and not row.buyer_paid_known)


def known_profit(row: ShopeeShopMetricsDaily) -> Decimal | None:
    """P100-A (A.2): a stored day's profit, None when the day has orders but no costed line
    (``buyer_paid_known`` empty): rows built before the fix hold -ads_spend there, never a
    profit of the day's orders."""
    if no_costed_order(row):
        return None
    return row.profit


def capped(orders: int, gmv: Decimal, shop: ShopeeShopMetricsDaily) -> tuple[int, Decimal]:
    """P100-A (A.3): a product never out-sells its shop on a day. Rows built before the P99
    spread (period totals stamped on one day) are held to the shop's đơn / GMV of that day."""
    if shop.orders is not None and orders > shop.orders:
        orders = shop.orders
    if shop.gmv is not None and gmv > shop.gmv:
        gmv = shop.gmv
    return orders, gmv


async def data_days_in(
    session: AsyncSession, shop_id: uuid.UUID, window: Window
) -> frozenset[date]:
    """The days of ``window`` the shop has order lines, daily Shopee rows or (TikTok) daily
    product analytics for -- the days the metrics rebuild writes a stored row for
    (``materialize.data_days``)."""
    lines = await session.execute(
        select(ShopeeOrderLine.day)
        .where(
            ShopeeOrderLine.shop_id == shop_id,
            ShopeeOrderLine.day >= window.start,
            ShopeeOrderLine.day <= window.end,
        )
        .distinct()
    )
    out = set(lines.scalars().all())
    daily = await session.execute(
        select(PlatformDailyMetric.day)
        .where(
            PlatformDailyMetric.shop_id == shop_id,
            PlatformDailyMetric.platform.in_(MATERIALIZED_PLATFORMS),
            PlatformDailyMetric.dataset.in_(DAILY_DATASETS),
            PlatformDailyMetric.day >= window.start,
            PlatformDailyMetric.day <= window.end,
        )
        .distinct()
    )
    out.update(daily.scalars().all())
    # P101 W3: a TikTok shop's days with daily product analytics (none for a Shopee shop)
    out.update(
        d
        for d in await tiktok_days.analytics_days(session, shop_id)
        if window.start <= d <= window.end
    )
    return frozenset(out)


# ------------------------------------------------------------------ gold days for decision code
# w4-r4 (ETL-R4, D667): the cards, measurement, diagnosis and Ops readers outside this package
# read gold through these two functions, never by naming a gold money column themselves.


@dataclass(frozen=True)
class GoldShopDay:
    """One stored shop day with order data (``orders`` not NULL)."""

    gmv: Decimal | None
    orders: int
    #: :func:`known_profit`: None when the day has orders but no costed line
    profit: Decimal | None
    #: doanh thu thực of the day (the margin's denominator); None = unknown
    buyer_paid_known: Decimal | None
    line_gmv: Decimal | None
    #: :func:`no_costed_order`
    no_costed_order: bool


@dataclass(frozen=True)
class GoldProductDay:
    """One stored product day (the residual row is never one). ``line_gmv`` / ``line_orders``
    are the kept paid lines (a paid-then-cancelled order out, owner #99); ``gmv`` / ``orders``
    the split scaled to the shop totals."""

    gmv: Decimal
    orders: int
    units: int
    line_gmv: Decimal
    line_orders: int
    #: after the product's ad cost (decision #39); None = unknown
    profit: Decimal | None


@dataclass(frozen=True)
class GoldDays:
    """A shop's gold days over a span: only days with order data are in it (a day without one
    is "chưa có dữ liệu", never 0); product rows only on those days."""

    shop: dict[date, GoldShopDay] = field(default_factory=dict)
    products: dict[str, dict[date, GoldProductDay]] = field(default_factory=dict)

    @property
    def data_days(self) -> frozenset[date]:
        return frozenset(self.shop)


async def load_gold_days(
    session: AsyncSession,
    shop_id: uuid.UUID,
    first: date,
    last: date,
    *,
    item_id: str | None = None,
    products: bool = True,
) -> GoldDays:
    """The stored days ``first..last`` one by one: the shop rows with order data and (unless
    ``products`` is False) the product rows of those days, one product when ``item_id`` is
    given. Values as stored: no capping, no scaling."""
    s = ShopeeShopMetricsDaily
    srows = (
        await session.scalars(
            select(s).where(
                s.shop_id == shop_id,
                s.order_type == ORDER_TYPE,
                s.day >= first,
                s.day <= last,
                s.orders.is_not(None),
            )
        )
    ).all()
    shop = {
        r.day: GoldShopDay(
            gmv=r.gmv,
            orders=int(r.orders or 0),
            profit=known_profit(r),
            buyer_paid_known=r.buyer_paid_known,
            line_gmv=r.line_gmv,
            no_costed_order=no_costed_order(r),
        )
        for r in srows
    }
    out = GoldDays(shop=shop)
    if not products or not shop:
        return out
    p = ShopeeProductMetricsDaily
    where = [
        p.shop_id == shop_id,
        p.order_type == ORDER_TYPE,
        p.variation_id.is_(None),
        p.item_id != RESIDUAL_ITEM,
        p.day >= first,
        p.day <= last,
    ]
    if item_id is not None:
        where.append(p.item_id == item_id)
    for r in (await session.scalars(select(p).where(*where))).all():
        if r.day not in shop:  # a stale stamp on a day without order data
            continue
        out.products.setdefault(r.item_id, {})[r.day] = GoldProductDay(
            gmv=r.gmv,
            orders=r.orders,
            units=r.units,
            line_gmv=r.line_gmv,
            line_orders=r.line_orders,
            profit=r.profit,
        )
    return out


async def window_gmv(
    session: AsyncSession, shop_id: uuid.UUID, days: int
) -> tuple[date | None, Decimal | None]:
    """The registry's ``days``-day GMV ending on the newest complete day
    (``facts.anchor.last_complete_day``): ``metrics.window_sum.sum_days`` over the stored days
    of the window (a day without order data is no day of it). ``(None, None)`` when no day is
    complete; the GMV is None when no day of the window states one."""
    anchor = await facts_anchor.last_complete_day(session, shop_id)
    if anchor is None:
        return None, None
    s = ShopeeShopMetricsDaily
    rows = (
        await session.scalars(
            select(s).where(
                s.shop_id == shop_id,
                s.order_type == ORDER_TYPE,
                s.day >= anchor - timedelta(days=days - 1),
                s.day <= anchor,
            )
        )
    ).all()
    return anchor, sum_days(day_components(r) for r in rows)["gmv"]
