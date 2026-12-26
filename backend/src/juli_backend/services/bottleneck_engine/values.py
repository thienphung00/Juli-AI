"""The ONE place ratios are computed: registry ids over additive sums (G-ONE-CALC)."""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from decimal import Decimal

from juli_backend.services.metrics.window_sum import window_value

from .inputs import PeriodSums

_COMPONENT_FIELDS = (
    "views",
    "clicks",
    "orders",
    "gmv",
    "ads_spend",
    "ads_gmv_direct",
    "affiliate_commission",
    "affiliate_gmv",
    "net_revenue",
    "net_revenue_known",
)


def _sum(sums: Sequence[PeriodSums], name: str) -> Decimal | None:
    vals = [getattr(s, name) for s in sums]
    return None if not vals or any(v is None for v in vals) else sum(vals, Decimal(0))


def add(sums: Sequence[PeriodSums]) -> PeriodSums:
    """Window sums add field by field; a field unknown in any window is unknown in the total."""
    return PeriodSums(
        views=_sum(sums, "views"),
        clicks=_sum(sums, "clicks"),
        orders=_sum(sums, "orders"),
        gmv=_sum(sums, "gmv"),
        ads_spend=_sum(sums, "ads_spend"),
        ads_gmv_direct=_sum(sums, "ads_gmv_direct"),
        affiliate_commission=_sum(sums, "affiliate_commission"),
        affiliate_gmv=_sum(sums, "affiliate_gmv"),
        affiliate_orders=_sum(sums, "affiliate_orders"),
        offers_cost=_sum(sums, "offers_cost"),
        net_revenue=_sum(sums, "net_revenue"),
        net_revenue_known=_sum(sums, "net_revenue_known"),
        contribution=_sum(sums, "contribution"),
        profit=_sum(sums, "profit"),
    )


def metric(sums: PeriodSums, metric_id: str) -> float | None:
    """A registry metric of ``sums`` (``None`` when a part is unknown or the divisor is 0)."""
    comps = {n: getattr(sums, n) for n in _COMPONENT_FIELDS}
    given = {}
    if sums.contribution is not None:
        given["contribution"] = sums.contribution
    if sums.offers_cost is not None:
        given["cost_offers"] = sums.offers_cost
    if sums.profit is not None:
        given["profit"] = sums.profit
    value = window_value(metric_id, comps, **given)
    return None if value is None else float(value)


def profit_per_gmv(sums: PeriodSums) -> float | None:
    """Profit ÷ GMV of a period (the cost-to-GMV conversion of Q230); ``None`` unless positive."""
    if sums.profit is None or sums.gmv is None or sums.gmv <= 0 or sums.profit <= 0:
        return None
    return float(sums.profit / sums.gmv)


def count_noise(p: float, n: float | None) -> float:
    """Binomial count noise of a ratio ``p`` over ``n`` trials (design note §3)."""
    if n is None or n <= 0 or not 0 <= p <= 1:
        return 0.0
    return math.sqrt(p * (1 - p) / n)


def spread(values: list[float]) -> float:
    """Sample standard deviation of the rolling-window values (0 with fewer than 2)."""
    return statistics.stdev(values) if len(values) >= 2 else 0.0
