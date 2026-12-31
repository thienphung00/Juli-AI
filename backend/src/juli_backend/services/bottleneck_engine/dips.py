"""D846 (ETL-B5 t5): the (a) gap must survive leaving out the window's single worst day.

Pure, like the rest of the package. The window value the floor and baseline judge stays the
stored one (G-ONE-CALC). The caller hands in, per funnel metric, the worst day the database picked
(``ItemSeries.worst_days``, one row per item and metric: egress S1); this module only removes it:

- worst day = the day whose removal raises the window value the most (the read ranks days by the
  window value without them, a day whose removal leaves no divisor last); ties: the earliest;
- a ratio (CTR, CTOR, AOV) is recomputed through ``values.metric`` (the one ratio place) from the
  stored window's sums less that day's; views are the sum less that day, scaled back to the days
  with data (``D / (D - 1)``, the stored window counts only the days with order data);
- fewer than :data:`MIN_DAYS` days with order data: the check does not apply (``too_few_days``,
  edge 2);
- no row for the metric, or the read's stated window sums not equal to the stored window (partial
  or stale table), or no divisor left: ``unavailable`` (edge 5), the caller counts it.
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
#: engine metric -> the sums its value is computed from (a ratio: denominator, numerator)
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


def _without(window: PeriodSums, day: PeriodSums, fields: tuple[str, ...]) -> PeriodSums:
    out = {f: getattr(window, f) - (getattr(day, f) or Decimal(0)) for f in fields}
    return PeriodSums(**out)


def leave_one_out(series: ItemSeries, name: str) -> LeaveOneOut:
    """The worst day of ``name`` in the window and the window value without it."""
    fields = FIELDS[name]
    if series.worst_days is None:
        return LeaveOneOut("unavailable")
    worst = next((w for w in series.worst_days if w.metric == name), None)
    if worst is None:
        return LeaveOneOut("unavailable")
    for f in fields:
        stored = getattr(series.window, f)
        if stored is None or getattr(worst.window, f) != stored:
            return LeaveOneOut("unavailable")
    if worst.days < MIN_DAYS:
        return LeaveOneOut("too_few_days")
    value = window_metric(_without(series.window, worst.sums, fields), FUNNEL[name][0])
    if value is None:
        return LeaveOneOut("unavailable")  # no day can be left out: no divisor remains
    if name == "views":
        value = value * worst.days / (worst.days - 1)
    return LeaveOneOut("checked", worst.day, value)


__all__ = ["FIELDS", "MIN_DAYS", "LeaveOneOut", "leave_one_out"]
