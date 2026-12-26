"""Floor and ceiling from the item's OWN rolling windows (D507, spec §3). No fixed thresholds."""

from __future__ import annotations

from dataclasses import dataclass

from .inputs import EngineParams, ItemSeries, PeriodSums
from .values import add, count_noise, metric, spread

#: engine metric -> (registry id, "ratio" with a count-noise denominator field | None)
FUNNEL = {
    "views": ("views", None),
    "ctr": ("ctr", "views"),
    "ctor": ("ctor", "clicks"),
    "aov": ("aov", None),
}
#: cost metrics (ceiling): registry ratio id
COST_RATIO = {"ads_ratio": "cost_ads_pct"}
#: every cost ratio the engine judges against a ceiling: the stored ones (``COST_RATIO``, which
#: ``adapters.baseline_rows`` writes to ``metric_baselines``) plus the ETL-B3 shop ratios, computed
#: at run time only (shadow). Registry ``cost_*_pct`` are shares of NET REVENUE, as the ads ratio,
#: not of GMV (the design note's "÷ GMV"): one ratio place (G-ONE-CALC).
COST_CEILING = {
    **COST_RATIO,
    "affiliate_ratio": "cost_affiliate_pct",
    "offers_ratio": "cost_offers_pct",
}


@dataclass(frozen=True)
class Floor:
    baseline: float
    sigma: float
    bound: float
    windows_used: int


def _noise_base(window: PeriodSums, field: str | None) -> float | None:
    if field is None:
        return None
    v = getattr(window, field)
    return None if v is None else float(v)


def window_metric(w: PeriodSums, metric_id: str) -> float | None:
    """One window's value of an engine metric (views is a count; the rest are registry ratios)."""
    if metric_id == "views":
        return None if w.views is None else float(w.views)
    return metric(w, metric_id)


def baseline_value(windows: tuple[PeriodSums, ...], metric_id: str) -> float | None:
    """Count metric: mean of the window totals; ratio: ratio of the summed totals."""
    if not windows:
        return None
    if metric_id == "views":
        views = [float(w.views) for w in windows if w.views is not None]
        return sum(views) / len(views) if views else None
    known = [w for w in windows if metric(w, metric_id) is not None]
    return metric(add(known), metric_id) if known else None


def floor_of(
    series: ItemSeries, name: str, params: EngineParams, *, cost: bool = False
) -> Floor | None:
    """``None`` when the baseline has fewer than ``min_windows`` windows with the metric known."""
    metric_id, noise_field = (COST_CEILING[name], None) if cost else FUNNEL[name]
    per_window = [
        v for w in series.baseline_windows if (v := window_metric(w, metric_id)) is not None
    ]
    if len(per_window) < params.min_windows:
        return None
    base = baseline_value(series.baseline_windows, metric_id)
    if base is None:
        return None
    sigma = spread(per_window)
    if noise_field is not None:
        sigma = max(sigma, count_noise(base, _noise_base(series.window, noise_field)))
    bound = base + params.z * sigma if cost else base - params.z * sigma
    return Floor(base, sigma, bound, len(per_window))
