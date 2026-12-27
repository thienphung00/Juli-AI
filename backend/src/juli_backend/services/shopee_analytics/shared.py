"""Pieces several builders share: flow tables as JSON, five numbers as JSON, snapshots."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from juli_backend.services.shopee_analytics.compute import PeriodView
from juli_backend.services.shopee_analytics.fmt import num, pct, pct_of, ratio
from juli_backend.services.shopee_analytics.funnel import CTOR_NOTE
from juli_backend.services.shopee_analytics.gold_window import gold_window, on_gold_days
from juli_backend.services.shopee_analytics.metrics import BASIS_SHOP_TOTALS
from juli_backend.services.shopee_profit.five_numbers import (
    FiveNumbers,
    Snapshot,
    five_numbers,
    snapshot_from,
)
from juli_backend.services.shopee_profit.flows import FlowMetrics, FlowTable
from juli_backend.services.shopee_profit.money import ZERO, safe_div
from juli_backend.services.shopee_profit.shop_profit import (
    KnownCostProfit,
    gate_profit,
    known_cost_profit,
)
from juli_backend.services.shopee_profit.sources import CellStats


def shop_profit_of(view: PeriodView) -> KnownCostProfit:
    """P100 B.5 + R1: THE shop profit of the window as every screen SHOWS it (the known-cost
    orders, with their coverage of the headline GMV), behind the reliability gate (profit /
    margin ``None`` unless the known-cost share is 70-100 % of the GMV). Tổng quan, Sản phẩm
    (matrix, the Sản phẩm + luồng headline) and Kế hoạch (live "hôm nay" and the frozen base)
    read only this. Sums and stored values take :func:`shop_profit_raw`."""
    return gate_profit(shop_profit_raw(view))


def shop_profit_raw(view: PeriodView) -> KnownCostProfit:
    """The ungated figure: for the reconciliation sheet and stored values, never for display.

    R3 (D468b): a screen's window takes its profit, margin and known-cost share from the sum of
    its gold days (:mod:`.gold_window`); the raw policy (the materializer building one day) keeps
    the one-pass line figure, which is what writes those days."""
    kp = known_cost_profit(
        view.profit,
        view.pairs,
        view.window_totals.gmv,
        view.data.ads_daily.spend_by_day,
        ads_known=view.ads.known_spend is not None,
        # an unstated cancelled total (not a stated 0) leaves the window not checkable
        cancelled_gmv=None
        if getattr(view.window_totals, "cancelled_unknown", False)
        else getattr(view.window_totals, "cancelled_gmv", ZERO),
        headline_checkable=getattr(view.window_totals, "gmv_basis", BASIS_SHOP_TOTALS)
        == BASIS_SHOP_TOTALS,
    )
    gold = gold_window(view)
    return kp if gold is None else on_gold_days(kp, gold, view.window_totals.gmv)


def order_data_days(view: PeriodView) -> set[date] | None:
    """R11: the days of the window the order data speaks for (a zero-order day included).
    ``None`` = all of them: Shopee's daily / period totals cover the window. Else the order
    export's span clipped to the window plus every day that has a line; a day outside never
    arrived, so its ads are not charged to profit (missing is not zero)."""
    if view.data.totals.basis in ("daily", "period"):
        return None
    lines = view.data.lines
    days = {ln.order_date for ln, _ in view.pairs}
    b = lines.export_bounds
    if b is not None:
        day, last = max(b[0], view.window.start), min(b[1], view.window.end)
        while day <= last:
            days.add(day)
            day += timedelta(days=1)
    return days


def shop_profit_fields(view: PeriodView) -> dict[str, Any]:
    """The WindowTotals JSON keys that carry shop profit, overridden with the one figure (the
    stored ``profit`` is the per-day sum scaled to the shop GMV, which no screen shows)."""
    fig = shop_profit_of(view)
    return {
        "profit": fig.json()["profit"],
        "margin_pct": fig.json()["margin_pct"],
        "shop_profit": fig.json(),
    }


def snapshot_of(view: PeriodView, product_id: str | None = None) -> Snapshot:
    """The window's period figures (order-line based) for the five numbers; with
    ``product_id`` only that product's lines and its own ads-report spend."""
    if product_id is None:
        return snapshot_from(
            view.pairs,
            view.ads.total_spend,
            days=Decimal(view.window.days),
            ad_spend_covered=view.profit.covered_ad_charge,
        )
    pairs = [(ln, pb) for ln, pb in view.pairs if ln.product_id == product_id]
    return snapshot_from(
        pairs,
        view.ads.product_spend.get(product_id, ZERO),
        days=Decimal(view.window.days),
    )


def flow_json(row: FlowMetrics, total_gmv: Decimal | None) -> dict[str, Any]:
    gmv_id = row.gmv_by_identity()
    return {
        "key": row.key,
        "label": row.label,
        "is_residual": row.is_residual,
        "views": row.views,
        "clicks": row.clicks,
        "orders": row.orders,
        "gmv": num(row.gmv),
        "ctr": ratio(row.ctr),
        "ctor": ratio(row.ctor),
        "aov": num(row.aov),
        "share_pct": pct_of(safe_div(row.gmv, total_gmv)) if total_gmv else None,
        "identity_gmv": num(gmv_id),
        "identity_ok": gmv_id is None or abs(gmv_id - row.gmv) < Decimal("0.01"),
    }


