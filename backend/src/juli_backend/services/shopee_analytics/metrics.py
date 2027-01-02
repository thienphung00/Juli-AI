"""WindowTotals: a window's totals from its gold days, which every Shopee screen reads (D85.2).

R3 (D456): the metrics registry (``services/metrics``) is the only read model for business
numbers. This module no longer holds a formula: its AOV / CTR / CTOR are registry reads over the
totals below; what stays here is the window's totals (GMV, đơn, lượt xem, lượt nhấp), the product
splits and the coverage. ``ShopMetrics`` is the old name, kept as a shim for the exports
(``profit_bridge``, ``collect``) until ``w4-r4`` removes it;
``tests/unit/test_r3_shopmetrics_ratchet.py`` names every file that still reads it.

Before this module Tổng quan, Phân tích, Sản phẩm, Luồng, the builder's catalogue, the cards and
Kế hoạch each picked their own GMV, window and AOV. Now:

- **Headline GMV and Đơn** are Shopee's shop totals (``PeriodView.shop_gmv`` / ``shop_orders``:
  the daily totals the Connector reads, the file period as fallback, the order lines only when
  neither exists). Nothing else is called "GMV" on a screen.
- **Splits** (per product GMV, units, đơn có sản phẩm) come from the order lines **scaled to the
  totals**: ``line GMV x (shop GMV / line GMV)``, allocated in whole đồng by largest remainder so
  the products add up to the shop GMV exactly. Without order lines the product-period totals stand
  in, scaled the same way -- except on one day of a longer period: then the period is spread
  over its days by the shop's daily shares (P99, :mod:`.period_spread`), never stamped on the day.
- **One AOV** = shop GMV ÷ shop đơn. The Seller Centre AOV (lines, minus the shop voucher) is a
  labelled second line, never the headline.
- **Funnel** (lượt xem, CTR, CTOR) from the stored source funnel when the window has its rows
  (P98 / ADR-122 d.2, :mod:`.funnel`), else the shop flow table; CTOR = shop đơn ÷ lượt nhấp, so
  CTOR x CTR x views x AOV is the headline GMV.
- **One window**: the screens resolve their window from the one anchor
  (:mod:`juli_backend.facts.anchor`): 30 days ending on the last day with Shopee's daily
  totals, or the last complete materialized day when that differs; the payload names that day.

Pure over a :class:`PeriodView`; no I/O.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any

from juli_backend.services.metrics.components import resolve_cancelled
from juli_backend.services.metrics.compute import order_basis_label_vi
from juli_backend.services.shopee_analytics.compute import SCREEN_POLICIES, PeriodView
from juli_backend.services.shopee_analytics.fmt import num, pct, platform_name, ratio
from juli_backend.services.shopee_analytics.funnel import (
    BASIS_SOURCES,
    CTOR_NOTE,
    base_from_rows,
    known_total,
)
from juli_backend.services.shopee_analytics.loaders import product_totals_for
from juli_backend.services.shopee_analytics.stored import StoredWindow
from juli_backend.services.shopee_analytics.windows import Anchor, Window
from juli_backend.services.shopee_profit import registry_ratios as rr
from juli_backend.services.shopee_profit.money import ZERO, pct_points, safe_div
from juli_backend.services.shopee_profit.order_profit import (
    counts_in_product_sales,
    counts_in_sales,
)
from juli_backend.services.shopee_profit.shop_profit import gate_profit, known_cost_profit

if TYPE_CHECKING:
    from juli_backend.services.shopee_analytics.period_spread import SpreadDay

BASIS_SHOP_TOTALS = "shop_totals"
BASIS_ORDER_LINES = "order_lines"
SPLIT_SCALED_LINES = "scaled_order_lines"
SPLIT_PRODUCT_PERIOD = "scaled_product_period"
#: P99: a period total spread over its days by the shop's daily shares (:mod:`.period_spread`)
SPLIT_SPREAD_PERIOD = "spread_product_period"
SPLIT_LINES = "order_lines"

GMV_LABEL = "GMV shop (Shopee)"
AOV_LABEL = "AOV = GMV shop ÷ đơn shop"
AOV_SC_LABEL = "AOV theo Seller Centre (GMV trừ voucher shop ÷ đơn)"
SPLIT_NOTE = (
    "Sản phẩm: dòng đơn hàng nhân với (GMV shop ÷ GMV dòng đơn) nên cộng lại đúng bằng GMV shop."
)


#: owner #103 10a: the orders cancelled after Shopee confirmed them: inside the shop total, in no
#: product, their own row (never the residual / unassigned one)
CANCELLED_LABEL = "Đơn hủy sau xác nhận"


def cancelled_share(pairs: Iterable[tuple[Any, Any]], scale: Decimal | None) -> tuple[Decimal, int]:
    """(GMV scaled like the products, đơn) of the sale lines that were cancelled."""
    lines = [ln for ln, _ in pairs if counts_in_sales(ln) and not counts_in_product_sales(ln)]
    gmv = sum((ln.order_value for ln in lines), ZERO) * (scale if scale is not None else Decimal(1))
    gmv = gmv.quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return gmv, len({ln.order_id for ln in lines})


def cancelled_row(
    gmv: Decimal | None, orders: int | None, unknown: bool = False
) -> dict[str, Any] | None:
    """The own row, only when Shopee's total states it and it is non-zero (unknown = no row)."""
    if unknown or (not gmv and not orders):
        return None
    return {"label": CANCELLED_LABEL, "gmv": num(gmv), "orders": orders or 0}


