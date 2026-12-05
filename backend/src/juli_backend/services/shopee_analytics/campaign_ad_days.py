"""One ad spend per campaign-day, reconciled to the day's ONE total (registry ``ads_spend`` /
``ads_spend_product``).

The dashboard's day total is :func:`ads_days.resolve_ad_days` (the daily report day, else the
Connector day, else the period spread). The Connector's per-campaign rows are only the SHARES of
the part of that total that belongs to their ad type class (product / shop+ / livestream /
unknown): a day total also holds ad types that have no campaign row (shop-level DVHT), and the
campaigns must not absorb those.

Per day and class with campaign spend > 0 and a report figure for the class: the campaigns are
scaled to that figure. A class the report does not state keeps its Connector spend. A report class
with no campaign spend is a remainder: it goes to :data:`UNATTRIBUTED` (Đo lường sums to the
dashboard; no product gets it). A day without a per-type split (period spread, only the "all"
row, a negative total) keeps its Connector figures. Pure: no I/O.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping
from datetime import date
from decimal import Decimal

#: the key of the part of a day's total no campaign row carries (never a real campaign)
UNATTRIBUTED = "__unattributed__"

ZERO = Decimal(0)
ONE = Decimal(1)

#: day -> ad class -> the dashboard's spend of the class; None = the day has no usable split
ClassTotals = Mapping[date, Mapping[str, Decimal] | None]


def class_totals_of(
    days: Mapping[date, object], classify: Callable[[str | None], str]
) -> dict[date, dict[str, Decimal] | None]:
    """Per resolved day (``DayAds``): its spend per ad class from the per-type split, or None when
    the day has no split (empty, or only the report's "all" row) or a negative total."""
    out: dict[date, dict[str, Decimal] | None] = {}
    for day, figure in days.items():
        by_type = getattr(figure, "by_type", None) or {}
        if (getattr(figure, "spend", ZERO) or ZERO) < 0 or not by_type or set(by_type) == {"all"}:
            out[day] = None
            continue
        cells: dict[str, Decimal] = defaultdict(Decimal)
        for kind, t in by_type.items():
            cells[classify(kind)] += t.spend or ZERO
        out[day] = dict(cells)
    return out


def day_factors(
    campaigns: Mapping[tuple[str, date], tuple[str, Decimal]], totals: ClassTotals
) -> tuple[dict[tuple[date, str], Decimal], dict[date, Decimal]]:
    """(factor per (day, class), remainder per day) for ``campaigns``: (key, day) -> (class,
    spend)."""
    summed: dict[tuple[date, str], Decimal] = defaultdict(Decimal)
    for (_key, day), (cls, spend) in campaigns.items():
        summed[(day, cls)] += spend
    factor: dict[tuple[date, str], Decimal] = {}
    remainder: dict[date, Decimal] = {}
    for day, split in totals.items():
        if split is None:
            continue
        for cls, total in split.items():
            have = summed.get((day, cls), ZERO)
            if have > 0:
                if total >= 0:
                    factor[(day, cls)] = total / have
            elif total > 0:
                remainder[day] = remainder.get(day, ZERO) + total
    return factor, remainder


def reconcile(
    campaigns: Mapping[tuple[str, date], tuple[str, Decimal]], totals: ClassTotals
) -> dict[tuple[str, date], Decimal]:
    """The campaign-day spend scaled as described above, plus ``(UNATTRIBUTED, day)`` for a
    remainder."""
    factor, remainder = day_factors(campaigns, totals)
    out = {(k, d): spend * factor.get((d, cls), ONE) for (k, d), (cls, spend) in campaigns.items()}
    for day, value in remainder.items():
        out[(UNATTRIBUTED, day)] = value
    return out
