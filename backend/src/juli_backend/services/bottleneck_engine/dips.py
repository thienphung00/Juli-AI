"""D846 (ETL-B5 t5): the (a) gap must survive leaving out the window's single worst day.

Pure, like the rest of the package. The window value the floor and baseline judge stays the
stored one (G-ONE-CALC); the per-day sums (``ItemSeries.day_sums``) only pick the worst day and
give the window value without it:

- a ratio (CTR, CTOR, AOV) is recomputed through ``values.metric`` (the one ratio place) from the
  window's sums less that day's; views are the sum less that day, scaled back to the days with
  data (``D / (D - 1)``, the stored window counts only the days with order data);
- the worst day is the one whose removal raises the value the most; ties: the earliest;
- fewer than :data:`MIN_DAYS` days with order data: the check does not apply (``too_few_days``,
  edge 2);
- no per-day sums, a day without its date, or days whose stated fields do not sum to the stored
  window (partial or stale table): ``unavailable`` (edge 5), the caller counts it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from .floors import FUNNEL, window_metric
from .inputs import ItemSeries, PeriodSums

#: a window needs this many days with order data before one day is separable from the trend
MIN_DAYS = 3
#: engine metric -> the sums its value is computed from
FIELDS: dict[str, tuple[str, ...]] = {
    "views": ("views",),
    "ctr": ("views", "clicks"),
    "ctor": ("clicks", "orders"),
    "aov": ("orders", "gmv"),
}
Status = Literal["checked", "too_few_days", "unavailable"]


@dataclass(frozen=True)
class LeaveOneOut:
    status: Status
    #: the day left out and the window value without it (``checked`` only)
    day: date | None = None
    value: float | None = None


def _stated(days: tuple[PeriodSums, ...], field: str) -> Decimal | None:
    vals = [getattr(d, field) for d in days if getattr(d, field) is not None]
    return sum(vals, Decimal(0)) if vals else None


def _without(window: PeriodSums, day: PeriodSums, fields: tuple[str, ...]) -> PeriodSums:
    out = {f: getattr(window, f) - (getattr(day, f) or Decimal(0)) for f in fields}
    return PeriodSums(**out)


def leave_one_out(series: ItemSeries, name: str) -> LeaveOneOut:
    """The worst day of ``name`` in the window and the window value without it."""
    fields = FIELDS[name]
    if series.day_sums is None:
        return LeaveOneOut("unavailable")
    days = tuple(d for d in series.day_sums if d.orders is not None)
    if any(d.end_day is None for d in days):
        return LeaveOneOut("unavailable")
    for f in fields:
        if getattr(series.window, f) is None or _stated(days, f) != getattr(series.window, f):
            return LeaveOneOut("unavailable")
    if len(days) < MIN_DAYS:
        return LeaveOneOut("too_few_days")
    metric_id = FUNNEL[name][0]
    best: tuple[float, date] | None = None
    dated = sorted(((d.end_day, d) for d in days if d.end_day is not None), key=lambda t: t[0])
    for day, d in dated:
        rest = _without(series.window, d, fields)
        value = window_metric(rest, metric_id)
        if value is None:
            continue  # the rest has no divisor: this day cannot be left out
        if name == "views":
            value = value * len(days) / (len(days) - 1)
        if best is None or value > best[0]:
            best = (value, day)
    if best is None:
        return LeaveOneOut("unavailable")
    return LeaveOneOut("checked", best[1], best[0])


__all__ = ["FIELDS", "MIN_DAYS", "LeaveOneOut", "leave_one_out"]