def cancelled_coverage(days: tuple[int, int] | None, unknown: bool) -> dict[str, Any] | None:
    """The cancelled figure's coverage as data (no caption): days with the total, counted days
    and their share; ``None`` when unknown (nothing to cover). Full = 1.0."""
    if unknown:
        return None
    if days is None:
        return {"days_with": None, "days": None, "share": 1.0}
    return {"days_with": days[0], "days": days[1], "share": days[0] / days[1] if days[1] else 1.0}


def cancelled_is_complete(days: tuple[int, int] | None, unknown: bool) -> bool:
    """True when Shopee's cancelled total covers exactly 100 % of the counted days (``None`` =
    not tracked = full). What is derived from the figure is known only then."""
    if unknown:
        return False
    return days is None or (days[1] > 0 and days[0] == days[1])


def unattributed_of(
    gmv: Decimal | None, products: Decimal, cancelled: Decimal, complete: bool
) -> Decimal | None:
    """The shop GMV in no product and no cancelled row: derived from the cancelled figure, so a
    dash (``None``, never 0) while that figure is incomplete."""
    if not complete:
        return None
    return gmv - products - cancelled if gmv is not None else ZERO


def cancelled_of(view: PeriodView) -> tuple[Decimal, int, bool]:
    """(GMV, đơn, unknown) of the cancelled-after-confirm orders: THE single definition (registry
    ids ``cancelled_gmv`` / ``cancelled_orders``) = Shopee's own day totals of the window. The
    order lines are never a fallback (a cancelled line may be outside Shopee's total): no total is
    unknown, shown as no row, never a scaled guess."""
    totals = view.data.totals
    held_orders = getattr(totals, "cancelled_orders", None)
    gmv = resolve_cancelled(getattr(totals, "cancelled_gmv", None))
    orders = resolve_cancelled(None if held_orders is None else Decimal(held_orders))
    return gmv.value, int(orders.value), gmv.unknown or orders.unknown


def outcome_days_of(held: Mapping[str, tuple[int, int]], prefix: str) -> tuple[int, int] | None:
    """(days with Shopee's ``prefix`` total, counted days), the lower of the pair's two figures
    (``cancelled`` / ``returned``); ``None`` = not tracked = the full total."""
    pairs = [held[k] for k in (f"{prefix}_gmv", f"{prefix}_orders") if k in held]
    return min(pairs, key=lambda p: (p[0], -p[1])) if pairs else None


def cancelled_coverage_of(view: PeriodView) -> tuple[int, int] | None:
    """The window's cancelled coverage (see :func:`outcome_days_of`)."""
    return outcome_days_of(getattr(view.data.totals, "outcome_days", None) or {}, "cancelled")


def returned_coverage_of(view: PeriodView) -> tuple[int, int] | None:
    """The window's returned coverage (see :func:`outcome_days_of`)."""
    return outcome_days_of(getattr(view.data.totals, "outcome_days", None) or {}, "returned")


