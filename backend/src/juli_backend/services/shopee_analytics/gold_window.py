"""A screen's window read from its gold days (R3, D468b): profit, the ladder, the gate share.

Before R3 the screens took the window's shop profit and its ladder (Lợi nhuận gộp / đóng góp,
the three margins, the cost lines) from one pass over the window's order lines, while GMV, đơn and
ads came from the stored days: the two disagreed whenever a stored day differed from what the
lines give today (a day built before its settlement arrived, an older learned fee rate). Now a
screen's window (a view loaded with a stored-rows policy, ``PeriodData.rows_policy`` other than
``"raw"``) is the sum of its ``shop_metrics_daily`` rows by :func:`metrics.window_sum.sum_days`,
and its rates are registry metrics of those sums.

The raw policy (the materializer building one day, the reconciliation and back-test tools) keeps
the line computation: it is what writes the gold days, so it must never read them back.

A window with a day whose profit the materializer withheld on purpose (``detail.profit_reason``,
TikTok without an ads spend source, W3-Q5) stays on the line computation: its stored profit is
``None`` by rule, not a figure to sum.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal

from juli_backend.core.money import ZERO, pct_points
from juli_backend.services.metrics.window_sum import window_value
from juli_backend.services.shopee_analytics.compute import PeriodView
from juli_backend.services.shopee_profit.ladder import LADDER_METRICS, Ladder
from juli_backend.services.shopee_profit.shop_profit import (
    KnownCostProfit,
    Reliability,
    gate_profit,
    profit_reliability,
    stored_day_profit_trusted,
)

Components = dict[str, Decimal | None]

#: the ladder components a gold day states (``shopee_profit.ladder.components_of``' keys)
LADDER_COMPONENTS = (
    "net_revenue_known",
    "cogs",
    "packaging",
    "fees",
    "shipping_net",
    "affiliate_commission",
    "offer_promo",
    "offer_voucher",
    "offer_combo",
)
OFFER_COMPONENTS = ("offer_promo", "offer_voucher", "offer_combo")


def gold_window(view: PeriodView) -> Components | None:
    """The window's summed gold components, or ``None`` when this view keeps the line
    computation: raw policy, nothing stored, a day whose profit is withheld by rule, or a data day
    without its stored row whose GMV / đơn come from the lines (``rows_missing`` outside the S6
    partial window, which sums the stored rows for every figure)."""
    stored = view.data.stored
    if stored is None or view.data.rows_policy == "raw" or stored.profit_withheld:
        return None
    if view.rows_missing and not view.stored_days_only:
        return None
    return dict(stored.components)


def on_gold_days(
    kp: KnownCostProfit, gold: Components, shop_gmv: Decimal | None
) -> KnownCostProfit:
    """``kp`` (the line figure: its order count and the ads lines of the bridge) with the
    window's profit, margin, margin base and known-cost share taken from the summed gold days.
    The bridge still adds up: ``product_profit`` is the profit plus what the bridge charges
    beside it."""
    profit = gold.get("profit")
    margin = window_value("margin", gold, profit=profit) if profit is not None else None
    known = gold.get("known_cost_gmv")
    share = None
    if shop_gmv is not None and shop_gmv > 0 and known is not None:
        share = (known * 100 / shop_gmv).quantize(Decimal("0.1"))
    return replace(
        kp,
        reliability=gold_reliability(gold),
        profit=profit,
        margin_pct=pct_points(margin if isinstance(margin, Decimal) else None),
        buyer_paid=gold.get("net_revenue_known") or ZERO,
        gmv_share_pct=share,
        product_profit=None
        if profit is None
        else profit + kp.ads_unattributed_charged + kp.other_marketing_charged,
    )


def gold_reliability(gold: Components) -> Reliability | None:
    """The two-ratio verdict of the summed gold days, or ``None`` (today's known / headline rule)
    when a day of the window predates ROWS_VERSION 24 and lacks the line figures: a missing figure
    never withholds."""
    known = gold.get("known_cost_gmv")
    delivered, kept = gold.get("delivered_line_net"), gold.get("completeness_kept_net")
    base, days = gold.get("completeness_base"), gold.get("completeness_days")
    if known is None or delivered is None or kept is None or base is None or days is None:
        return None
    return profit_reliability(known, delivered, kept_net=kept, base=base, checkable_days=int(days))


def offers_of(gold: Components) -> Decimal | None:
    """Ưu đãi of the window: the three offer components summed over the gold days."""
    parts = [gold.get(c) for c in OFFER_COMPONENTS]
    known = [p for p in parts if p is not None]
    return sum(known, ZERO) if known else None


def gold_ladder(
    gold: Components,
    *,
    ads_spend: Decimal | None,
    other_marketing: Decimal | None,
    profit: Decimal | None,
) -> Ladder:
    """The window's ladder over its summed gold components (``ladder_of``'s contract: the shown
    ``profit`` wins over the registry's own difference, so ROI and the margin end on it)."""
    comps: Components = {c: gold.get(c) for c in LADDER_COMPONENTS}
    comps["ads_spend"] = ads_spend
    comps["other_marketing"] = other_marketing
    given = {} if profit is None else {"profit": profit}
    values = {m: window_value(m, comps, **given) for m in LADDER_METRICS}
    return Ladder(comps, values)


def day_profit_shown(view: PeriodView, day: date) -> Decimal | None:
    """GAP-walk-e3 (G-ONE-CALC): one stored day's profit as the screen's profit card shows that
    day as its own window: the gold day's profit and known-cost share (:func:`on_gold_days`)
    behind the reliability gate (``shop_profit.gate_profit``, the gate of
    ``shared.shop_profit_of``). ``None`` ("—") when the day has no stored row, the view keeps
    the line computation, the stored day is not trusted (R1, ``stored_day_profit_trusted``: an
    in-transit order that day, or the two-ratio rule fails), or the gate withholds it."""
    stored = view.data.stored
    if gold_window(view) is None or stored is None:
        return None
    comps = stored.day_components.get(day)
    if comps is None or comps.get("profit") is None:
        return None
    gmv = comps.get("gmv")
    # R1: a stored day row written before the in-transit fix holds -ads for a day of in-transit
    # orders, and a day whose known-cost share is outside 70-100 % is not shown either
    reliability = gold_reliability(comps)  # the window's rule on the day's own figures
    if not stored_day_profit_trusted(view.pairs, day, gmv, reliability=reliability):
        return None
    known = comps.get("known_cost_gmv")
    share = None
    if gmv is not None and gmv > 0 and known is not None:
        share = (known * 100 / gmv).quantize(Decimal("0.1"))
    orders = comps.get("orders")
    kp = KnownCostProfit(
        profit=comps.get("profit"),
        margin_pct=None,
        orders=0 if orders is None else int(orders),
        gmv=known or ZERO,
        gmv_share_pct=share,
        ads_known=view.ads.known_spend is not None,
        shop_gmv_shown=gmv is not None,
        reliability=reliability,
    )
    return gate_profit(kp).profit


__all__ = [
    "day_profit_shown",
    "gold_ladder",
    "gold_reliability",
    "gold_window",
    "offers_of",
    "on_gold_days",
]