def flow_table_json(table: FlowTable) -> dict[str, Any]:
    rows = [flow_json(r, table.total_gmv) for r in table.rows]
    return {
        "rows": rows,
        "total_gmv": num(table.total_gmv),
        "total_orders": table.total_orders,
        "gmv_sum": num(table.gmv_sum),
        "orders_sum": table.orders_sum,
        "adds_up": table.total_gmv is None or table.gmv_sum == table.total_gmv,
        "has_residual": table.residual is not None,
        "ctor_note": CTOR_NOTE,
    }


def cell_json(cell: CellStats | None) -> dict[str, Any]:
    cell = cell or CellStats()
    return {
        "orders": cell.orders,
        "gmv": num(cell.gmv),
        "net_revenue": num(cell.buyer_paid),
        "contribution": num(cell.contribution),
        "profit": num(cell.profit),
        "margin_pct": pct(cell.margin_pct),
        "aov": num(cell.aov),
        "orders_missing_profit": cell.orders_missing_profit,
        "orders_excluded": cell.orders_excluded,
    }


def five_json(f: FiveNumbers, *, comparable: bool = True, ads_known: bool = True) -> dict[str, Any]:
    """``comparable`` False = the previous period has no order lines: the "after" side is shown
    and every difference to the previous period is withheld (never a delta against nothing)."""
    cap = f.spend_cap
    out = _five_json(f)
    if not ads_known:  # owner #103 11a: no ad data at all gives no profit, never one before ads
        out["margin"].update(
            {"profit_before": None, "profit_after": None, "pct_before": None, "pct_after": None}
        )
    out["comparison"] = {
        "available": comparable,
        "reason": None if comparable else "no_order_lines_in_previous_period",
    }
    if not comparable:
        out["extra_revenue_per_extra_spend"].update(
            {
                "extra_revenue": None,
                "extra_spend": None,
                "per_vnd": None,
                "pct": None,
                "status": "undefined",
                "below_one": False,
            }
        )
        out["discount"].update({"vnd_before": None, "pct_before": None})
        out["margin"].update({"profit_before": None, "pct_before": None})
        out["orders"].update({"before": None, "change_pct": None})
        out["aov"].update({"before": None, "change_pct": None})
    del cap
    return out


def _five_json(f: FiveNumbers) -> dict[str, Any]:
    cap = f.spend_cap
    return {
        "discount": {
            "vnd_before": num(f.discount.vnd_before),
            "vnd_after": num(f.discount.vnd_after),
            "pct_before": pct(f.discount.pct_before),
            "pct_after": pct(f.discount.pct_after),
        },
        "extra_revenue_per_extra_spend": {
            "extra_revenue": num(f.extra_revenue),
            "extra_spend": num(f.extra_spend),
            "per_vnd": ratio(f.extra_revenue_per_extra_spend, 2),
            "pct": pct(f.extra_revenue_pct),
            "status": f.chi_status,
            "below_one": f.below_one,
        },
        "margin": {
            "profit_before": num(f.margin.vnd_before),
            "profit_after": num(f.margin.vnd_after),
            "pct_before": pct(f.margin.pct_before),
            "pct_after": pct(f.margin.pct_after),
            "is_partial": f.margin_is_partial,
            "cost_coverage_pct": pct(f.cost_coverage_pct),
        },
        "orders": {
            "before": num(f.orders[0]),
            "after": num(f.orders[1]),
            "change_pct": pct(f.orders[2]),
        },
        "aov": {
            "before": num(f.aov.vnd_before),
            "after": num(f.aov.vnd_after),
            "change_pct": pct(f.aov_change_pct),
        },
        "spend_cap": None
        if cap is None
        else {
            "spend_per_day": num(cap.spend),
            "cap": num(cap.cap),
            "remaining": num(cap.remaining),
            "used_pct": pct(cap.used_pct),
            "over_cap": cap.over_cap,
        },
        "chi_definition": "chi = quảng cáo + voucher + khuyến mãi + combo + hoa hồng",
    }


def five_for(
    now: PeriodView,
    before: PeriodView,
    cap: Decimal | None = None,
    product_id: str | None = None,
) -> FiveNumbers:
    return five_numbers(
        snapshot_of(before, product_id), snapshot_of(now, product_id), spend_cap=cap
    )


def excluded_summary(view: PeriodView) -> dict[str, Any]:
    """P92 B-1: what the excluded listings sold in the window. The shop totals include it; the
    product lists do not. Same GMV basis as the product rows (lines scaled to the shop totals)."""
    if not view.excluded:
        return {"count": 0, "gmv": 0, "orders": 0, "items": []}
    items: list[dict[str, Any]] = []
    gmv_sum, orders_sum = ZERO, 0
    for item_id, reason in sorted(view.excluded.items()):
        split = view.window_totals.split(item_id)  # the same splits as the product rows (D85.2)
        gmv, orders = (split.gmv, split.orders) if split else (ZERO, 0)
        gmv_sum += Decimal(str(gmv))
        orders_sum += int(orders or 0)
        items.append(
            {
                "item_id": item_id,
                "name": view.names.get(item_id) or item_id,
                "reason": reason,
                "gmv": num(gmv),
                "orders": int(orders or 0),
            }
        )
    return {
        "count": len(items),
        "gmv": num(gmv_sum),
        "orders": orders_sum,
        "items": items,
        "note": "Đã nằm trong tổng GMV, đơn và lợi nhuận của shop; không có thẻ, dòng sản phẩm "
        "hay cờ Phân tích riêng.",
    }
