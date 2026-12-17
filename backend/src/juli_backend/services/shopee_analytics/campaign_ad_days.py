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
dashboard; no product gets it). A day with no ad type stating part of its total (only the
report's "all" row, or a residual type) puts that part, beyond the campaigns of classes it does
not state, on UNATTRIBUTED (batch 8: the day total is the truth). A day without a split (period
spread, top-up, a negative or unknown total) keeps its Connector figures. Pure: no I/O.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping
from datetime import date
from decimal import Decimal

from juli_backend.core.money import ZERO
from juli_backend.services.shopee_profit.ads_days import (
    SOURCE_INCOME_TOPUP,
    SOURCE_PERIOD_SPREAD,
    UNTYPED_KEYS,
)

#: the key of the part of a day's total no campaign row carries (never a real campaign)
UNATTRIBUTED = "__unattributed__"

#: the pseudo class of a day's spend no ad type states (the report's "all" row, or a residual
#: type): the part of the day total the typed classes do not explain
UNTYPED = "__untyped__"

ONE = Decimal(1)

#: day -> ad class -> the dashboard's spend of the class; None = the day has no usable split
ClassTotals = Mapping[date, Mapping[str, Decimal] | None]


def class_totals_of(
    days: Mapping[date, object], classify: Callable[[str | None], str]
) -> dict[date, dict[str, Decimal] | None]:
    """Per resolved day (``DayAds``): its spend per ad class from the per-type split, plus
    :data:`UNTYPED` for the part no ad type states (batch 8 G1: a daily-report day with only the
    "all" row, or a day above its typed rows). None when the day has no usable split: a negative
    or unknown total, or a period-spread / top-up day (G4: its figure has no campaign to share,
    the campaigns keep their own, no remainder)."""
    out: dict[date, dict[str, Decimal] | None] = {}
    for day, figure in days.items():
        by_type = getattr(figure, "by_type", None) or {}
        spend = getattr(figure, "spend", None)
        source = getattr(figure, "source", None)
        if spend is None or spend < 0 or source in (SOURCE_PERIOD_SPREAD, SOURCE_INCOME_TOPUP):
            out[day] = None
            continue
        cells: dict[str, Decimal] = defaultdict(Decimal)
        for kind, t in by_type.items():
            if kind not in UNTYPED_KEYS:
                cells[classify(kind)] += t.spend or ZERO
        untyped = spend - sum(cells.values(), ZERO)
        if untyped > 0:
            cells[UNTYPED] = untyped
        out[day] = dict(cells)
    return out


def day_factors(
    campaigns: Mapping[tuple[str, date], tuple[str, Decimal]], totals: ClassTotals
) -> tuple[dict[tuple[date, str], Decimal], dict[date, Decimal]]:
    """(factor per (day, class), remainder per day) for ``campaigns``: (key, day) -> (class,
    spend). The untyped part of a day's total is a remainder only beyond what the campaigns of
    classes the day does not state carry; those campaigns are scaled down to the untyped part."""
    summed: dict[tuple[date, str], Decimal] = defaultdict(Decimal)
    for (_key, day), (cls, spend) in campaigns.items():
        summed[(day, cls)] += spend
    factor: dict[tuple[date, str], Decimal] = {}
    remainder: dict[date, Decimal] = {}
    for day, split in totals.items():
        if split is None:
            continue
        # the part of the day's total no campaign of a stated class carries: the report's untyped
        # part and the stated classes without any campaign spend
        free = split.get(UNTYPED, ZERO)
        for cls, total in split.items():
            if cls == UNTYPED:
                continue
            have = summed.get((day, cls), ZERO)
            if have > 0:
                if total >= 0:
                    factor[(day, cls)] = total / have
            elif total > 0:
                free += total
        # campaigns of classes the day does not state share only that free part (the day total is
        # the truth, G7): scaled down to it, to 0 when there is none; what is left is a remainder
        unstated = {c: v for (d, c), v in summed.items() if d == day and c not in split and v > 0}
        carried = sum(unstated.values(), ZERO)
        if carried > free:
            for cls in unstated:
                factor[(day, cls)] = free / carried
        elif free > carried:
            remainder[day] = remainder.get(day, ZERO) + free - carried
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