def allocate(total: Decimal, parts: dict[str, Decimal]) -> dict[str, Decimal]:
    """Split ``total`` (rounded to whole đồng) over ``parts`` in proportion to their weights,
    largest remainder first, so the pieces add up to the total exactly. Ties break on the key."""
    whole = total.quantize(Decimal(1), rounding=ROUND_HALF_UP)
    weight = sum(parts.values(), ZERO)
    if weight <= 0 or not parts:
        return {k: ZERO for k in parts}
    raw = {k: whole * v / weight for k, v in parts.items()}
    floors = {k: v.to_integral_value(rounding="ROUND_FLOOR") for k, v in raw.items()}
    left = int(whole - sum(floors.values(), ZERO))
    order = sorted(parts, key=lambda k: (-(raw[k] - floors[k]), k))
    for k in order[: max(left, 0)]:
        floors[k] += 1
    return floors


@dataclass(frozen=True)
class ProductSplit:
    """One product's share of the shop totals (see the module docstring)."""

    item_id: str
    gmv: Decimal
    orders: int
    units: int
    line_gmv: Decimal
    line_orders: int
    basis: str
    #: the shop's units of this product's lines, cancelled ones included (the shop total holds
    #: them, owner #99); ``None`` = the same as ``units``
    shop_units: int | None = None


