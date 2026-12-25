"""The "Lợi nhuận" sheet's Doanh thu block, from one window's :class:`PeriodView` (D673, w4-r4).

GMV, the cancelled orders, the orders in transit, the refund orders, the delivered orders' share,
the unknown-status orders, the shop's offers and Shopee's payout ("Thực nhận từ Shopee", the
orders with an income row). The order-line and settlement arithmetic lives here, in the engine,
so the export (``domains/exports/services/profit_bridge``) holds no line maths: it copies
:class:`RevenueLines`. Moved unchanged from the export; the rules are that module's doc.

:func:`ladder_lines` gives the profit ladder's lines (doanh thu thực, giá vốn, đóng gói, phí,
vận chuyển / khác, hoa hồng TTLK) from the window's summed gold days (``gold_window``, R3), the
dashboard's own components, so the sheet equals the screen. A view that keeps the line
computation (raw policy, a withheld day, missing rows) and a component no day states take the
known orders' line figure. Output VAT and the share of real Shopee fees have no gold component:
they stay the known orders' line figures.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from juli_backend.facts.order_status import (
    LOST_STATUSES,
    PENDING_STATUSES,
    REFUND_STATUSES,
    OrderStatus,
)
from juli_backend.services.shopee_analytics.gold_window import gold_window
from juli_backend.services.shopee_analytics.metrics import allocate
from juli_backend.services.shopee_profit.ladder import affiliate_cost, unknown_orders
from juli_backend.services.shopee_profit.money import ZERO, safe_div

#: the refund statuses (refund window open, return parcel on its way, returned): no sale, so
#: outside the sale-line GMV (owner 2026-11-18); subtracted only from Shopee's own total
REFUND_BRIDGE_STATUSES = REFUND_STATUSES
#: where a line's Shopee fee came from: the shop's own figures (the rest is the fee formula)
REAL_FEE_SOURCES = frozenset({"income", "actual"})
#: ladder line -> the gold day component that states it (``gold_window.LADDER_COMPONENTS``)
LADDER_FROM_GOLD = {
    "revenue": "net_revenue_known",
    "cogs": "cogs",
    "packaging": "packaging",
    "fees": "fees",
    "shipping_other": "shipping_net",
    "commission": "affiliate_commission",
}


@dataclass(frozen=True)
class RevenueLines:
    """The Doanh thu block. ``None`` = no figure (the cell shows "—"), never 0."""

    gmv: float | None
    orders: int | None
    lost_gmv: float
    lost_orders: int
    #: Shopee stated no cancelled day total: the cancelled line is a dash, never 0 or a guess
    lost_unknown: bool
    pending_gmv: float  # in transit: no outcome yet, outside the profit
    pending_orders: int
    #: the refund orders (REFUND_STATUSES): no sale. None = a dash, never 0
    refund_gmv: float | None
    refund_orders: int
    #: the headline GMV still holds the refund orders (Shopee's shop total)
    refunds_in_gmv: bool
    #: the delivered orders' share of the GMV; None (a dash) when a total it needs is unknown
    paid_success: float | None
    #: Shopee's cancelled / returned totals are unknown or partial (owner Q95)
    derived_unknown: bool
    success_orders: int
    #: GMV of the unknown-status orders (registry ``unknown_status_gmv``)
    unknown_status_gmv: float
    unknown_status_orders: int
    offers: float  # khuyến mãi + voucher + combo of the counted lines: inside the buyer paid
    payout: float | None  # Shopee's payout of the orders with an income row
    payout_orders: int


@dataclass(frozen=True)
class LadderLines:
    """The profit ladder's lines over the known-cost orders (the dashboard profit's basis)."""

    revenue: float  # buyer paid - output VAT (0 for an accepted refund)
    vat_output: float
    fees: float
    fees_real_pct: float | None
    cogs: float  # giá vốn after the input-VAT credit
    packaging: float
    commission: float
    shipping_other: float  # shipping the shop bears and the income export's other costs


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
    gmv = view.window_totals.gmv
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
        cancelled = Decimal(getattr(view.window_totals, "cancelled_gmv", ZERO))
        lost_orders = getattr(view.window_totals, "cancelled_orders", lost_orders)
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
    if refunds_in_gmv and view.window_totals.gmv is not None:
        # the held share is allocated from the GMV less the cancelled figure: a dash while that
        # figure is unknown or covers under 100 % of the days (owner Q95)
        if getattr(view.window_totals, "cancelled_unknown", False) or not getattr(
            view.window_totals, "cancelled_complete", True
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
    if getattr(view.window_totals, "cancelled_unknown", False):
        return True
    if not getattr(view.window_totals, "cancelled_complete", True):
        return True
    if refunds:
        return False
    return returned_total(view) is None or not returned_complete(view)


def revenue_lines(view: Any) -> RevenueLines:
    """The Doanh thu block of the view's window (see the module doc)."""
    pairs = list(view.pairs)
    lost = [(ln, pb) for ln, pb in pairs if ln.status in LOST_STATUSES]
    pending = [(ln, pb) for ln, pb in pairs if ln.status in PENDING_STATUSES]
    refunds = [(ln, pb) for ln, pb in pairs if ln.status in REFUND_BRIDGE_STATUSES]
    success = [(ln, pb) for ln, pb in pairs if ln.status is OrderStatus.DELIVERED]
    unknown_status = [(ln, pb) for ln, pb in pairs if ln.status is OrderStatus.UNKNOWN]
    counted = [(ln, pb) for ln, pb in pairs if pb.excluded_reason is None]
    with_income = [(ln, pb) for ln, pb in counted if ln.income is not None]
    payouts = [ln.income.payout for ln, _ in with_income if ln.income.payout is not None]
    lost_gmv, lost_orders, pending_gmv, held_refunds, success_gmv, unknown_gmv = _revenue_lines(
        view, lost, pending, refunds, success, unknown_status
    )
    refunds_in_gmv = bool(getattr(view, "gmv_from_totals", False))
    derived_unknown = _delivered_unknown(view, refunds, refunds_in_gmv)
    return RevenueLines(
        gmv=_f(view.window_totals.gmv),
        orders=view.window_totals.orders,
        lost_gmv=float(lost_gmv),
        lost_orders=lost_orders,
        lost_unknown=refunds_in_gmv
        and bool(getattr(view.window_totals, "cancelled_unknown", False)),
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
    )


