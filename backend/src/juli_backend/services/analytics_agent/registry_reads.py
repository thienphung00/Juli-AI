"""Registry metrics over values Chat already holds. No formula lives here: the registry's own
expression is evaluated; only a derived input (`contribution`, defined by the registry as profit
before ads) is handed in as a value."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from juli_backend.services.metrics.compute import _Context, raw_value


def aov(gmv: Any, orders: Any) -> float | None:
    """`aov` = gmv / orders (registry); None when either is missing or there is no order."""
    if gmv is None or orders is None:
        return None
    ctx = _Context({"gmv": Decimal(str(gmv)), "orders": Decimal(str(orders))}, None, {})
    v = ctx.ref("aov")
    return float(v) if isinstance(v, Decimal) else None


def roas_break_even(net_revenue_known: Any, contribution: Any) -> float | None:
    """`roas_break_even` = net_revenue_known / contribution (registry); None when either is
    missing or the contribution is not positive."""
    if net_revenue_known is None or contribution is None:
        return None
    ctx = _Context({"net_revenue_known": Decimal(str(net_revenue_known))}, None, {})
    ctx.memo["contribution"] = Decimal(str(contribution))
    v = ctx.ref("roas_break_even")
    return float(v) if isinstance(v, Decimal) and v > 0 else None


def roas_direct(ads_gmv_direct: Any, cost_ads: Any) -> float | None:
    """`roas_direct` = ads_gmv_direct / cost_ads (registry); `cost_ads` is a derived metric there,
    handed in as a value."""
    if ads_gmv_direct is None or cost_ads is None:
        return None
    ctx = _Context({"ads_gmv_direct": Decimal(str(ads_gmv_direct))}, None, {})
    ctx.memo["cost_ads"] = Decimal(str(cost_ads))
    v = ctx.ref("roas_direct")
    return float(v) if isinstance(v, Decimal) else None


def roas(ads_gmv_platform: Any, cost_ads: Any) -> float | None:
    """`roas` = ads_gmv_platform / cost_ads (registry); `cost_ads` is a derived metric there,
    handed in as a value (the shop-level ROAS of the weekly analysis)."""
    if ads_gmv_platform is None or cost_ads is None:
        return None
    ctx = _Context({"ads_gmv_platform": Decimal(str(ads_gmv_platform))}, None, {})
    ctx.memo["cost_ads"] = Decimal(str(cost_ads))
    v = ctx.ref("roas")
    return float(v) if isinstance(v, Decimal) else None


ZERO = Decimal(0)


def campaign_profit_after_ads(contribution: Any, ads_spend: Any) -> Decimal | None:
    """`profit` (registry) of one campaign: its `contribution` (profit before ads, handed in) minus
    its ads spend; a campaign carries no affiliate or other marketing cost, so both are 0."""
    if contribution is None or ads_spend is None:
        return None
    ctx = _Context(
        {
            "ads_spend": Decimal(str(ads_spend)),
            "affiliate_commission": ZERO,
            "other_marketing": ZERO,
        },
        None,
        {},
    )
    ctx.memo["contribution"] = Decimal(str(contribution))
    v = ctx.ref("profit")
    return v if isinstance(v, Decimal) else None


def channel_profit_ads(components: Any) -> Decimal | None:
    """`channel_profit_ads` (registry): net revenue of the known orders x (confirmed ads GMV over
    shop GMV) x `contribution_rate` - `cost_ads`, over the window's registry components."""
    v = raw_value("channel_profit_ads", components)
    return v if isinstance(v, Decimal) else None


def cost_marketing(cost_ads: Any, cost_affiliate: Any, cost_offers: Any) -> float | None:
    """`cost_marketing` (registry) = cost_ads + cost_affiliate + cost_offers (Ưu đãi counts, fees
    never). A line Chat has no figure for adds nothing; all three unknown = None, never 0."""
    return _marketing(cost_ads, cost_affiliate, cost_offers, None)[0]


def cost_marketing_pct(
    cost_ads: Any, cost_affiliate: Any, cost_offers: Any, net_revenue: Any
) -> float | None:
    """`cost_marketing_pct` (registry) = cost_marketing / net_revenue (a share, 0.27 = 27 %)."""
    if net_revenue is None:
        return None
    return _marketing(cost_ads, cost_affiliate, cost_offers, net_revenue)[1]


def _marketing(
    cost_ads: Any, cost_affiliate: Any, cost_offers: Any, net_revenue: Any
) -> tuple[float | None, float | None]:
    lines = {"cost_ads": cost_ads, "cost_affiliate": cost_affiliate, "cost_offers": cost_offers}
    if all(v is None for v in lines.values()):
        return None, None
    comps: dict[str, Decimal | None] = {
        "net_revenue": None if net_revenue is None else Decimal(str(net_revenue))
    }
    ctx = _Context(comps, None, {})
    for k, v in lines.items():
        ctx.memo[k] = ZERO if v is None else Decimal(str(v))
    total, pct = ctx.ref("cost_marketing"), ctx.ref("cost_marketing_pct")
    return (
        float(total) if isinstance(total, Decimal) else None,
        float(pct) if isinstance(pct, Decimal) else None,
    )


#: the order-outcome ids of the shop total (batch-1204 T2): the same ids the dashboard, Đo lường
#: and the export read; no formula lives here
ORDER_OUTCOME_IDS = (
    "cancelled_gmv",
    "cancelled_orders",
    "in_transit_gmv",
    "refund_gmv",
    "unknown_status_gmv",
    "delivered_revenue",
    "payout",
)


#: the ids derived from Shopee's cancelled / returned totals (owner D350, B5-3 Q95)
DERIVED_FROM_TOTALS = frozenset({"delivered_revenue"})


def order_outcomes(
    components: Any, *, cancelled_complete: bool = True, returned_complete: bool = True
) -> dict[str, Decimal | None]:
    """Cancelled, in-transit, refund, delivered revenue and payout of one window over its registry
    components, each evaluated by the registry (``None`` = no figure: a dash, never 0).

    TD-13 / owner D350: while Shopee's cancelled or returned total covers under 100 % of the days
    (``PeriodMetrics.cancelled_complete``, ``profit_bridge.returned_complete``), every figure
    derived from it is ``None``; the cancelled / refund figures themselves keep what Shopee states
    (their coverage is shown as data) -- the dashboard's ``profit_bridge._delivered_unknown``."""
    partial = not (cancelled_complete and returned_complete)
    out: dict[str, Decimal | None] = {}
    for metric_id in ORDER_OUTCOME_IDS:
        if partial and metric_id in DERIVED_FROM_TOTALS:
            out[metric_id] = None
            continue
        v = raw_value(metric_id, components)
        out[metric_id] = v if isinstance(v, Decimal) else None
    return out
