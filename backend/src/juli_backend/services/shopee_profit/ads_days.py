"""P100 A.5: ONE ad spend per day, for every screen.

Three sources describe a shop's ad spend; each day takes the first one that has it:

1. ``daily_report`` -- the daily CSV report (``traffic_overview`` ads stream, one row per ad type):
   Shopee's own closed-day figure (R12, 2026-11-17: it wins over the Connector, which sums the
   campaigns it saw and ran 135k under the report in a month);
2. ``connector`` -- the Connector's ``ads_campaign_daily`` (finished days, one row per campaign):
   it fills only the days the report lacks (the newest days, before the file is exported);
3. ``period_spread`` -- the CSV period reports (``ads_campaign_period``): the period's spend
   spread evenly over its days, the newer report answering a day two reports share. This is
   the same pro-rata share :func:`ads_sources.resolve_ad_spend` uses (days in the range ÷ days in
   the window), taken one day at a time so a day is answered once.

P100 B.3: once the Connector reads ads daily, a day after its newest read (``connector_until``)
is missing -- the Connector has not read it yet -- and is never filled with an older period
report's daily average.

A day with none of them has no figure (``None``, "chưa có dữ liệu"): it is never 0, and never in
a total. A day that two sources cover is counted once (the first source), and every figure of
that day -- spend, GMV, orders and each type's impressions / clicks -- comes from that one source: a
Connector day (its 90-day history backfill included) always beats a file day. The ``source`` of
each day travels with the figure, so a payload can say where each day came from.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal

from juli_backend.services.shopee_profit.ads_sources import AdWindow, campaign_key
from juli_backend.services.shopee_profit.money import ZERO

SOURCE_CONNECTOR = "connector"
SOURCE_DAILY_REPORT = "daily_report"
SOURCE_PERIOD_SPREAD = "period_spread"
SOURCE_INCOME_TOPUP = "income_topup"

#: batch 8 A2: the type a day's spend sits under when no ad type states it (every đồng has one
#: type: the per-type split adds up to the day's spend). None of these is a product / Shop+ /
#: livestream type (``ad_type_class`` reads them as unknown, the "Khác" row).
TYPE_UNALLOCATED = "unallocated"  # the day figure is above its typed campaigns (shop-stats spend)
TYPE_PERIOD_REPORT = "period_report"  # a period report spread over days has no type split
TYPE_INCOME_TOPUP = "income_topup"  # the income export's ads top-up, no ads report that day
#: every per-type key that is not an ad type of Shopee: it reads as "Khác" on every screen
UNTYPED_KEYS = frozenset({"all", TYPE_UNALLOCATED, TYPE_PERIOD_REPORT, TYPE_INCOME_TOPUP})
_RESIDUAL_TYPE = {
    SOURCE_PERIOD_SPREAD: TYPE_PERIOD_REPORT,
    SOURCE_INCOME_TOPUP: TYPE_INCOME_TOPUP,
}


@dataclass(frozen=True)
class TypeFigure:
    """One ad type's figures of a day (placed orders)."""

    spend: Decimal | None = None
    gmv: Decimal = ZERO
    orders: Decimal = ZERO
    #: P100 B.4c: the type's ad impressions / clicks of the day (None = not posted)
    impressions: Decimal | None = None
    clicks: Decimal | None = None


@dataclass(frozen=True)
class DayAds:
    """One day's ad figures and the source they came from. ``spend`` is ``None`` when the source
    states no cost for the day (unknown, never 0); a stated 0 is ``Decimal(0)``."""

    spend: Decimal | None
    gmv: Decimal
    orders: Decimal
    source: str
    by_type: Mapping[str, TypeFigure] = field(default_factory=dict)
    #: batch 8 G2: the typed rows state more than the day's figure; the day total stays the truth
    #: (nothing is scaled) and the stored day records ``detail.typed_over_total``
    typed_over_total: bool = False


