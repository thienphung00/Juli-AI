"""Δprofit: the ONE place the grill's approved dry-run formulas live (confirm.md item 6).

Funnel signals carry ΔGMV only. Each function returns ``None`` when a part is unknown.
"""

from __future__ import annotations


def cost_ratio_drift(current: float, baseline: float, base_amount: float) -> float | None:
    """(current ratio − BASELINE ratio) × current amount, when current > baseline (not the ceiling).

    ``base_amount`` is the ratio's own denominator in the window (registry ``cost_*_pct`` is a
    share of net revenue, so the amount is net revenue).
    """
    return (current - baseline) * base_amount if current > baseline else None


def margin_drop(current: float, baseline: float, base_amount: float) -> float | None:
    """(baseline margin − current margin) × current amount, when the margin fell."""
    return (baseline - current) * base_amount if current < baseline else None


def ads_under_break_even(
    spend: float, direct_roas: float, margin_before_ads: float
) -> float | None:
    """spend × (1 − direct ROAS × margin before ads); only when ROAS is under break-even."""
    value = spend * (1 - direct_roas * margin_before_ads)
    return value if value > 0 else None


def channel_loss(channel_profit: float) -> float | None:
    """A channel that loses money (registry ``channel_profit_<ch>`` < 0) is worth its loss."""
    return -channel_profit if channel_profit < 0 else None


def floor_shortfall(skus: list[tuple[float, float, float]]) -> float | None:
    """Σ (floor − price after discounts) × units over the SKUs sold under their floor; each item
    is (floor, price, units). ``None`` when no SKU is under its floor."""
    under = [(f - p) * u for f, p, u in skus if p < f]
    return sum(under) if under else None


def shop_unexplained(shop_delta_profit: float, product_delta_profits: list[float]) -> float:
    """A shop cost card is worth the unexplained part (rule 3)."""
    return shop_delta_profit - sum(product_delta_profits)


def product_rank_value(margin: float | None, ads_ratio: float | None) -> float | None:
    """A product cost signal takes the larger of its margin and ads-ratio Δprofit."""
    vals = [v for v in (margin, ads_ratio) if v is not None]
    return max(vals) if vals else None