@dataclass(frozen=True)
class WindowTotals:
    window: Window
    gmv: Decimal | None
    orders: int | None
    gmv_basis: str
    views: int | None
    clicks: int | None
    ad_spend: Decimal | None  # None = no ad-cost data for the window (owner #99)
    ads_roas_placed: Decimal | None
    profit: Decimal | None
    profit_is_partial: bool
    margin_pct: Decimal | None
    aov_seller_centre: Decimal | None
    line_gmv: Decimal
    line_orders: int
    gmv_scale: Decimal | None
    splits: dict[str, ProductSplit] = field(default_factory=dict)
    anchor: Anchor | None = None
    #: the part of the shop GMV no order line explains (stored, never spread over the products)
    unattributed_gmv: Decimal | None = ZERO
    #: "tables" = summed from the materialized daily rows, "raw" = computed from the raw tables
    read_from: str = "raw"
    sources: dict[str, str] = field(default_factory=dict)
    #: where views / clicks come from (P98 / ADR-122 d.2): "source_funnel" = the stored funnel
    #: per source, "flow_tables" = the traffic tables (before the source rows exist)
    funnel_basis: str = "flow_tables"
    #: P100-A (B.17): the window's days whose order data arrived (the only days in the totals)
    days_with_data: int | None = None
    #: the shop's stored units (cancelled lines included, owner #99); ``None`` = sum the splits
    shop_units: int | None = None
    #: owner #103 10a: the cancelled-after-confirmation share (inside the shop GMV, in no product)
    cancelled_gmv: Decimal = ZERO
    cancelled_orders: int = 0
    #: True = Shopee stated no cancelled day total for the window: unknown (no row), not 0
    cancelled_unknown: bool = False
    #: B5-3: (days with Shopee's cancelled total, counted days); ``None`` = the full total
    cancelled_days: tuple[int, int] | None = None
    #: B5-3 F7: Shopee's returned total coverage as data (days with it, counted days)
    returned_days: tuple[int, int] | None = None
    returned_unknown: bool = False

    @property
    def cancelled_complete(self) -> bool:
        return cancelled_is_complete(self.cancelled_days, self.cancelled_unknown)

    def coverage(self) -> dict[str, Any]:
        """ "N/30 ngày có dữ liệu": the one coverage every surface of this window shows."""
        days = self.window.days
        n = self.days_with_data
        return {
            "days_with_data": n,
            "window_days": days,
            "label": None if n is None else f"{n}/{days} ngày có dữ liệu",
        }

    # ------------------------------------------------------------------ derived
    @property
    def aov(self) -> Decimal | None:
        """The one AOV: shop GMV ÷ shop đơn."""
        if self.gmv is None or not self.orders:
            return None
        return rr.aov(self.gmv, self.orders)

    @property
    def ctr(self) -> Decimal | None:
        if self.views is None or self.clicks is None:
            return None
        return rr.ctr(self.clicks, self.views)

    @property
    def ctor(self) -> Decimal | None:
        if self.clicks is None or self.orders is None:
            return None
        return rr.ctor(self.orders, self.clicks)

    @property
    def units(self) -> int:
        if self.shop_units is not None:
            return self.shop_units
        return sum(s.units if s.shop_units is None else s.shop_units for s in self.splits.values())

    def split(self, item_id: str) -> ProductSplit | None:
        return self.splits.get(item_id)

    def gmv_of(self, item_id: str) -> Decimal | None:
        s = self.splits.get(item_id)
        return None if s is None else s.gmv

    # --------------------------------------------------------------------- json
    def json(self, platform: str = "shopee") -> dict[str, Any]:
        return {
            "window": self.window.json(),
            "anchor": None if self.anchor is None else self.anchor.json(),
            "gmv": num(self.gmv),
            "gmv_label": GMV_LABEL.replace("Shopee", platform_name(platform)),
            "gmv_basis": self.gmv_basis,
            "orders": self.orders,
            "aov": num(self.aov),
            "aov_label": AOV_LABEL,
            "aov_seller_centre": num(self.aov_seller_centre),
            "aov_seller_centre_label": AOV_SC_LABEL,
            "units": self.units or None,
            "views": self.views,
            "clicks": self.clicks,
            "ctr": ratio(self.ctr),
            "ctor": ratio(self.ctor),
            "ctor_note": CTOR_NOTE,
            # ETL-G1 gap 6 (Q6): the đơn basis as a qualifier beside the value, never in a label
            "ctor_basis": order_basis_label_vi("ctor"),
            "funnel_basis": self.funnel_basis,
            "ad_spend": num(self.ad_spend),
            "ads_roas_placed": ratio(self.ads_roas_placed, 2),
            "roas_basis": order_basis_label_vi("roas"),
            "profit": num(self.profit),
            "profit_is_partial": self.profit_is_partial,
            "margin_pct": pct(self.margin_pct),
            "line_gmv": num(self.line_gmv),
            "line_orders": self.line_orders,
            "gmv_scale": ratio(self.gmv_scale),
            "unattributed_gmv": num(self.unattributed_gmv),
            "cancelled_after_confirm": cancelled_row(
                self.cancelled_gmv, self.cancelled_orders, self.cancelled_unknown
            ),
            "cancelled_known": not self.cancelled_unknown,
            "cancelled_complete": self.cancelled_complete,
            "cancelled_coverage": cancelled_coverage(self.cancelled_days, self.cancelled_unknown),
            "returned_coverage": cancelled_coverage(self.returned_days, self.returned_unknown),
            "read_from": self.read_from,
            "sources": dict(self.sources),
            "split_note": SPLIT_NOTE,
            "coverage": self.coverage(),
        }


def _spread_splits(spread: Mapping[str, SpreadDay], gmv: Decimal | None) -> dict[str, ProductSplit]:
    """A day's splits from its spread period totals (P99): đơn as spread; GMV = the spread
    period Doanh số, fitted inside the shop's GMV of the day (scaled down, never up, so every
    product keeps about its period AOV and the rest stays unattributed)."""
    picked = {i: s for i, s in spread.items() if s.orders is not None and s.gmv is not None}
    expected = {i: s.gmv for i, s in picked.items() if s.gmv is not None and s.gmv > 0}
    total = sum(expected.values(), ZERO)
    target = total if gmv is None else min(max(gmv, ZERO), total)
    shares = allocate(target, expected) if total > 0 else {}
    return {
        i: ProductSplit(i, shares.get(i, ZERO), s.orders or 0, 0, ZERO, 0, SPLIT_SPREAD_PERIOD)
        for i, s in picked.items()
        if s.orders or i in expected
    }