def ladder_lines(view: Any) -> LadderLines:
    """The ladder's lines of the view's window (see the module doc)."""
    pairs = list(view.pairs)
    counted = [(ln, pb) for ln, pb in pairs if pb.excluded_reason is None]
    unknown = unknown_orders(pairs)  # the ONE rule of the ladder and the shop figure (T8-3)
    known = [(ln, pb) for ln, pb in counted if ln.order_id not in unknown]
    revenue = sum((pb.revenue for _, pb in known), ZERO)
    real_fees = sum((pb.revenue for _, pb in known if pb.fee_source in REAL_FEE_SOURCES), ZERO)
    line: dict[str, Decimal] = {
        "revenue": revenue,
        "cogs": sum(((pb.cogs or ZERO) - pb.vat_input_credit for _, pb in known), ZERO),
        "packaging": sum((pb.packaging or ZERO for _, pb in known), ZERO),
        "fees": sum((pb.fees_total or ZERO for _, pb in known), ZERO),
        "shipping_other": sum((a for _, pb in known for _, a in (pb.income_costs or ())), ZERO),
        "commission": affiliate_cost(known) or ZERO,
    }
    gold = gold_window(view) or {}
    figs: dict[str, Decimal] = {}
    for key, value in line.items():
        stated = gold.get(LADDER_FROM_GOLD[key])
        figs[key] = value if stated is None else stated
    return LadderLines(
        revenue=float(figs["revenue"]),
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
        fees=float(figs["fees"]),
        fees_real_pct=_pct(real_fees, revenue),
        cogs=float(figs["cogs"]),
        packaging=float(figs["packaging"]),
        commission=float(figs["commission"]),
        shipping_other=float(figs["shipping_other"]),
    )


__all__ = [
    "REAL_FEE_SOURCES",
    "REFUND_BRIDGE_STATUSES",
    "LadderLines",
    "RevenueLines",
    "ladder_lines",
    "returned_complete",
    "returned_total",
    "revenue_lines",
]
