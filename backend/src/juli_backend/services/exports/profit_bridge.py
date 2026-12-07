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
  per-line rounding of the đồng amounts).

Each cost says where it came from: ``real_pct`` = the share of the revenue whose figure is the
shop's own data (income export / entered cost), the rest assumed.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from juli_backend.services.shopee_analytics.metrics import allocate
from juli_backend.services.shopee_analytics.shared import shop_profit_of, shop_profit_raw
from juli_backend.services.shopee_profit.ladder import affiliate_cost, unknown_orders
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


def returned_total(view: Any) -> Decimal | None:
    """Shopee's returned day total of the window (the partial sum when only some days carry it);
    a stated 0 is 0, ``None`` (a dash) when no day carries it (owner Q95)."""
    got = getattr(getattr(getattr(view, "data", None), "totals", None), "returned_gmv", None)
    return None if got is None else Decimal(got)


def returned_complete(view: Any) -> bool:
    """Shopee's returned total covers exactly 100 % of the counted days (none = full)."""
    days = getattr(getattr(getattr(view, "data", None), "totals", None), "outcome_days", None) or {}
    got = days.get("returned_gmv")
    return got is None or (got[1] > 0 and got[0] == got[1])


def _revenue_lines(
    view: Any,
    lost: list[Any],
    pending: list[Any],
    refunds: list[Any],
    success: list[Any],
    unknown: list[Any],
) -> tuple[Decimal, int, Decimal, Decimal, Decimal, Decimal]:
    """(cancelled, its đơn, in transit, refunds, delivered, unknown status) on the headline GMV's
    basis (module doc). The unknown-status GMV is its own part (T8 round 3): it is in the GMV but
    in no outcome, so it is never part of the delivered remainder. No headline GMV: the order
    file's own figures."""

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
            value(unknown, False),
        )
    if not totals:  # the sale lines hold every cancelled line
        cancelled = value(lost, False)
    else:  # THE cancelled figure: registry ids cancelled_gmv / cancelled_orders (metrics layer)
        cancelled = Decimal(getattr(view.metrics, "cancelled_gmv", ZERO))
        lost_orders = getattr(view.metrics, "cancelled_orders", lost_orders)
    returned = returned_total(view)
    parts = {
        "pending": value(pending, totals),
        "refunds": value(refunds, totals) if totals else ZERO,
        "success": value(success, totals),
        "unknown": value(unknown, totals),
    }
    if totals and returned is not None and not refunds:  # no refund line: Shopee's total stands
        held = min(max(returned, ZERO), max(gmv - cancelled, ZERO))
        share = allocate(
            gmv - cancelled - held,
            {k: parts[k] for k in ("pending", "success", "unknown")},
        )
        return (
            cancelled,
            lost_orders,
            share["pending"],
            held,
            gmv - cancelled - share["pending"] - held - share["unknown"],
            share["unknown"],
        )
    share = allocate(gmv - cancelled, parts)
    return (
        cancelled,
        lost_orders,
        share["pending"],
        share["refunds"],
        gmv - cancelled - share["pending"] - share["refunds"] - share["unknown"],
        share["unknown"],
    )


def _refund_figure(
    view: Any, refunds: list[Any], held: Decimal, refunds_in_gmv: bool
) -> float | None:
    """Registry ``refund_gmv`` for the sheet: the refund-status lines first, then a positive
    Shopee returned total; ``None`` (a dash, never 0) when neither exists."""
    returned = returned_total(view)
    if not refunds and returned is None:
        return None
    if refunds_in_gmv and view.metrics.gmv is not None:
        # the held share is allocated from the GMV less the cancelled figure: a dash while that
        # figure is unknown or covers under 100 % of the days (owner Q95)
        if getattr(view.metrics, "cancelled_unknown", False) or not getattr(
            view.metrics, "cancelled_complete", True
        ):
            return None
        return float(held)
    return float(sum((ln.order_value for ln, _ in refunds), ZERO))


