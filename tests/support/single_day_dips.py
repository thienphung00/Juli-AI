"""ETL-B5 t5 (D846) test support: the per-day path, kept in tests only.

Production reads ONE row per (candidate item, funnel metric) from the database: the worst day and
the window's stated sums (``MetricWindowsRepo.worst_funnel_days``, egress S1). Tests need two
things the production path no longer has:

- :func:`worst_days`: the same reduction in Python, from a list of per-day sums to the engine's
  ``ItemSeries.worst_days`` input, so engine tests can be written as days;
- :func:`per_day_leave_one_out`: the per-day leave-one-out as first shipped (cbb32ca01), the oracle
  the batched read is checked against (same worst day, same value, same status).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date
from decimal import Decimal

from juli_backend.services.bottleneck_engine.dips import FIELDS, MIN_DAYS, LeaveOneOut
from juli_backend.services.bottleneck_engine.floors import FUNNEL, window_metric
from juli_backend.services.bottleneck_engine.inputs import PeriodSums, WorstDay

DAY_FIELDS = ("views", "clicks", "orders", "gmv")


def _stated(days: Sequence[PeriodSums], field: str) -> Decimal | None:
    vals = [getattr(d, field) for d in days if getattr(d, field) is not None]
    return sum(vals, Decimal(0)) if vals else None


def _removal_key(stated: PeriodSums, day: PeriodSums, name: str) -> float | None:
    """What the read ranks days by: the window value without the day (unscaled for views)."""
    rest = [
        None if getattr(stated, f) is None else getattr(stated, f) - (getattr(day, f) or 0)
        for f in FIELDS[name]
    ]
    if name == "views":
        return None if rest[0] is None else float(rest[0])
    den, num = rest
    if num is None or den is None or den == 0:
        return None
    return float(num) / float(den)


def worst_days(day_sums: Iterable[PeriodSums]) -> tuple[WorstDay, ...]:
    """Per funnel metric: the day whose removal raises the window value the most (a day whose
    removal leaves no divisor last), ties to the earliest; with the window's stated sums over the
    days with order data and their count. No such day: ``()``."""
    days = sorted(
        (d for d in day_sums if d.orders is not None), key=lambda d: d.end_day or date.min
    )
    if not days:
        return ()
    stated = PeriodSums(**{f: _stated(days, f) for f in DAY_FIELDS})
    out = []
    for name in FIELDS:
        best: tuple[float, PeriodSums] | None = None
        for d in days:
            key = _removal_key(stated, d, name)
            if key is not None and (best is None or key > best[0]):
                best = (key, d)
        pick = days[0] if best is None else best[1]
        assert pick.end_day is not None
        out.append(
            WorstDay(
                metric=name,
                day=pick.end_day,
                sums=PeriodSums(**{f: getattr(pick, f) for f in DAY_FIELDS}),
                window=stated,
                days=len(days),
            )
        )
    return tuple(out)


def per_day_leave_one_out(
    window: PeriodSums, day_sums: Sequence[PeriodSums] | None, name: str
) -> LeaveOneOut:
    """The oracle: ``dips.leave_one_out`` as first shipped, on the per-day sums."""
    fields = FIELDS[name]
    if day_sums is None:
        return LeaveOneOut("unavailable")
    days = tuple(d for d in day_sums if d.orders is not None)
    if any(d.end_day is None for d in days):
        return LeaveOneOut("unavailable")
    for f in fields:
        if getattr(window, f) is None or _stated(days, f) != getattr(window, f):
            return LeaveOneOut("unavailable")
    if len(days) < MIN_DAYS:
        return LeaveOneOut("too_few_days")
    metric_id = FUNNEL[name][0]
    best: tuple[float, date] | None = None
    for d in sorted(days, key=lambda x: x.end_day or date.min):
        rest = PeriodSums(**{f: getattr(window, f) - (getattr(d, f) or Decimal(0)) for f in fields})
        value = window_metric(rest, metric_id)
        if value is None:
            continue
        if name == "views":
            value = value * len(days) / (len(days) - 1)
        if best is None or value > best[0]:
            assert d.end_day is not None
            best = (value, d.end_day)
    if best is None:
        return LeaveOneOut("unavailable")
    return LeaveOneOut("checked", best[1], best[0])


__all__ = ["DAY_FIELDS", "per_day_leave_one_out", "worst_days"]