def _splits(
    view: PeriodView,
    gmv: Decimal | None,
    orders: int | None,
    spread: Mapping[str, SpreadDay] | None = None,
    cancelled_in_total: Decimal = ZERO,
) -> tuple[dict[str, ProductSplit], Decimal | None, Decimal | None]:
    """Per product: order lines (all listings, excluded ones too, so the shop adds up) scaled to
    the shop totals. Returns the splits and the GMV / đơn scale factors. ``spread`` = the day's
    share of the product period totals (P99), used instead of the totals on a day without
    order lines."""
    line_gmv: dict[str, Decimal] = defaultdict(lambda: ZERO)
    units: dict[str, int] = defaultdict(int)
    order_ids: dict[str, set[str]] = defaultdict(set)
    # owner #99 + 05/12: Shopee's shop total holds the cancelled-after-confirm amount it STATES
    # (``cancelled_in_total``, its day totals) and nothing else of the cancelled lines. The scale is
    # made with the NON-cancelled sale lines against the total less that amount, so a cancelled
    # order outside Shopee's total never shrinks the products (products + cancelled = the shop)
    canc_gmv: dict[str, Decimal] = defaultdict(lambda: ZERO)
    canc_units: dict[str, int] = defaultdict(int)
    canc_orders: dict[str, set[str]] = defaultdict(set)
    for ln, _ in view.pairs:
        if not counts_in_sales(ln):
            continue  # a returned order is no sale (T5 D2)
        line_gmv[ln.product_id] += ln.order_value
        units[ln.product_id] += ln.qty
        order_ids[ln.product_id].add(ln.order_id)
        if not counts_in_product_sales(ln):
            canc_gmv[ln.product_id] += ln.order_value
            canc_units[ln.product_id] += ln.qty
            canc_orders[ln.product_id].add(ln.order_id)
    kept_gmv = {i: line_gmv[i] - canc_gmv[i] for i in line_gmv}
    total_line_gmv = sum(line_gmv.values(), ZERO)
    total_kept_gmv = sum(kept_gmv.values(), ZERO)
    # batch 8 G3: the đơn basis follows the GMV basis. Shopee's total holds the cancelled amount it
    # states (``cancelled_in_total``): its đơn then hold the cancelled orders too, so the lines are
    # counted with them. A cancelled order outside the total is outside the đơn as well:
    # only the kept orders are the basis.
    total_line_orders = view.line_orders if cancelled_in_total > 0 else view.sale_line_orders
    if total_line_gmv > 0:
        product_gmv = None if gmv is None else max(gmv - cancelled_in_total, ZERO)
        if product_gmv is None:
            scale = None
        else:  # no kept line (only cancelled ones): the products are 0, the scale stays 1
            scale = product_gmv / total_kept_gmv if total_kept_gmv > 0 else Decimal(1)
        o_scale = (
            Decimal(orders) / Decimal(total_line_orders)
            if orders is not None and total_line_orders
            else None
        )
        shares = allocate(product_gmv, kept_gmv) if product_gmv is not None else dict(kept_gmv)
        out = {}
        for i in line_gmv:
            kept_orders = order_ids[i] - canc_orders[i]
            own = shares[i]
            out[i] = ProductSplit(
                i,
                own.quantize(Decimal(1), rounding=ROUND_HALF_UP),
                _round(Decimal(len(kept_orders)) * (o_scale or Decimal(1))),
                _round(Decimal(units[i] - canc_units[i]) * (scale or Decimal(1))),
                line_gmv[i] - canc_gmv[i],
                len(kept_orders),
                SPLIT_SCALED_LINES if scale is not None else SPLIT_LINES,
                _round(Decimal(units[i]) * (scale or Decimal(1))),
            )
        return out, scale, o_scale
    if spread and any(s.orders is not None for s in spread.values()):
        return _spread_splits(spread, gmv), None, None
    # no order lines: Shopee's own per-product totals stand in, scaled the same way
    shopee = product_totals_for(view.data.product_flows, view.data.lines)
    if not shopee:
        return {}, None, None
    weights = {i: g for i, (g, _) in shopee.items() if g > 0}
    total = sum(weights.values(), ZERO)
    if total <= 0:
        return {}, None, None
    shares = allocate(gmv, weights) if gmv is not None else weights
    scale = gmv / total if gmv is not None else None
    out = {
        i: ProductSplit(
            i,
            shares[i],
            _period_orders(int(shopee[i][1]), scale, orders),
            0,
            weights[i],
            int(shopee[i][1]),
            SPLIT_PRODUCT_PERIOD,
        )
        for i in weights
    }
    return out, scale, None


