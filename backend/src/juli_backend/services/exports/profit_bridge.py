"""The "Lợi nhuận" sheet's figures: the shop's revenue lines and its profit bridge (owner Q3,
2026-11-17). Pure: one :class:`PeriodView` in, plain numbers out.

Two blocks:

- **Doanh thu** -- GMV (the dashboard's headline: Shopee's shop totals, else the window's sale
  lines), the cancelled orders, the orders in transit, the refund orders (only when the headline
  is Shopee's total, which still holds them: the sale lines leave them out, owner 2026-11-18),
  the buyer paid of the successful orders, the shop's offers (already deducted from what the
  buyer paid, so never a cost again) and the payout Shopee transferred (orders with an
  income-export row). Every line under the GMV is on the GMV's own basis, so GMV - cancelled -
  in transit - refunds (when held) = the delivered orders' line, exactly (b1202 B2). Shopee's
  total holds an order cancelled after confirmation but not one cancelled before it, which the
  order file still lists (no field tells the two apart), so on Shopee's total the cancelled line
  is what each day's total holds beyond that day's other orders (:func:`cancelled_in_totals`),
  capped by the day's cancelled value; without the stored day totals, the metrics layer's
  pro-rata share (``metrics.cancelled_gmv``). What is left is split over the in-transit, refund
  and delivered orders by their buyer paid (the basis of Shopee's day totals), whole đồng,
  largest remainder. On the sale-line headline the lines are the order values: exact.
- **Lợi nhuận (gộp → đóng góp → ròng, #51)** -- over exactly the orders the dashboard profit counts
  (:func:`known_cost_profit`: every counted line of the order has its costs): revenue after
  output VAT, then each cost on its own line, then the profit and its margin over that revenue.
  The costs are the same terms :func:`line_profit` takes off each line and the ads are the
  charged ads of the bridge, so the lines add up to the dashboard's profit (to the đồng, up to the
  per-line rounding of the đồng amounts).

Each cost says where it came from: ``real_pct`` = the share of the revenue whose figure is the
shop's own data (income export / entered cost), the rest assumed.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from juli_backend.services.shopee_analytics.metrics import allocate
from juli_backend.services.shopee_analytics.shared import shop_profit_of, shop_profit_raw
from juli_backend.services.shopee_profit.ladder import affiliate_cost
from juli_backend.services.shopee_profit.money import ZERO, safe_div
from juli_backend.services.shopee_profit.order_profit import REFUND_STATUSES, OrderStatus

#: statuses whose GMV is lost before the profit (cancelled)
LOST_STATUSES = frozenset({OrderStatus.CANCELLED})
#: not an outcome yet: in transit
PENDING_STATUSES = frozenset({OrderStatus.IN_TRANSIT})
#: the refund statuses (refund window open, return parcel on its way, returned): no sale, so
#: outside the sale-line GMV (owner 2026-11-18); subtracted only from Shopee's own total
REFUND_BRIDGE_STATUSES = REFUND_STATUSES
#: where a line's Shopee fee came from: the shop's own figures (the rest is the fee formula)
REAL_FEE_SOURCES = frozenset({"income", "actual"})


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
    refund_gmv: float  # the refund orders (REFUND_STATUSES): no sale
    refund_orders: int
    #: the headline GMV still holds the refund orders (Shopee's shop total), so the bridge
    #: subtracts them; False = the headline is the sale lines, which already leave them out
    refunds_in_gmv: bool
    #: the delivered orders' share of the GMV (buyer paid, VAT included): GMV - the lines above
    paid_success: float
    success_orders: int
    offers: float  # khuyến mãi + voucher + combo of the counted lines: inside the buyer paid
    payout: float | None  # Shopee's payout of the orders with an income row
    payout_orders: int
    # the profit ladder (the known-cost orders, as the dashboard profit)
    known_orders: int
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


def _f(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


def _pct(part: Decimal, whole: Decimal) -> float | None:
    share = safe_div(part * 100, whole)
    return None if share is None else round(float(share), 1)


def cancelled_in_totals(
    pairs: list[Any], day_totals: Mapping[date, Decimal]
) -> tuple[Decimal, int]:
    """(GMV, đơn) of the cancelled orders Shopee's day totals hold: per day, the total less the
    buyer paid of the day's other orders, between 0 and the day's cancelled value. A day without
    a stored total keeps its whole cancelled value. The đơn of a day: its cancelled orders whose
    values come closest to that part (:func:`_closest_orders`)."""
    other: dict[date, Decimal] = defaultdict(lambda: ZERO)
    orders: dict[date, dict[str, Decimal]] = defaultdict(lambda: defaultdict(lambda: ZERO))
    for ln, pb in pairs:
        if ln.status in LOST_STATUSES:
            orders[ln.order_date][ln.order_id] += pb.buyer_paid
        else:
            other[ln.order_date] += pb.buyer_paid
    held = ZERO
    count = 0
    for day, values in orders.items():
        value = sum(values.values(), ZERO)
        total = day_totals.get(day)
        part = value if total is None else min(max(total - other[day], ZERO), value)
        held += part
        count += _closest_orders(list(values.values()), part)
    return held, count


#: above this many cancelled orders in one day the đơn count is greedy, not an exact search
_EXACT_ORDERS = 12


def _closest_orders(values: list[Decimal], part: Decimal) -> int:
    """How many of the day's cancelled orders (``values``) make ``part``: the subset whose sum
    is closest to it (fewest orders on a tie); at least one when ``part`` > 0."""
    if part <= 0:
        return 0
    if len(values) > _EXACT_ORDERS:
        taken, n = ZERO, 0
        for v in sorted(values):
            if taken + v > part:
                break
            taken, n = taken + v, n + 1
        return max(n, 1)
    best = (abs(part), 0)
    for mask in range(1, 1 << len(values)):
        picked = [v for i, v in enumerate(values) if mask >> i & 1]
        best = min(best, (abs(part - sum(picked, ZERO)), len(picked)))
    return max(best[1], 1)


def _revenue_lines(
    view: Any,
    lost: list[Any],
    pending: list[Any],
    refunds: list[Any],
    success: list[Any],
    day_totals: Mapping[date, Decimal] | None,
) -> tuple[Decimal, int, Decimal, Decimal, Decimal]:
    """(cancelled, its đơn, in transit, refunds, delivered) on the headline GMV's basis (module
    doc). No headline GMV: the order file's own figures."""

    def value(pairs: list[Any], buyer_paid: bool) -> Decimal:
        return sum(((pb.buyer_paid if buyer_paid else ln.order_value) for ln, pb in pairs), ZERO)

    totals = bool(getattr(view, "gmv_from_totals", False))
    gmv = view.metrics.gmv
    lost_orders = len({ln.order_id for ln, _ in lost})
    if gmv is None:
        return (
            value(lost, False),
            lost_orders,
            value(pending, False),
            value(refunds, False),
            value(success, True),
        )
    if not totals:  # the sale lines hold every cancelled line
        cancelled = value(lost, False)
    elif day_totals is not None:
        cancelled, lost_orders = cancelled_in_totals(list(view.pairs), day_totals)
    else:
        cancelled = Decimal(getattr(view.metrics, "cancelled_gmv", ZERO))
        lost_orders = getattr(view.metrics, "cancelled_orders", lost_orders)
    parts = {
        "pending": value(pending, totals),
        "refunds": value(refunds, totals) if totals else ZERO,
        "success": value(success, totals),
    }
    share = allocate(gmv - cancelled, parts)
    return (
        cancelled,
        lost_orders,
        share["pending"],
        share["refunds"],
        gmv - cancelled - share["pending"] - share["refunds"],
    )