def complete_types(day: DayAds) -> DayAds:
    """``day`` with its per-type spend adding up to its spend (batch 8 A2): what no typed row
    states goes under one explicit residual type (:data:`_RESIDUAL_TYPE` by source, else
    :data:`TYPE_UNALLOCATED`), never dropped and never counted twice. A day with an unknown spend
    (or an unknown typed spend) is left as it is: nothing to add up. Pure."""
    if day.spend is None or any(t.spend is None for t in day.by_type.values()):
        return day
    residual = day.spend - sum((t.spend or ZERO for t in day.by_type.values()), ZERO)
    if residual < ZERO:
        return replace(day, typed_over_total=True)
    if residual == ZERO:
        return day
    kind = _RESIDUAL_TYPE.get(day.source, TYPE_UNALLOCATED)
    by_type = dict(day.by_type)
    by_type[kind] = (
        TypeFigure((by_type[kind].spend or ZERO) + residual)
        if kind in by_type
        else TypeFigure(residual)
    )
    return replace(day, by_type=by_type)


def resolve_ad_days(
    connector: Mapping[date, DayAds],
    daily_report: Mapping[date, DayAds],
    windows: Iterable[AdWindow],
    start: date,
    end: date,
    *,
    connector_until: date | None = None,
) -> dict[date, DayAds]:
    """The figure of every day of ``start..end`` that has one (see the module docstring).
    ``connector_until``: the shop's newest Connector ads day; later days take no period spread."""
    out: dict[date, DayAds] = {}
    by_campaign: dict[str, dict[tuple[date, date], list[AdWindow]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for w in windows:
        by_campaign[campaign_key(w.campaign)][(w.start, w.end)].append(w)
    day = start
    while day <= end:
        if day in daily_report:
            out[day] = daily_report[day]
        elif day in connector:
            out[day] = connector[day]
        elif connector_until is None or day <= connector_until:
            spread = _period_day(by_campaign, day)
            if spread is not None:
                out[day] = spread
        day += timedelta(days=1)
    return {d: complete_types(f) for d, f in out.items()}


def _period_day(
    by_campaign: Mapping[str, Mapping[tuple[date, date], list[AdWindow]]], day: date
) -> DayAds | None:
    spend: Decimal | None = ZERO
    gmv = orders = ZERO
    found = False
    for by_window in by_campaign.values():
        # the newest report answers the day, an older overlapping one never adds to it
        for (w_start, w_end), rows in sorted(by_window.items(), reverse=True):
            if not w_start <= day <= w_end:
                continue
            span = Decimal((w_end - w_start).days + 1)
            for row in rows:
                # a row with no stated cost makes the day's spend unknown, never 0
                spend = None if spend is None or row.spend is None else spend + row.spend / span
                gmv += (row.gmv or ZERO) / span
                orders += (row.orders or ZERO) / span
            found = True
            break
    if not found:
        return None
    return DayAds(spend, gmv, orders, SOURCE_PERIOD_SPREAD, {})


def add_income_topup(
    days: Mapping[date, DayAds], topup_by_day: Mapping[date, Decimal]
) -> dict[date, DayAds]:
    """E80: the ads top-up the income export took from order revenue ("Phí DVHT Nạp Tiền Tự Động")
    is a wallet recharge, never a platform fee; the ads report is the actual spend. A day that HAS
    an ads figure (any amount) keeps it: the top-up is only how it was paid. Only a day with NO
    ads figure at all counts the top-up as its spend, with source ``income_topup`` so the gap is
    visible. A top-up is never added on top of a day's ads report."""
    out = dict(days)
    for day, amount in topup_by_day.items():
        if amount > ZERO and day not in out:
            out[day] = complete_types(DayAds(amount, ZERO, ZERO, SOURCE_INCOME_TOPUP, {}))
    return out


def source_counts(days: Mapping[date, DayAds]) -> dict[str, int]:
    """How many days each source answered (for the ``sources`` / coverage fields)."""
    out: dict[str, int] = defaultdict(int)
    for figure in days.values():
        out[figure.source] += 1
    return dict(out)