def _period_orders(period_orders: int, scale: Decimal | None, shop_orders: int | None) -> int:
    """P100-A (A.3): a product's đơn from a Shopee period that is not the window's -- scaled like
    its GMV (the window's share of the period, so its AOV stays the period's) and never more
    than the shop's đơn. The period total used to be stamped on the window unscaled."""
    got = period_orders if scale is None else _round(Decimal(period_orders) * scale)
    return got if shop_orders is None else min(got, shop_orders)


def _round(value: Decimal) -> int:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _funnel(view: PeriodView) -> tuple[int | None, int | None]:
    table = view.flows.shop if view.flows else None
    if table is None:
        return None, None
    flows = [r for r in table.rows if not r.is_residual]
    views = sum((r.views for r in flows if r.views is not None), 0)
    clicks = sum((r.clicks for r in flows if r.clicks is not None), 0)
    return views or None, clicks or None


def _aov_seller_centre(view: PeriodView) -> Decimal | None:
    sales = [ln for ln, _ in view.pairs if counts_in_product_sales(ln)]  # batch 8 A3
    orders = len({ln.order_id for ln in sales})
    if not orders:
        return None
    gmv = sum((ln.order_value for ln in sales), ZERO)
    voucher = sum((ln.shop_voucher_share for ln in sales), ZERO)
    return (gmv - voucher) / Decimal(orders)


def shop_metrics(
    view: PeriodView,
    anchor: Anchor | None = None,
    *,
    spread: Mapping[str, SpreadDay] | None = None,
) -> WindowTotals:
    """The window's core numbers, once. Every screen's headline comes from here. ``spread``: the
    rebuild's per-day share of longer Shopee periods (P99, :mod:`.period_spread`)."""
    gmv, orders = view.shop_gmv, view.shop_orders
    cancelled = cancelled_of(view)
    cancelled_days = cancelled_coverage_of(view)
    complete = cancelled_is_complete(cancelled_days, cancelled[2])
    # the same figure scales the products live and, day by day, in the stored rows: a partial
    # sum is applied as stated (an unknown one is 0), so both paths give the same product GMV
    splits, scale, _ = _splits(view, gmv, orders, spread, cancelled[0])
    views, clicks = _funnel(view)
    daily = view.data.ads_daily
    p = view.profit
    profit: Decimal | None = p.profit
    if profit is not None and scale is not None and view.line_gmv > 0:
        profit = profit * scale
    elif profit is None:
        # ETL-G1 gap 2 (Q218, D97, D322 (1)): ONE known-order rule. Below 100 % coverage the
        # window's profit is the whole-order figure (an order with any unknown line is out),
        # behind the 70-100 % gate (D98): never the covered lines of a partly costed order, never
        # scaled to the shop GMV, ``None`` without a known-cost order (P100-A A.2)
        profit = gate_profit(
            known_cost_profit(
                p,
                view.pairs,
                gmv,
                daily.spend_by_day,
                ads_known=view.ads.known_spend is not None,
                cancelled_gmv=None if cancelled[2] else cancelled[0],
                headline_checkable=view.data.totals.gmv is not None and gmv == view.data.totals.gmv,
            )
        ).profit
    totals_ok = view.data.totals.gmv is not None and gmv == view.data.totals.gmv
    gmv_tag = "shop_totals" if totals_ok else "order_lines"
    return WindowTotals(
        window=view.window,
        gmv=gmv,
        orders=orders,
        gmv_basis=BASIS_SHOP_TOTALS if totals_ok else BASIS_ORDER_LINES,
        views=views,
        clicks=clicks,
        ad_spend=view.ads.known_spend,
        ads_roas_placed=safe_div(daily.gmv, daily.spend)
        if daily.spend and not daily.spend_unknown_days
        else None,
        profit=profit,
        profit_is_partial=p.margin_is_partial or p.profit is None,
        margin_pct=p.margin_pct,
        aov_seller_centre=_aov_seller_centre(view),
        line_gmv=view.sale_line_gmv,
        line_orders=view.sale_line_orders,
        gmv_scale=scale,
        splits=splits,
        anchor=anchor,
        unattributed_gmv=unattributed_of(
            gmv, sum((x.gmv for x in splits.values()), ZERO), cancelled[0], complete
        ),
        cancelled_gmv=cancelled[0],
        cancelled_orders=cancelled[1],
        cancelled_unknown=cancelled[2],
        cancelled_days=cancelled_days,
        returned_days=returned_coverage_of(view),
        returned_unknown=_days_unknown(returned_coverage_of(view)),
        days_with_data=_raw_days(view) if orders is not None else 0,
        sources={
            "gmv": gmv_tag,
            "orders": gmv_tag,
            "splits": SPLIT_SPREAD_PERIOD
            if any(s.basis == SPLIT_SPREAD_PERIOD for s in splits.values())
            else "order_lines",
        },
    )