def _delivered_unknown(view: Any, refunds: list[Any], refunds_in_gmv: bool) -> bool:
    """Everything derived from Shopee's cancelled / returned totals (Doanh thu đơn thành công,
    the in-transit and unknown-status shares of the same remainder) is a dash when the headline
    GMV holds the refunds and cancelled orders and either total is unknown or covers under 100 %
    of the days (owner Q95); the cancelled / refund rows themselves show what Shopee states."""
    if not refunds_in_gmv:
        return False
    if getattr(view.metrics, "cancelled_unknown", False):
        return True
    if not getattr(view.metrics, "cancelled_complete", True):
        return True
    if refunds:
        return False
    return returned_total(view) is None or not returned_complete(view)


def profit_bridge(view: Any) -> ProfitBridge:
    """The two blocks of the "Lợi nhuận" sheet for the view's window (see the module doc)."""
    pairs = list(view.pairs)
    kp = shop_profit_raw(view)  # R1: the sheet's lines are the raw figure
    shown = shop_profit_of(view)  # the headline profit and margin: behind the gate
    lost = [(ln, pb) for ln, pb in pairs if ln.status in LOST_STATUSES]
    pending = [(ln, pb) for ln, pb in pairs if ln.status in PENDING_STATUSES]
    refunds = [(ln, pb) for ln, pb in pairs if ln.status in REFUND_BRIDGE_STATUSES]
    success = [(ln, pb) for ln, pb in pairs if ln.status is OrderStatus.DELIVERED]
    unknown_status = [(ln, pb) for ln, pb in pairs if ln.status is OrderStatus.UNKNOWN]
    counted = [(ln, pb) for ln, pb in pairs if pb.excluded_reason is None]
    unknown = unknown_orders(pairs)  # the ONE rule of the ladder and the shop figure (T8-3)
    known = [(ln, pb) for ln, pb in counted if ln.order_id not in unknown]
    with_income = [(ln, pb) for ln, pb in counted if ln.income is not None]

    revenue = sum((pb.revenue for _, pb in known), ZERO)
    real_fees = sum((pb.revenue for _, pb in known if pb.fee_source in REAL_FEE_SOURCES), ZERO)
    payouts = [ln.income.payout for ln, _ in with_income if ln.income.payout is not None]
    lost_gmv, lost_orders, pending_gmv, held_refunds, success_gmv, unknown_gmv = _revenue_lines(
        view, lost, pending, refunds, success, unknown_status
    )
    refunds_in_gmv = bool(getattr(view, "gmv_from_totals", False))
    coverage = view.coverage
    cogs_real = None if coverage is None else _pct(coverage.real, coverage.base)
    pack_real = (
        None
        if coverage is None
        else _pct(coverage.base - coverage.packaging_assumed, coverage.base)
    )
    derived_unknown = _delivered_unknown(view, refunds, refunds_in_gmv)
    return ProfitBridge(
        gmv=_f(view.metrics.gmv),
        orders=view.metrics.orders,
        lost_gmv=float(lost_gmv),
        lost_orders=lost_orders,
        lost_unknown=refunds_in_gmv and bool(getattr(view.metrics, "cancelled_unknown", False)),
        pending_gmv=float(pending_gmv),
        pending_orders=len({ln.order_id for ln, _ in pending}),
        # held in Shopee's total: its share; else the order file's (outside the sale lines)
        refund_gmv=_refund_figure(view, refunds, held_refunds, refunds_in_gmv),
        refund_orders=len({ln.order_id for ln, _ in refunds}),
        refunds_in_gmv=refunds_in_gmv,
        paid_success=None if derived_unknown else float(success_gmv),
        derived_unknown=derived_unknown,
        success_orders=len({ln.order_id for ln, _ in success}),
        unknown_status_gmv=float(unknown_gmv),
        unknown_status_orders=len({ln.order_id for ln, _ in unknown_status}),
        offers=float(sum((pb.promo_discount + pb.voucher + pb.bundle for _, pb in counted), ZERO)),
        payout=float(sum(payouts, ZERO)) if payouts else None,
        payout_orders=len({ln.order_id for ln, _ in with_income}),
        known_orders=kp.orders,
        unknown_orders=kp.unknown_orders,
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