def profit_bridge(view: Any, day_totals: Mapping[date, Decimal] | None = None) -> ProfitBridge:
    """The two blocks of the "Lợi nhuận" sheet for the view's window (see the module doc).
    ``day_totals`` = Shopee's own GMV of each stored day (the cancelled orders it holds)."""
    pairs = list(view.pairs)
    kp = shop_profit_raw(view)  # R1: the sheet's lines are the raw figure
    shown = shop_profit_of(view)  # the headline profit and margin: behind the gate
    lost = [(ln, pb) for ln, pb in pairs if ln.status in LOST_STATUSES]
    pending = [(ln, pb) for ln, pb in pairs if ln.status in PENDING_STATUSES]
    refunds = [(ln, pb) for ln, pb in pairs if ln.status in REFUND_BRIDGE_STATUSES]
    success = [(ln, pb) for ln, pb in pairs if ln.status is OrderStatus.DELIVERED]
    counted = [(ln, pb) for ln, pb in pairs if pb.excluded_reason is None]
    unknown = {ln.order_id for ln, pb in counted if pb.contribution is None}
    known = [(ln, pb) for ln, pb in counted if ln.order_id not in unknown]
    with_income = [(ln, pb) for ln, pb in counted if ln.income is not None]

    revenue = sum((pb.revenue for _, pb in known), ZERO)
    real_fees = sum((pb.revenue for _, pb in known if pb.fee_source in REAL_FEE_SOURCES), ZERO)
    payouts = [ln.income.payout for ln, _ in with_income if ln.income.payout is not None]
    lost_gmv, lost_orders, pending_gmv, held_refunds, success_gmv = _revenue_lines(
        view, lost, pending, refunds, success, day_totals
    )
    refunds_in_gmv = bool(getattr(view, "gmv_from_totals", False))
    coverage = view.coverage
    cogs_real = None if coverage is None else _pct(coverage.real, coverage.base)
    pack_real = (
        None
        if coverage is None
        else _pct(coverage.base - coverage.packaging_assumed, coverage.base)
    )
    return ProfitBridge(
        gmv=_f(view.metrics.gmv),
        orders=view.metrics.orders,
        lost_gmv=float(lost_gmv),
        lost_orders=lost_orders,
        pending_gmv=float(pending_gmv),
        pending_orders=len({ln.order_id for ln, _ in pending}),
        # held in Shopee's total: its share; else the order file's (outside the sale lines)
        refund_gmv=float(held_refunds)
        if refunds_in_gmv and view.metrics.gmv is not None
        else float(sum((ln.order_value for ln, _ in refunds), ZERO)),
        refund_orders=len({ln.order_id for ln, _ in refunds}),
        refunds_in_gmv=refunds_in_gmv,
        paid_success=float(success_gmv),
        success_orders=len({ln.order_id for ln, _ in success}),
        offers=float(sum((pb.promo_discount + pb.voucher + pb.bundle for _, pb in counted), ZERO)),
        payout=float(sum(payouts, ZERO)) if payouts else None,
        payout_orders=len({ln.order_id for ln, _ in with_income}),
        known_orders=kp.orders,
        known_gmv_share_pct=_f(kp.gmv_share_pct),
        revenue=float(revenue),
        # an accepted refund earns 0 (no VAT is taken out of a revenue it does not have)
        vat_output=float(
            sum(
                (
                    pb.vat_output
                    for _, pb in known
                    if pb.status is not OrderStatus.REFUNDED_ACCEPTED
                ),
                ZERO,
            )
        ),
        fees=float(sum((pb.fees_total or ZERO for _, pb in known), ZERO)),
        fees_real_pct=_pct(real_fees, revenue),
        cogs=float(sum(((pb.cogs or ZERO) - pb.vat_input_credit for _, pb in known), ZERO)),
        cogs_real_pct=cogs_real,
        packaging=float(sum((pb.packaging or ZERO for _, pb in known), ZERO)),
        packaging_real_pct=pack_real,
        commission=float(affiliate_cost(known) or ZERO),
        shipping_other=float(sum((a for _, pb in known for _, a in (pb.income_costs or ())), ZERO)),
        ads=_f(kp.ads_charged) if kp.profit is not None and kp.ads_known else None,
        ads_no_order_days=float(kp.ads_no_order_days),
        other_marketing=float(kp.other_marketing_charged),
        profit=_f(shown.profit),
        margin_pct=_f(shown.margin_pct),
        withheld=shown.withheld,
    )