def _raw_days(view: PeriodView) -> int:
    """The raw tables' count of days with order data: Shopee's daily totals, else the days with
    order lines (a period file covers the window)."""
    t = view.data.totals
    if t.basis in ("daily", "period"):
        return view.window.days
    return max(t.days_covered, view.data.lines.days_with_orders)


def _days_unknown(days: tuple[int, int] | None) -> bool:
    return days is not None and days[0] == 0


def _stored_days(stored: StoredWindow, prefix: str) -> tuple[int, int] | None:
    return outcome_days_of({k: (c.covered, c.counted) for k, c in stored.outcomes.items()}, prefix)


def _stored_cancelled_days(stored: StoredWindow) -> tuple[int, int] | None:
    return _stored_days(stored, "cancelled")


def _stored_cancelled_unknown(stored: StoredWindow) -> bool:
    """No stored day carries one of the cancelled figures: unknown (a dash), never 0. A missing
    key (also a row built before the marker) is not covered."""
    days = _stored_cancelled_days(stored)
    return days is not None and days[0] == 0


def stored_gmv_scale(
    gmv: Decimal | None, cancelled_gmv: Decimal | None, line_gmv: Decimal
) -> Decimal | None:
    """The stored path's ``gmv_scale``, the same figure :func:`_splits` makes live: Shopee's shop
    GMV less the cancelled amount its total states, over the KEPT (non-cancelled) sale lines
    (``line_gmv`` is the kept basis since batch 8). No kept line: scale 1 when the live path has
    lines at all, None here (no line GMV stored)."""
    if gmv is None or line_gmv <= 0:
        return None
    return max(gmv - (cancelled_gmv or ZERO), ZERO) / line_gmv


def from_stored(view: PeriodView, stored: StoredWindow) -> WindowTotals:
    """The same read model summed from the materialized daily rows (D85.2)."""
    gmv = stored.gmv
    line_gmv = stored.line_gmv or ZERO
    splits = {
        i: ProductSplit(
            i,
            p.gmv,
            p.orders,
            p.units,
            p.line_gmv,
            p.line_orders,
            SPLIT_SCALED_LINES if p.scaled else p.source,
        )
        for i, p in stored.products.items()
    }
    margin = (
        pct_points(safe_div(stored.margin_profit, stored.buyer_paid_known))
        if stored.margin_profit is not None and stored.buyer_paid_known
        else None
    )
    line_orders = stored.line_orders or 0
    return WindowTotals(
        window=stored.window,
        gmv=gmv,
        orders=stored.orders,
        gmv_basis=BASIS_SHOP_TOTALS,
        shop_units=stored.units,
        views=stored.views,
        clicks=stored.clicks,
        ad_spend=None if stored.ads_spend_unknown else stored.ads_spend,
        ads_roas_placed=safe_div(stored.ads_gmv, stored.ads_spend)
        if stored.ads_gmv is not None and stored.ads_spend and not stored.ads_spend_unknown
        else None,
        profit=stored.profit,
        profit_is_partial=stored.profit_partial,
        margin_pct=margin,
        aov_seller_centre=(stored.aov_sc_net_gmv / Decimal(line_orders))
        if stored.aov_sc_net_gmv is not None and line_orders
        else None,
        line_gmv=line_gmv,
        line_orders=line_orders,
        gmv_scale=stored_gmv_scale(gmv, stored.cancelled_gmv, line_gmv),
        splits=splits,
        unattributed_gmv=unattributed_of(
            stored.residual_gmv,
            ZERO,
            stored.cancelled_gmv,
            cancelled_is_complete(
                _stored_cancelled_days(stored), _stored_cancelled_unknown(stored)
            ),
        ),
        cancelled_gmv=stored.cancelled_gmv,
        cancelled_orders=stored.cancelled_orders,
        cancelled_unknown=_stored_cancelled_unknown(stored),
        cancelled_days=_stored_cancelled_days(stored),
        returned_days=_stored_days(stored, "returned"),
        returned_unknown=_days_unknown(_stored_days(stored, "returned")),
        read_from="tables",
        sources=dict(stored.sources),
        days_with_data=stored.days_with_data,
    )


