"""The "Lợi nhuận" sheet's figures: the shop's revenue lines and its profit bridge (owner Q3,
2026-11-17). Pure: one :class:`PeriodView` in, plain numbers out.

Two blocks:

- **Doanh thu** (computed by the engine, ``shopee_analytics.revenue_lines``, D673) -- GMV
  (the dashboard's headline: Shopee's shop totals, else the window's sale
  lines), the cancelled orders, the orders in transit, the refund orders (only when the headline
  is Shopee's total, which still holds them: the sale lines leave them out, owner 2026-11-18),
  the buyer paid of the successful orders, the shop's offers (already deducted from what the
  buyer paid, so never a cost again) and the payout Shopee transferred (orders with an
  income-export row). Every line under the GMV is on the GMV's own basis, so GMV - cancelled -
  in transit - refunds (when held) = the delivered orders' line, exactly (b1202 B2). Shopee's
  total holds an order cancelled after confirmation but not one cancelled before it, which the
  order file still lists (no field tells the two apart), so on Shopee's total the cancelled line
  is the registry's ONE cancelled figure (``cancelled_gmv`` / ``cancelled_orders``: Shopee's day
  totals only; none = unknown, a dash, in the metrics layer). The
  refund line is Shopee's returned day total (``refund_gmv``) when it is fed, else the refund
  lines' share; a dash when neither exists. What is left is split over the in-transit and
  delivered orders by their buyer paid (the basis of Shopee's day totals), whole đồng,
  largest remainder. On the sale-line headline the lines are the order values: exact.
- **Lợi nhuận (gộp → đóng góp → ròng, #51)** -- over exactly the orders the dashboard profit counts
  (:func:`known_cost_profit`: every counted line of the order has its costs): revenue after
  output VAT, then each cost on its own line, then the profit and its margin over that revenue.
  The costs are the same terms :func:`line_profit` takes off each line and the ads are the
  charged ads of the bridge, so the lines add up to the dashboard's profit (to the đồng, up to the
  per-line rounding of the đồng amounts). The lines are the window's summed gold days, the
  dashboard's own components (``shopee_analytics.revenue_lines.ladder_lines``, w4-r4 ETL-R4).

Each cost says where it came from: ``real_pct`` = the share of the revenue whose figure is the
shop's own data (income export / entered cost), the rest assumed.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from decimal import Decimal
from typing import Any

from juli_backend.services.shopee_analytics.revenue_lines import (
    LadderLines,
    RevenueLines,
    ladder_lines,
    revenue_lines,
)
from juli_backend.services.shopee_analytics.shared import shop_profit_of, shop_profit_raw
from juli_backend.services.shopee_profit.money import safe_div


@dataclass(frozen=True)
class ProfitBridge:
    """``None`` = no figure (the cell shows "—"), never 0."""

    # Doanh thu (all order lines of the window)
    gmv: float | None
    orders: int | None
    lost_gmv: float
    lost_orders: int
    pending_gmv: float  # in transit: no outcome yet, outside the profit
    pending_orders: int
    #: the refund orders (REFUND_STATUSES): no sale. None = a dash (no refund-status line and no
    #: returned day total yet), never 0
    refund_gmv: float | None
    refund_orders: int
    #: the headline GMV still holds the refund orders (Shopee's shop total), so the bridge
    #: subtracts them; False = the headline is the sale lines, which already leave them out
    refunds_in_gmv: bool
    #: the delivered orders' share of the GMV (buyer paid, VAT included): GMV - the lines above
    #: None (a dash) when the refund or the cancelled total is unknown (T8-7), never a guess
    paid_success: float | None
    success_orders: int
    offers: float  # khuyến mãi + voucher + combo of the counted lines: inside the buyer paid
    payout: float | None  # Shopee's payout of the orders with an income row
    payout_orders: int
    # the profit ladder (the known-cost orders, as the dashboard profit)
    known_orders: int
    #: orders in the GMV whose profit is unknown: out of every figure below whole (T8-3, T8-7)
    unknown_orders: int
    known_gmv_share_pct: float | None
    revenue: float  # buyer paid - output VAT (0 for an accepted refund)
    vat_output: float
    fees: float
    fees_real_pct: float | None
    cogs: float  # giá vốn after the input-VAT credit
    cogs_real_pct: float | None
    packaging: float
    packaging_real_pct: float | None
    commission: float
    shipping_other: float  # shipping the shop bears and the income export's other costs
    ads: float | None  # the ads charged to the profit (bridge): every day's spend counted
    ads_no_order_days: float
    other_marketing: float
    profit: float | None  # the dashboard's profit (known_cost_profit)
    margin_pct: float | None
    withheld: bool = False  # R1: share outside 70-100 %: gộp, đóng góp and ròng are "—"
    #: Shopee's cancelled / returned totals are unknown or partial: the figures derived from them
    #: (delivered revenue, in transit and unknown-status shares) are dashes (owner Q95)
    derived_unknown: bool = False
    #: Shopee stated no cancelled day total: the cancelled line is a dash, never 0 or a guess
    lost_unknown: bool = False
    #: GMV of the unknown-status orders (registry ``unknown_status_gmv``): in the GMV, in no
    #: outcome, so out of the delivered revenue (T8 round 3)
    unknown_status_gmv: float = 0.0
    unknown_status_orders: int = 0


def _f(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


def _pct(part: Decimal, whole: Decimal) -> float | None:
    share = safe_div(part * 100, whole)
    return None if share is None else round(float(share), 1)


def profit_bridge(view: Any) -> ProfitBridge:
    """The two blocks of the "Lợi nhuận" sheet for the view's window (see the module doc). The
    engine computes both (D673): the Doanh thu block and the ladder's lines, from gold days."""
    kp = shop_profit_raw(view)  # R1: the sheet's lines are the raw figure
    shown = shop_profit_of(view)  # the headline profit and margin: behind the gate
    coverage = view.coverage
    cogs_real = None if coverage is None else _pct(coverage.real, coverage.base)
    pack_real = (
        None
        if coverage is None
        else _pct(coverage.base - coverage.packaging_assumed, coverage.base)
    )
    return ProfitBridge(
        **_as_dict(revenue_lines(view)),
        **_as_dict(ladder_lines(view)),
        known_orders=kp.orders,
        unknown_orders=kp.unknown_orders,
        known_gmv_share_pct=_f(kp.gmv_share_pct),
        cogs_real_pct=cogs_real,
        packaging_real_pct=pack_real,
        ads=_f(kp.ads_charged) if kp.profit is not None and kp.ads_known else None,
        ads_no_order_days=float(kp.ads_no_order_days),
        other_marketing=float(kp.other_marketing_charged),
        profit=_f(shown.profit),
        margin_pct=_f(shown.margin_pct),
        withheld=shown.withheld,
    )


def _as_dict(lines: RevenueLines | LadderLines) -> dict[str, Any]:
    return {f.name: getattr(lines, f.name) for f in fields(lines)}