def _nothing_stored(view: PeriodView) -> WindowTotals:
    """S6: a partial window with data days and not one stored row: every number is unknown."""
    return WindowTotals(
        window=view.window,
        gmv=None,
        orders=None,
        gmv_basis=BASIS_SHOP_TOTALS,
        views=None,
        clicks=None,
        ad_spend=None,
        ads_roas_placed=None,
        profit=None,
        profit_is_partial=True,
        margin_pct=None,
        aov_seller_centre=None,
        line_gmv=ZERO,
        line_orders=0,
        gmv_scale=None,
        read_from="tables",
        days_with_data=0,
    )


def metrics_of(view: PeriodView) -> WindowTotals:
    """What ``view.window_totals`` returns: the stored daily rows when every day of the window is
    complete, or (P99b, a screen's window) when every data day of it has a stored row. A screen's
    window with a data day missing its row raises :class:`stored.RowsNotMaterialized` (the state
    the screen shows instead of numbers); the raw tables only for the rebuild / direct callers.
    A partial window (S6, the TikTok product page) sums the stored rows it has instead, and never
    the raw tables."""
    stored = view.data.stored
    data = view.data
    if stored is not None and stored.usable:
        base = from_stored(view, stored)
    elif data.rows_policy != "raw" and data.data_days is not None and not view.rows_missing:
        # P99b: every data day of the window has its stored row (complete or not): the rows are
        # the spread daily math, so they are the window -- never the raw unspread split
        base = (
            from_stored(view, stored)
            if stored is not None and stored.gmv is not None
            else shop_metrics(view)  # no data day at all in the window: nothing to spread
        )
    elif view.stored_days_only:
        base = _nothing_stored(view) if stored is None else from_stored(view, stored)
    elif data.rows_policy == "require" and view.rows_missing:
        from juli_backend.services.shopee_analytics.stored import RowsNotMaterialized

        held = frozenset() if stored is None else stored.days
        raise RowsNotMaterialized(
            data.window, sorted(d for d in (data.data_days or ()) if d not in held)
        )
    else:
        base = shop_metrics(view)
    if data.rows_policy in SCREEN_POLICIES and view.window_gmv_unknown:
        # D610, GAP-live-sparse-shop: a lines-only window the one-GMV rule calls unknown shows
        # GMV / đơn (and AOV over them) as missing, never the stored days' part sum
        base = replace(base, gmv=None, orders=None)
    rows = getattr(view.data, "funnel", None)
    if rows is None or not rows.available:
        return base
    # P98 / ADR-122 d.2: lượt xem / lượt nhấp from the stored funnel; CTOR = this đơn ÷ lượt nhấp
    funnel = base_from_rows(rows, "")
    views, clicks = known_total(funnel, "views"), known_total(funnel, "clicks")
    return replace(
        base,
        views=None if views is None else int(views),
        clicks=None if clicks is None else int(clicks),
        funnel_basis=BASIS_SOURCES,
        sources={**base.sources, "views": BASIS_SOURCES, "clicks": BASIS_SOURCES},
    )


#: shim (R3, D456): the old name of :class:`WindowTotals`; ``w4-r4`` removes it with
#: ``PeriodView.metrics`` once the exports read the window totals
ShopMetrics = WindowTotals

__all__ = [
    "from_stored",
    "metrics_of",
    "AOV_LABEL",
    "AOV_SC_LABEL",
    "SPLIT_SPREAD_PERIOD",
    "ProductSplit",
    "ShopMetrics",
    "WindowTotals",
    "allocate",
    "shop_metrics",
]
