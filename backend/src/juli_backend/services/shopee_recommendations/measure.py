"""Readings at the plan end and the calibration job (ADR-121 d.4), plus the one-off
natural-experiment backfill (d.5).

DB side: daily series per product (and per campaign) from the stored Shopee data, the verified
time of each execution from ``card_events``, the frozen prediction from the `proposed` payload.
Pure side: :mod:`.impact` (ADR-077 DiD), :mod:`.learning` (calibration math). When a card's
clock starts is :mod:`.verification`'s one rule: an unconfirmed card is neither read nor learned
from, and a card whose read-back failed is never learned from.

Nothing here changes a card or a proposal's text; it appends `impact_final` events and rewrites
the shop's own calibration rows. No row of client shop B ever reaches another shop's calibration.
"""

from __future__ import annotations

import math
import uuid
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import partial
from typing import Any, TypeVar

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.domains.decisions import facade as decisions
from juli_backend.facts.ads_campaign_days import (
    campaign_days,
)
from juli_backend.facts.ads_campaign_days import (
    load_campaign_days as load_ads_campaign_days,
)
from juli_backend.models.card_events import (
    ACTOR_SYSTEM,
    EVENT_IMPACT_FINAL,
    EVENT_IMPACT_PRELIMINARY,
    EVENT_VERIFIED,
    CardEvent,
)
from juli_backend.models.models import ActionCard
from juli_backend.models.shop_proposals import STATUS_EXECUTED
from juli_backend.models.shopee_plans import (
    PLAN_EXECUTED,
    ShopRecoChangeSet,
    ShopRecoPlan,
    ShopRecoPlanCard,
)
from juli_backend.models.shopee_profit import AdsChangeLog
from juli_backend.repositories import PlatformDailyMetricsRepo, PlatformPromotionsRepo
from juli_backend.services.card_measure import reader
from juli_backend.services.ingest import read_days
from juli_backend.services.ingest.item_ids import is_placeholder_item
from juli_backend.services.kpi_cache import data_version
from juli_backend.services.shop_proposals import lifecycle
from juli_backend.services.shopee_analytics import (
    campaign_ad_days,
    forecast_base,
    loaders,
    materialize,
    stored,
)
from juli_backend.services.shopee_analytics.windows import MAX_WINDOW_DAYS, Window
from juli_backend.services.shopee_kpi.exclusions import contract_excluded_days
from juli_backend.services.shopee_profit import registry_ratios as rr
from juli_backend.services.shopee_recommendations import (
    ads_readback,
    change_sets,
    config,
    impact,
    isolation,
    learning,
    product_queue,
    result_store,
    running,
    store,
    verdict,
    verification,
)
from juli_backend.services.shopee_recommendations.kinds import KINDS, spec
from juli_backend.services.shopee_recommendations.learning import Observation
from juli_backend.services.shopee_recommendations.prediction import factor_from, prior_range

ITEM_DAILY = ("item_traffic_sources", "item_by_source")
ADS_DAILY = "ads_campaign_daily"
#: F6: the days the own-order cancel rate of ``load_campaign_days`` is read on
CANCEL_RATE_DAYS = 90
STREAMS = ("product_card", "seller_live", "seller_video", "affiliate")
#: metrics read from traffic rows (their data must be fresh too, F2)
TRAFFIC_METRICS = ("views", "ctr", "ctor")
T = TypeVar("T")
MEASURABLE = ("ctr", "ctor", "views", "orders", "aov", "ads_gmv", "roas", "gmv")


def _fl(v: Decimal | None) -> float | None:
    return None if v is None else float(v)


@dataclass
class DayAgg:
    views: float = 0.0
    clicks: float = 0.0
    orders: float = 0.0
    gmv: float = 0.0
    spend: float = 0.0
    #: True = a row of the day states no cost: ``spend`` is the known part, ROAS is unknown (T5)
    spend_unknown: bool = False

    def value(self, metric: str) -> float | None:
        if metric == "ctr":
            return _fl(rr.ctr(self.clicks, self.views))
        if metric == "ctor":
            return _fl(rr.ctor(self.orders, self.clicks))
        if metric == "views":
            return self.views
        if metric == "orders":
            return self.orders
        if metric == "aov":
            return _fl(rr.aov(self.gmv, self.orders))
        if metric in ("ads_gmv", "gmv"):
            return self.gmv
        if metric == "roas":
            # registry roas_direct: the campaign day holds its own (direct) GMV
            return None if self.spend_unknown else _fl(rr.roas_direct(self.gmv, self.spend))
        return None


#: metrics read from the gold product rows: a day without a built gold row is left out of their
#: series (D672), never a 0
ORDER_METRICS = ("orders", "gmv")


class ItemDays(dict[str, dict[date, "DayAgg"]]):
    """:func:`load_item_days`' per product per day figures, plus ``order_days``: the days with a
    gold shop row with order data (the only days GMV / đơn are known on)."""

    def __init__(self, order_days: frozenset[date] = frozenset()) -> None:
        super().__init__()
        self.order_days = order_days


def series_of(
    days: Mapping[date, DayAgg],
    metric: str,
    first: date,
    last: date,
    *,
    order_days: frozenset[date] | None = None,
) -> dict[date, float]:
    """Daily values over ``[first, last]``; a day without a value is left out for rates and is
    0 for counts (a covered day with no traffic is a day with 0). ``order_days`` (the gold days,
    :class:`ItemDays`): GMV / đơn are known only on those days, any other day is left out."""
    out: dict[date, float] = {}
    d = first
    count = metric in ("views", "orders", "ads_gmv", "gmv")
    gated = order_days is not None and metric in ORDER_METRICS
    while d <= last:
        if gated and d not in (order_days or ()):
            d += timedelta(days=1)
            continue
        agg = days.get(d)
        v = None if agg is None else agg.value(metric)
        if v is not None:
            out[d] = v
        elif count:
            out[d] = 0.0
        d += timedelta(days=1)
    return out


async def load_item_days(
    session: AsyncSession, shop_id: uuid.UUID, first: date, last: date
) -> ItemDays:
    """Per product per day: views / clicks from the connector's item x source day rows; orders
    and GMV from the gold product rows (``stored.load_gold_days``): the kept paid lines
    (``line_orders`` / ``line_gmv``: paid, not a refund, a paid-then-cancelled order out, D672).
    A day without a gold shop row with order data has no orders / GMV (``order_days``)."""
    gold = await stored.load_gold_days(session, shop_id, first, last)
    out = ItemDays(gold.data_days)
    rows = await PlatformDailyMetricsRepo(session).window(
        shop_id,
        datasets=ITEM_DAILY,
        start=first,
        end=last,
        streams=STREAMS,
        order_types=["confirmed"],
        any_item=True,
    )
    for r in loaders.once_per_product_day(rows):  # F15: a product-day read twice counts once
        if r.item_id and r.segment == "all":
            a = out.setdefault(r.item_id, defaultdict(DayAgg))[r.day]
            a.views += float(r.impressions or 0)
            a.clicks += float(r.clicks or 0)
    for item, by_day in gold.products.items():
        if is_placeholder_item(item):
            continue  # an order line that matched no listing is no product to measure
        for d, p in by_day.items():
            a = out.setdefault(item, defaultdict(DayAgg))[d]
            a.gmv += float(p.line_gmv)
            a.orders += float(p.line_orders)
    return out


def campaign_days_of(
    rows: Iterable[Any], cancel_rate: Decimal | None
) -> dict[str, dict[date, DayAgg]]:
    """Per campaign per day (``ads_campaign_daily``), on the forecast's basis (owner #121): the
    campaign's OWN products -- direct orders × (1 − the shop's cancel rate) and direct GMV
    (Shopee's all-credited figures stay Tổng quan's) -- spend, impressions, clicks. One row per
    campaign-day: the placed-orders row when a day has both bases."""
    keep = 1.0 if cancel_rate is None else 1.0 - min(max(float(cancel_rate), 0.0), 1.0)
    chosen: dict[tuple[str, date], Any] = {}
    for r in campaign_days(rows):  # facts.ads_campaign_days owns the ``extra`` reads
        if r.segment == "all":
            continue
        key = (r.segment, r.day)
        if key not in chosen or r.order_type == loaders.PLACED:
            chosen[key] = r
    out: dict[str, dict[date, DayAgg]] = defaultdict(lambda: defaultdict(DayAgg))
    for (segment, day), r in chosen.items():
        a = out[segment][day]
        a.views += float(r.impressions or 0)
        a.clicks += float(r.clicks or 0)
        a.orders += float(r.direct_order or 0) * keep
        a.gmv += float(r.direct_gmv or 0)
        known = loaders.opt_decimal(r.cost)
        if known is None:
            a.spend_unknown = True  # absent cost: unknown, not a 0 spend
        else:
            a.spend += float(known)
    return out


async def load_campaign_days(
    session: AsyncSession, shop_id: uuid.UUID, first: date, last: date
) -> dict[str, dict[date, DayAgg]]:
    rows = await load_ads_campaign_days(PlatformDailyMetricsRepo(session), shop_id, first, last)
    # the shop's cancel rate of its recent days (a backfill may span more than a Window allows)
    recent = max(first, last - timedelta(days=CANCEL_RATE_DAYS - 1))
    cancel = await loaders.load_cancel_rate(session, shop_id, Window(recent, last))
    days = campaign_days_of(rows, cancel)
    return await reconcile_ad_spend(session, shop_id, days, first, last, ad_classes_of(rows))


def ad_classes_of(rows: Iterable[Any]) -> dict[tuple[str, date], str]:
    """(campaign segment, day) -> its ad class (``loaders.ad_type_class`` of the row's type); the
    same one row per campaign-day as :func:`campaign_days_of` (placed first)."""
    chosen: dict[tuple[str, date], Any] = {}
    for r in campaign_days(rows):
        if r.segment == "all":
            continue
        key = (r.segment, r.day)
        if key not in chosen or r.order_type == loaders.PLACED:
            chosen[key] = r
    return {k: loaders.ad_type_class(r.ad_type) for k, r in chosen.items()}


async def reconciled_spend(
    session: AsyncSession,
    shop_id: uuid.UUID,
    spend: Mapping[tuple[str, date], Decimal],
    classes: Mapping[tuple[str, date], str],
    first: date,
    last: date,
) -> dict[tuple[str, date], Decimal]:
    """Registry ``ads_spend``: the campaign-day spend scaled to the part of the dashboard's day
    total (``loaders.load_ad_days``) that belongs to its ad class (see ``campaign_ad_days``)."""
    resolved: dict[date, Any] = {}
    cursor = first
    while cursor <= last:  # a backfill may span more than a Window allows
        end = min(last, cursor + timedelta(days=MAX_WINDOW_DAYS - 1))
        resolved.update(await loaders.load_ad_days(session, shop_id, Window(cursor, end)))
        cursor = end + timedelta(days=1)
    totals = campaign_ad_days.class_totals_of(resolved, loaders.ad_type_class)
    campaigns = {k: (classes.get(k, loaders.ad_type_class(None)), v) for k, v in spend.items()}
    return campaign_ad_days.reconcile(campaigns, totals)


async def reconcile_ad_spend(
    session: AsyncSession,
    shop_id: uuid.UUID,
    days: dict[str, dict[date, DayAgg]],
    first: date,
    last: date,
    classes: Mapping[tuple[str, date], str] | None = None,
) -> dict[str, dict[date, DayAgg]]:
    """Registry ``ads_spend`` on the per-campaign days: the spend reconciled (``reconciled_spend``);
    a report class with no campaign puts its spend on ``UNATTRIBUTED``."""
    spend = {
        (key, day): Decimal(str(agg.spend)) for key, per in days.items() for day, agg in per.items()
    }
    got = await reconciled_spend(session, shop_id, spend, classes or {}, first, last)
    for (key, day), value in got.items():
        if key == campaign_ad_days.UNATTRIBUTED:
            days.setdefault(key, defaultdict(DayAgg))[day] = DayAgg(spend=float(value))
        else:
            days[key][day].spend = float(value)
    return days


async def _unknown_overview(
    session: AsyncSession, shop_id: uuid.UUID, first: date, last: date
) -> set[date]:
    """D712: the shop_overview days S5's marker distrusts (the gold writer's same function)."""
    return await read_days.untrusted_overview_days(
        session, shop_id=shop_id, platform="shopee", start=first, end=last
    )


async def load_shop_days(
    session: AsyncSession, shop_id: uuid.UUID, first: date, last: date
) -> dict[date, DayAgg]:
    """The shop's confirmed orders and Doanh số per day (Shopee's own daily overview). A day
    S5's marker distrusts (D712) is left out: no baseline or window reads it."""
    rows = await PlatformDailyMetricsRepo(session).window(
        shop_id, datasets=["shop_overview"], start=first, end=last, order_types=["confirmed"]
    )
    unknown = await _unknown_overview(session, shop_id, first, last)
    out: dict[date, DayAgg] = {}
    for r in rows:
        if r.stream == "total" and r.segment == "all" and r.day not in unknown:
            a = out.setdefault(r.day, DayAgg())
            a.orders = float(r.orders or 0)
            a.gmv = float(r.gmv or 0)
    return out


async def load_traffic_controls(
    session: AsyncSession, shop_id: uuid.UUID, first: date, last: date
) -> dict[str, dict[date, float]]:
    """Traffic series a voucher / price change should not move much: shop visitors (overview and
    traffic, all / app / pc) and the product cards' impressions. A reading of orders against
    them is orders per unit of traffic (a conversion), not seasonality."""
    repo = PlatformDailyMetricsRepo(session)
    out: dict[str, dict[date, float]] = defaultdict(dict)
    unknown = await _unknown_overview(session, shop_id, first, last)
    for r in await repo.window(
        shop_id, datasets=["shop_overview"], start=first, end=last, order_types=["confirmed"]
    ):
        if (
            r.stream == "total"
            and r.segment == "all"
            and r.visitors is not None
            and r.day not in unknown
        ):
            out["visitors_overview"][r.day] = float(r.visitors)
    for r in await repo.window(shop_id, datasets=["shop_traffic"], start=first, end=last):
        if r.stream == "total" and r.visitors is not None:
            out[f"visitors_{r.segment}"][r.day] = float(r.visitors)
    for r in await repo.window(
        shop_id, datasets=["traffic_overview"], start=first, end=last, order_types=["confirmed"]
    ):
        if r.stream == "product_card" and r.segment == "all" and r.impressions is not None:
            out["impressions_card"][r.day] = float(r.impressions)
    return dict(out)


# ------------------------------------------------------------------ cards at plan end


@dataclass
class LearningReport:
    cards_considered: int = 0
    readings: int = 0
    preliminary: int = 0
    skipped: dict[str, int] = field(default_factory=dict)
    observations_total: int = 0
    states: int = 0
    #: r4: the steps / items that failed and were rolled back alone (counts only)
    failures: isolation.Failures = field(default_factory=lambda: isolation.Failures())

    def skip(self, why: str) -> None:
        self.skipped[why] = self.skipped.get(why, 0) + 1

    def json(self) -> dict[str, Any]:
        return {
            "cards_considered": self.cards_considered,
            "readings": self.readings,
            "preliminary": self.preliminary,
            "skipped": self.skipped,
            "observations_total": self.observations_total,
            "calibration_rows": self.states,
            "failed": self.failures.total,
            "failed_steps": dict(self.failures.by_step),
        }


async def verified_time(
    session: AsyncSession, shop_id: uuid.UUID, card_id: uuid.UUID
) -> tuple[datetime | None, str]:
    """When the card's clock starts and why (:func:`verification.clocks`, the one rule)."""
    got = (await verification.clocks(session, shop_id, [card_id]))[card_id]
    return got.start, got.how


#: The first look at a running change, shown as "sơ bộ" until the plan ends (same shape as final).
PRELIMINARY_DAYS = 7


def _lift_range(card: Mapping[str, Any]) -> tuple[float, float]:
    """The predicted range of the card's metric the reading is judged against: the stored result
    band (one card, one number; the approval-time result when kept). A card whose result does
    not know its metric (ads metrics, not estimable) keeps the prediction's lift."""
    band = result_store.metric_band(
        result_store.measured_block(card), (card.get("metric") or {}).get("key") or ""
    )
    if band is not None:
        return band["p10"], band["p90"]
    lift = card["predicted"]["lift"]["lift"]
    return float(lift["p10"]), float(lift["p90"])


@dataclass
class CardReading:
    """One card's reading: the scored observation (None when it feeds no calibration) and what
    was read, for the change set's result."""

    observation: Observation | None = None
    reading: impact.Reading | None = None
    post_days: int | None = None
    skipped: str | None = None
    stacked: bool = False
    measurement: dict[str, Any] | None = None


#: L-5: traffic-present days a window needs on each side for a result to be clean
CLEAN_MIN_TRAFFIC_DAYS = 5


async def clean_reasons(
    session: AsyncSession,
    shop_id: uuid.UUID,
    treated_days: Mapping[date, DayAgg],
    *,
    t: date,
    days: int,
    pre: int,
    stacked: bool,
    partial: bool = False,
) -> list[str]:
    """Why a single result is NOT clean (empty = clean, may calibrate): another card / promotion
    on the same days (``stacked``: a card of the product, a shop-wide change, a bundle), a
    mega-sale day in either window (the shop's contract sale days), fewer than
    ``CLEAN_MIN_TRAFFIC_DAYS`` days with traffic in the before or the after window, or a cut
    measurement."""
    why: list[str] = []
    if partial:
        why.append("partial")
    if stacked:
        why.append("other_change")
    before = [t - timedelta(days=i) for i in range(pre, 0, -1)]
    after = [t + timedelta(days=i) for i in range(1, days + 1)]
    sale = await contract_excluded_days(session, shop_id, before[0], after[-1])
    if sale & {*before, *after}:
        why.append("sale_day")
    for name, window in (("before", before), ("after", after)):
        n = sum(
            1
            for d in window
            if d in treated_days and (treated_days[d].views or treated_days[d].clicks)
        )
        if n < CLEAN_MIN_TRAFFIC_DAYS:
            why.append(f"traffic_days_{name}")
    return why


async def _read_card(
    session: AsyncSession,
    shop_id: uuid.UUID,
    p: Any,
    card: dict[str, Any],
    today: date,
    report: LearningReport,
    *,
    plan_days: int | None,
    extra_bundle: bool = False,
    partial: bool = False,
    change_set: str | None = None,
) -> CardReading:
    """The preliminary (T+7) and final reading of one executed card.

    ``plan_days`` is the window (the change set's, P91 D-8; for a card from before change sets, its
    own measurement plan). ``partial``: the measurement was cut, the window is the days it ran;
    the reading is written but never calibrates. ``extra_bundle``: the card ran with a
    shop-wide change (``kèm thay đổi toàn shop``) -- read, flagged, not calibrated per kind."""
    report.cards_considered += 1
    metric = card["metric"]["key"]
    if card.get("change_kind") == ads_readback.KIND:  # read back from the ads data, not a DiD
        report.skip("ads_readback")
        return CardReading(skipped="ads_readback")
    if plan_days is None:
        report.skip("khong_ket_luan")
        return CardReading(skipped="khong_ket_luan")
    if metric not in MEASURABLE:
        report.skip("metric_not_measurable")
        return CardReading(skipped="metric_not_measurable")
    clock = (await verification.clocks(session, shop_id, [p.id]))[p.id]
    t_at, how = clock.start, clock.how
    if t_at is None:
        report.skip(how)
        return CardReading(skipped=how)
    t = clock.day or lifecycle.vn_day(t_at)  # L5: VN day 0, never before the period start
    if not partial:  # G12: the run days are the measurement days
        plan_days = verdict.run_days(card, plan_days) or plan_days
    final_due = today >= t + timedelta(days=plan_days + 1)
    prelim_due = (
        not partial
        and plan_days > PRELIMINARY_DAYS
        and today >= t + timedelta(days=PRELIMINARY_DAYS + 1)
    )
    if not final_due and not prelim_due:
        report.skip("plan_not_ended")
        return CardReading(skipped="plan_not_ended")
    span = plan_days if final_due else PRELIMINARY_DAYS
    first = t - timedelta(days=max(verdict.pre_days_for(plan_days), impact.PRE_DAYS + 1))
    last = t + timedelta(days=span)
    items = card["scope"]["product_ids"]
    campaign = metric in ("ads_gmv", "roas")
    source = ShopeeSeries(
        p.id, metric, list(items), card["scope"].get("campaign_key") if campaign else None
    )
    bundle = await source.load(session, shop_id, items, first, last)
    if not source.treated_days:
        report.skip("no_series")
        return CardReading(skipped="no_series")
    excluded = bundle.excluded
    stacked = extra_bundle or await stacked_with_other(
        session, shop_id, p.id, items, t, t + timedelta(days=plan_days)
    )

    async def write(
        event_type: str, reading: impact.Reading, days: int, meas: dict[str, Any] | None = None
    ) -> None:
        await store.write_event(
            session,
            shop_id,
            p.id,
            event_type=event_type,
            actor=ACTOR_SYSTEM,
            occurred_at=datetime.combine(t + timedelta(days=days), datetime.min.time()),
            dedup_key=await _impact_key(
                session, shop_id, event_type, p.id, t, days, reading.impact_pct
            ),
            code=p.code,
            family=card["family"],
            card=card,
            change_kind=card["change_kind"],
            subject=("item", items[0]) if items else ("shop", str(p.id)),
            payload={
                "method": "adr077_ratio_did",
                "confidence": reading.confidence,
                "reason": reading.reason,
                "impact_pct": reading.impact_pct,
                "se_rel": reading.se_rel,
                "controls": list(reading.controls),
                "clock": how,
                "bundle": bool(card.get("bundle")) or stacked,
                "post_days": days,
                "preliminary": event_type == EVENT_IMPACT_PRELIMINARY,
                "partial": partial,
                "change_set": change_set,
                "measurement": meas,
            },
        )

    if prelim_due:
        early = impact.read_effect(
            bundle.treated,
            bundle.controls,
            t,
            post_days=PRELIMINARY_DAYS,
            excluded=excluded,
        )
        await write(EVENT_IMPACT_PRELIMINARY, early, PRELIMINARY_DAYS)
        report.preliminary += 1
    if not final_due:
        return CardReading(reading=None, post_days=None, skipped="plan_not_ended", stacked=stacked)
    block = result_store.measured_block(card)
    pre = verdict.pre_days_for(plan_days)
    m = _measure(bundle, source, t, plan_days, today, metric, block, pre)
    reading = m.reading
    gmv_m: reader.Measurement | None = None
    if metric not in verdict.GMV_METRICS and not campaign:
        gmv_m = _measure(source.bundle_for("gmv"), source, t, plan_days, today, "gmv", block, pre)
    meas = verdict.payload(m, gmv_m, block=block, days=plan_days, t=t, partial=partial)
    if campaign:
        meas["ads_rows"] = verdict.campaign_rows(
            block,
            _day_means(
                source.treated_days, t - timedelta(days=pre), t - timedelta(days=1), excluded
            ),
            _day_means(
                source.treated_days, t + timedelta(days=1), t + timedelta(days=plan_days), excluded
            ),
            plan_days,
        )
    await write(EVENT_IMPACT_FINAL, reading, plan_days, meas)
    if partial:  # a cut measurement is shown ("đo được N ngày"), never calibrated
        meas["clean"] = False
        meas["clean_reasons"] = ["partial"]
        return CardReading(None, reading, plan_days, stacked=stacked, measurement=meas)
    if reading.impact_pct is None or reading.confidence == "suppressed":
        report.skip(f"reading_{reading.reason}")
        meas["clean"] = False
        meas["clean_reasons"] = [f"reading_{reading.reason}"]
        return CardReading(
            None, reading, plan_days, f"reading_{reading.reason}", stacked, measurement=meas
        )
    why = await clean_reasons(
        session, shop_id, source.treated_days, t=t, days=plan_days, pre=pre,
        stacked=stacked or bool(card.get("bundle")),
    )  # fmt: skip
    if not clock.learns:  # its read-back failed: shown once confirmed, never learned from
        why = ["read_back_failed", *why]
    meas["clean"] = not why
    meas["clean_reasons"] = why
    if why:  # L-3 / L-5: only a clean result calibrates; the reading is still shown
        report.skip(f"not_clean_{why[0]}")
        return CardReading(None, reading, plan_days, stacked=stacked, measurement=meas)
    lo, hi = _lift_range(card)
    obs = Observation(
        card["change_kind"],
        metric,
        lo,
        hi,
        reading.impact_pct,
        reading.se_rel,
        "card",
        bool(card.get("bundle")) or stacked,
        str(p.id),
        not reading.fallback,
        str(card.get("origin") or "engine"),
        tier=reading.confidence,
        fresh=m.fresh,
    )
    report.readings += 1
    if not meas["calibrates"]:
        report.skip(f"not_calibrating_{meas['calibration_skip']}")
    return CardReading(obs, reading, plan_days, stacked=stacked, measurement=meas)


async def _impact_key(
    session: AsyncSession,
    shop_id: uuid.UUID,
    event_type: str,
    card_id: uuid.UUID,
    t: date,
    days: int | None = None,
    impact: float | None = None,
) -> str:
    """One reading per card, kind, start day, window and figure. The first reading keeps the plain
    key; a reading from another start day (the card's start was confirmed after an older rule read
    it) gets ``:<start>``, and one over another window (a group read again over a longer window
    after a late confirmation, b1201d-fix1 D1) ``:<start>:<days>d``. A reading whose key is taken
    by another figure (the same start and window read again over restated days, verify-d2
    finding 2) gets ``:<impact>`` on top -- so it is written, and the same reading read again is
    deduplicated."""
    key = f"{event_type}:{card_id}"

    async def stored(k: str) -> Any:
        return (
            await session.execute(
                select(CardEvent.occurred_at, CardEvent.payload).where(
                    CardEvent.shop_id == shop_id, CardEvent.dedup_key == k
                )
            )
        ).first()

    old = await stored(key)
    if old is None:
        return key
    old_days = (old.payload or {}).get("post_days")
    same_window = days is None or old_days is None or old_days == days
    if verification.reading_day(old.occurred_at, old.payload) in (None, t):
        base = key if same_window else f"{key}:{t.isoformat()}:{days}d"
    else:
        base = f"{key}:{t.isoformat()}" if same_window else f"{key}:{t.isoformat()}:{days}d"
    taken = old if base == key else await stored(base)
    if taken is None or (taken.payload or {}).get("impact_pct") == impact:
        return base
    return f"{base}:{'none' if impact is None else f'{impact:.6f}'}"


async def read_cards(
    session: AsyncSession,
    shop_id: uuid.UUID,
    today: date,
    report: LearningReport,
    failures: isolation.Failures | None = None,
) -> list[Observation]:
    """Final readings of executed cards whose plan has ended -- the cards executed before change
    sets existed (they carry no ``change_set``); every other card is read with its change set
    (:func:`read_change_sets`). Each card in its own SAVEPOINT (r4)."""
    out: list[Observation] = []

    async def one(p: Any, card: dict[str, Any]) -> Observation | None:
        meta = await store.card_meta(session, shop_id, p.id)
        if meta.get("change_set"):
            return None
        got = await _read_card(
            session,
            shop_id,
            p,
            card,
            today,
            report,
            plan_days=meta.get("window_days") or card["measurement_plan"]["planned_days"],
        )
        return got.observation

    for p, card in await store.list_cards(session, shop_id, statuses=[STATUS_EXECUTED]):
        pid = p.id  # read before the savepoint: a rollback expires ``p``
        _, obs = await isolation.isolated(
            session, failures, "read_cards", partial(one, p, card), shop_id=shop_id, item=pid
        )
        if obs is not None:
            out.append(obs)
    return out


def _reading_json(reading: impact.Reading | None, post_days: int | None) -> dict[str, Any]:
    if reading is None:
        return {}
    return {
        "impact_pct": reading.impact_pct,
        "confidence": reading.confidence,
        "reason": reading.reason,
        "se_rel": reading.se_rel,
        "post_days": post_days,
    }


def _in_range(measured: float | None, lo: float | None, hi: float | None) -> bool | None:
    if measured is None or lo is None or hi is None:
        return None
    a, b = sorted((lo, hi))
    return a <= measured <= b


async def _set_cards(
    session: AsyncSession, shop_id: uuid.UUID, cs: ShopRecoChangeSet
) -> list[tuple[Any, dict[str, Any]]]:
    wanted = {str(i) for i in cs.card_ids or []}
    return [
        (p, card)
        for p, card in await store.list_cards(session, shop_id, statuses=[STATUS_EXECUTED])
        if str(p.id) in wanted
    ]


async def _set_clock(
    session: AsyncSession, shop_id: uuid.UUID, cards: list[tuple[Any, dict[str, Any]]]
) -> tuple[date | None, str, list[tuple[Any, dict[str, Any]]]]:
    """The set's confirmed cards and its clock: the day all of them are running (the latest of
    their starts). Unconfirmed cards are left out of the reading; ``None`` = none confirmed
    (the reason of the last one)."""
    clocks = await verification.clocks(session, shop_id, [p.id for p, _ in cards])
    ready: list[tuple[Any, dict[str, Any]]] = []
    days: list[date] = []
    how = verification.HOW_NOT_EXECUTED
    for p, card in cards:
        got = clocks[p.id]
        if got.day is None:
            if not ready:
                how = got.how
            continue
        ready.append((p, card))
        days.append(got.day)
        how = got.how
    return (max(days) if days else None), how, ready


async def read_change_sets(
    session: AsyncSession,
    shop_id: uuid.UUID,
    today: date,
    report: LearningReport,
    skip: set[uuid.UUID] | None = None,
    failures: isolation.Failures | None = None,
) -> list[Observation]:
    """Read every change set that is due (P91 D-7). Returns the observations to calibrate with:

    - a one-card set calibrates its change_kind exactly as a card does (clean), unless it ran with
      a shop-wide change (flagged, bundle);
    - a multi-card set calibrates the JOINT prediction (``change_kind`` ``joint``, metric ``gmv``,
      weight 1) and counts for each member's change_kind at ``MULTI_CARD_WEIGHT`` (0.25): the
      joint measured / predicted ratio is applied to each card's own predicted range;
    - a set cut by a later change ("đo được N ngày", at least 3 days) is read at the days it ran,
      shown, and never calibrates; "không kết luận" is not read at all.

    r4: each set in its own SAVEPOINT (its impact events and result together)."""
    out: list[Observation] = []
    for cs in await change_sets.sets_for(
        session, shop_id, status=[change_sets.SET_MEASURING, change_sets.SET_CUT]
    ):
        if skip and cs.id in skip:  # read as a group (:func:`read_groups`)
            continue
        set_id = cs.id  # read before the savepoint: a rollback expires ``cs``
        _, got = await isolation.isolated(
            session,
            failures,
            "read_change_sets",
            partial(_read_one_set, session, shop_id, cs, today, report),
            shop_id=shop_id,
            item=set_id,
        )
        out.extend(got or [])
    return out


async def _read_one_set(
    session: AsyncSession,
    shop_id: uuid.UUID,
    cs: ShopRecoChangeSet,
    today: date,
    report: LearningReport,
) -> list[Observation]:
    """One change set of :func:`read_change_sets`: its observations (none = not read)."""
    out: list[Observation] = []
    cut = cs.status == change_sets.SET_CUT
    if cut and (
        (cs.result or {}).get("state") != change_sets.STATE_KEPT or (cs.result or {}).get("read")
    ):
        return out
    cards = await _set_cards(session, shop_id, cs)
    if not cards:
        return out
    days = int(cs.cut_days or 0) if cut else cs.window_days
    if cut and days < config.CUT_MIN_DAYS:
        return out
    t, how, ready = await _set_clock(session, shop_id, cards)
    if t is None:
        report.skip(how)
        return out
    if cut:  # the days it ran are counted from the confirmed start
        days -= max((t - lifecycle.vn_day(cs.started_at)).days, 0)
        if days < config.CUT_MIN_DAYS:
            return out
    if len(ready) == 1:
        p, card = ready[0]
        # another change ran with it (a shop-wide one, or an unconfirmed card of the set)
        got = await _read_card(
            session, shop_id, p, card, today, report, plan_days=days,
            extra_bundle=cs.with_shop_wide or len(cards) > 1, partial=cut,
            change_set=str(cs.id),
        )  # fmt: skip
        if got.post_days is None or got.reading is None:
            return out
        lo, hi = _lift_range(card)
        cs.result = {
            **(cs.result or {}),
            "state": change_sets.STATE_KEPT if cut else change_sets.STATE_MEASURED,
            "label": change_sets.kept_label(days) if cut else f"Đo xong sau {days} ngày",
            "joint": False,
            "with_shop_wide": cs.with_shop_wide,
            "predicted_range": [lo, hi],
            "in_range": _in_range(got.reading.impact_pct, lo, hi),
            "read": True,
            "measurement": got.measurement,
            "clean": bool((got.measurement or {}).get("clean")),
            "clean_reasons": (got.measurement or {}).get("clean_reasons", []),
            **_reading_json(got.reading, got.post_days),
        }
        if not cut:
            cs.status = change_sets.SET_DONE
        if got.observation is not None:
            out.append(got.observation)
        return out
    obs = await _read_joint(
        session, shop_id, cs, ready, today, report, days=days, t=t, how=how, cut=cut
    )
    out.extend(obs)
    return out


async def read_groups(
    session: AsyncSession,
    shop_id: uuid.UUID,
    today: date,
    report: LearningReport,
    grouping: running.Grouping,
    failures: isolation.Failures | None = None,
) -> list[Observation]:
    """F7.6: read every group of overlapping change sets once its LAST window has ended -- one
    joint result for all members, copied to each set (``done``). A group result is not clean:
    it is shown, never calibrates (no observation). r4: each group in its own SAVEPOINT."""
    out: list[Observation] = []
    for g in grouping.multi:
        group_id = g.primary.id  # read before the savepoint: a rollback expires the sets
        _, got = await isolation.isolated(
            session,
            failures,
            "read_groups",
            partial(_read_one_group, session, shop_id, g, today, report),
            shop_id=shop_id,
            item=group_id,
        )
        out.extend(got or [])
    return out


#: a member's running figures, read over its own window: never replaced by the primary's
OWN_FIGURES = ("actual", "ads_actual")


def member_result(
    primary: Mapping[str, Any] | None, own: Mapping[str, Any] | None
) -> dict[str, Any]:
    """A closed group's result for one member: the group's reading and block (the primary's),
    with the member's own history (``reset_card_ids``) and its OWN running figures kept."""
    mine = own or {}
    base = {k: v for k, v in (primary or {}).items() if k not in OWN_FIGURES}
    kept = {k: v for k, v in mine.items() if k in ("reset_card_ids", *OWN_FIGURES)}
    return {**base, **kept}


async def _read_one_group(
    session: AsyncSession,
    shop_id: uuid.UUID,
    g: running.Group,
    today: date,
    report: LearningReport,
) -> list[Observation]:
    """One group of :func:`read_groups`."""
    cards: list[tuple[Any, dict[str, Any]]] = []
    for cs in g.sets:
        cards += await _set_cards(session, shop_id, cs)
    if not cards:
        return []
    last, how, cards = await _set_clock(session, shop_id, cards)
    if last is None:
        report.skip(how)
        return []
    if g.starts:
        t = g.start
    else:
        clocks = await verification.clocks(session, shop_id, [p.id for p, _ in cards])
        t = min(c.day for c in clocks.values() if c.day is not None)
    days = max((g.end_excl - t).days, 1)
    out = await _read_joint(
        session, shop_id, g.primary, cards, today, report,
        days=days, t=t, how=how, cut=False, group=True,
    )  # fmt: skip
    if g.primary.status == change_sets.SET_DONE:
        for cs in g.sets[1:]:
            cs.result = member_result(g.primary.result, cs.result)
            cs.status = change_sets.SET_DONE
            cs.updated_at = g.primary.updated_at
    return out


def _joint_rel_from_cards(
    cards: list[tuple[Any, dict[str, Any]]],
    treated_days: Mapping[date, DayAgg],
    first: date,
    t: date,
) -> dict[str, float]:
    """The joint prediction of a set that was not planned together (no plan aggregate): the
    cards' stored results (one card, one number), each Δ GMV per 30 days, P50s added and the range
    by the root sum of squares of the half-widths, over the scope's GMV per 30 days before."""
    pre = [treated_days[d].gmv for d in treated_days if first <= d < t]
    base = (sum(pre) / len(pre)) * config.DAYS_PER_MONTH if pre else 0.0
    if base <= 0:
        return {}
    bands: list[dict[str, float]] = []
    for _, c in cards:
        block = result_store.measured_block(c)
        own = (block or {}).get("own") or {}
        d = (own.get("delta") or {}).get("gmv")
        if not d or not own.get("days") or d.get("p50") is None:
            return {}
        k = config.DAYS_PER_MONTH / int(own["days"])
        bands.append({q: float(v) * k for q, v in d.items() if v is not None})
    mid = sum(b["p50"] for b in bands)
    out = {"p50": mid / base}
    for q, sign in (("p10", -1.0), ("p90", 1.0)):
        if any(q not in b for b in bands):
            continue
        width = math.sqrt(sum((b[q] - b["p50"]) ** 2 for b in bands))
        out[q] = (mid + sign * width) / base
    return out


async def _read_joint(
    session: AsyncSession,
    shop_id: uuid.UUID,
    cs: ShopRecoChangeSet,
    cards: list[tuple[Any, dict[str, Any]]],
    today: date,
    report: LearningReport,
    *,
    days: int,
    t: date,
    how: str,
    cut: bool,
    group: bool = False,
) -> list[Observation]:
    """The joint reading of a multi-card set or of a group (F7.6). Shown, never calibrated: a
    result with other changes on the same days is not clean (L-5), so no observation comes
    back (the list type stays for callers)."""
    report.cards_considered += len(cards)
    if today < t + timedelta(days=days + 1):
        report.skip("plan_not_ended")
        return []
    pre = verdict.pre_days_for(days)
    first, last = t - timedelta(days=max(pre, impact.PRE_DAYS + 1)), t + timedelta(days=days)
    pid = cs.product_id
    source = ShopeeSeries(
        cards[0][0].id, "gmv", [pid] if pid is not None else [],
        siblings=tuple(p.id for p, _ in cards[1:]),
    )  # fmt: skip
    bundle = await source.load(session, shop_id, [], first, last)
    treated_days = source.treated_days
    if not treated_days:
        report.skip("no_series")
        return []
    if pid is None:  # a shop-wide set: no product to hold out as a control
        bundle = replace(bundle, controls={})
    m = _measure(bundle, source, t, days, today, "gmv", None, pre)
    reading = m.reading
    own_rel = {} if group else (cs.predicted or {}).get("rel_gmv")
    rel = own_rel or _joint_rel_from_cards(cards, treated_days, first, t)
    lo, hi = rel.get("p10"), rel.get("p90")
    for p, card in cards:
        items = card["scope"]["product_ids"]
        await store.write_event(
            session,
            shop_id,
            p.id,
            event_type=EVENT_IMPACT_FINAL,
            actor=ACTOR_SYSTEM,
            occurred_at=datetime.combine(t + timedelta(days=days), datetime.min.time()),
            dedup_key=await _impact_key(
                session, shop_id, EVENT_IMPACT_FINAL, p.id, t, days, reading.impact_pct
            ),
            code=p.code,
            family=card["family"],
            card=card,
            change_kind=card["change_kind"],
            subject=("item", items[0]) if items else ("shop", str(p.id)),
            payload={
                "method": "adr077_ratio_did",
                "confidence": reading.confidence,
                "reason": reading.reason,
                "impact_pct": reading.impact_pct,
                "se_rel": reading.se_rel,
                "controls": list(reading.controls),
                "clock": how,
                "bundle": True,
                "post_days": days,
                "preliminary": False,
                "partial": cut,
                "change_set": str(cs.id),
                "joint": True,
            },
        )
    cs.result = {
        **(cs.result or {}),
        "state": change_sets.STATE_KEPT if cut else change_sets.STATE_MEASURED,
        "label": change_sets.kept_label(days) if cut else f"Đo xong sau {days} ngày",
        "joint": True,
        "clean": False,
        "clean_reasons": ["group" if group else "other_change"],
        "with_shop_wide": cs.with_shop_wide,
        "predicted_range": None if lo is None or hi is None else [lo, hi],
        "in_range": _in_range(reading.impact_pct, lo, hi),
        "read": True,
        "measurement": verdict.payload(m, None, block=None, days=days, t=t, partial=cut),
        **_reading_json(reading, days),
    }
    if not cut:
        cs.status = change_sets.SET_DONE
    report.readings += 1
    report.skip("not_clean_group" if group else "not_clean_other_change")
    return []


def _day_means(
    days: Mapping[date, DayAgg], first: date, last: date, excluded: frozenset[date]
) -> dict[str, float]:
    """Per-day mean spend / GMV / orders of a campaign over ``first..last`` (no days = {})."""
    used = [d for d in (first + timedelta(days=i) for i in range((last - first).days + 1))
            if d not in excluded and d in days]  # fmt: skip
    if not used:
        return {}
    return {
        "spend": sum(days[d].spend for d in used) / len(used),
        "gmv": sum(days[d].gmv for d in used) / len(used),
        "orders": sum(days[d].orders for d in used) / len(used),
    }


def _newest(parts: Iterable[Mapping[date, DayAgg]], traffic: bool = False) -> date | None:
    """The newest day any series has data for: orders / GMV / spend, or views / clicks."""
    return max(
        (
            d
            for part in parts
            for d, a in part.items()
            if (a.views or a.clicks if traffic else a.orders or a.gmv or a.spend)
        ),
        default=None,
    )


@dataclass
class ShopeeSeries:
    """Shopee's :class:`~juli_backend.services.card_measure.reader.SeriesSource`: the card's
    products' (or campaign's) daily series from the stored Shopee data (``load_item_days`` /
    ``load_campaign_days``), the other products / campaigns as controls, the days of the
    shop's other executed changes dropped, and the newest stored day for freshness."""

    card_id: uuid.UUID
    metric: str
    items: list[str]
    campaign_key: str | None = None
    siblings: tuple[uuid.UUID, ...] = ()
    #: after ``load``: the treated per-day figures and every product's / campaign's
    treated_days: Mapping[date, DayAgg] = field(default_factory=dict)
    data: Mapping[str, Mapping[date, DayAgg]] = field(default_factory=dict)
    _excluded: frozenset[date] = frozenset()
    #: the gold days of a product series (``ItemDays.order_days``); None for a campaign series
    _order_days: frozenset[date] | None = None
    _first: date | None = None
    _last: date | None = None

    platform = "shopee"

    @property
    def expected_lag_days(self) -> int:
        dataset = "traffic" if self.metric in TRAFFIC_METRICS else "orders"
        if self.metric in ("ads_gmv", "roas"):
            dataset = "ads"
        return forecast_base.EXPECTED_LAG_DAYS[("shopee", dataset)]

    async def load(
        self,
        session: AsyncSession,
        shop_id: uuid.UUID,
        subject_ids: Sequence[str],
        first: date,
        last: date,
        *,
        run_id: uuid.UUID | None = None,
    ) -> reader.SeriesBundle:
        self._first, self._last = first, last
        if self.metric in ("ads_gmv", "roas"):
            self.data = await load_campaign_days(session, shop_id, first, last)
            self.treated_days = self.data.get(self.campaign_key or "", {})
            self._order_days = None
        else:
            items = await load_item_days(session, shop_id, first, last)
            self.data, self._order_days = items, items.order_days
            self.treated_days = (
                _sum_days([self.data.get(i, {}) for i in self.items])
                if self.items
                else _sum_days(list(self.data.values()))
            )
        self._excluded = await executed_days_other(
            session, shop_id, run_id or self.card_id, first, last, self.siblings
        )
        return self.bundle_for(self.metric)

    def bundle_for(self, metric: str) -> reader.SeriesBundle:
        """The loaded data as ``metric``'s series (no further I/O)."""
        assert self._first is not None and self._last is not None
        first, last = self._first, self._last
        own = {self.campaign_key} if self.metric in ("ads_gmv", "roas") else set(self.items)
        controls = {
            k: series_of(v, metric, first, last, order_days=self._order_days)
            for k, v in self.data.items()
            if k not in own and k != campaign_ad_days.UNATTRIBUTED
        }
        newest = _newest([self.treated_days, *self.data.values()], metric in TRAFFIC_METRICS)
        return reader.SeriesBundle(
            series_of(self.treated_days, metric, first, last, order_days=self._order_days),
            controls,
            self._excluded,
            newest,
        )


def _measure(
    bundle: reader.SeriesBundle,
    source: ShopeeSeries,
    t: date,
    days: int,
    today: date,
    metric: str,
    block: Mapping[str, Any] | None,
    pre_days: int,
) -> reader.Measurement:
    """F10 through the shared reader (one model for both platforms)."""
    return reader.measure(
        bundle,
        t,
        days,
        today=today,
        expected_lag_days=source.expected_lag_days,
        platform=source.platform,
        metric=metric,
        pre_days=pre_days,
    )


def _sum_days(parts: Iterable[Mapping[date, DayAgg]]) -> dict[date, DayAgg]:
    out: dict[date, DayAgg] = defaultdict(DayAgg)
    for part in parts:
        for d, a in part.items():
            o = out[d]
            o.views += a.views
            o.clicks += a.clicks
            o.orders += a.orders
            o.gmv += a.gmv
            o.spend += a.spend
            o.spend_unknown = o.spend_unknown or a.spend_unknown
    return dict(out)


async def executed_days_other(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    first: date,
    last: date,
    siblings: Iterable[uuid.UUID] = (),
) -> frozenset[date]:
    """Days of OTHER executed changes inside the window (dropped from the comparison); the cards
    of the same change set (``siblings``) are the change being measured, not another one."""
    rows = (
        await session.execute(
            select(CardEvent.card_id, CardEvent.occurred_at).where(
                CardEvent.shop_id == shop_id,
                CardEvent.event_type == EVENT_VERIFIED,
                CardEvent.card_id.notin_([card_id, *siblings]),
            )
        )
    ).all()
    moments = [r.occurred_at.replace(tzinfo=None) for r in rows]
    # changes confirmed by a saved reading (no ``verified`` event)
    skip = {card_id, *siblings}
    saved = await _saved_cards(session, shop_id)
    for cid, got in (await verification.clocks(session, shop_id, saved - skip)).items():
        if got.how == verification.HOW_SAVED and got.start is not None:
            moments.append(got.start)
    return learning.executed_change_days([(m, 1) for m in moments], first, last)


async def _saved_cards(session: AsyncSession, shop_id: uuid.UUID) -> set[uuid.UUID]:
    """The shop's cards with a stored saved-reading search."""
    return set(
        await session.scalars(
            select(ActionCard.id).where(
                ActionCard.shop_id == shop_id,
                ActionCard.metadata_json.like(f'%"{verification.META_KEY}"%'),
            )
        )
    )


async def stacked_with_other(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    items: list[str],
    start: date,
    end: date,
) -> bool:
    """Another executed card changed one of these products inside [start - plan, end]: the two
    are one bundle to measure (ADR-121 d.4), neither belongs to a per-kind calibration."""
    if not items:
        return False
    for p, _ in await store.list_cards(session, shop_id, statuses=[STATUS_EXECUTED]):
        if p.id == card_id:
            continue
        meta = await store.card_meta(session, shop_id, p.id)
        if not set(items) & set(meta.get("locked_items", [])):
            continue
        when = meta.get("executed_at")
        if when is None:
            continue
        # either day counts: when it was recorded, and when it was confirmed
        days = [lifecycle.vn_day(datetime.fromisoformat(when))]
        confirmed = (await verification.clocks(session, shop_id, [p.id]))[p.id].day
        if confirmed is not None:
            days.append(confirmed)
        first = start - timedelta(days=int(meta.get("plan_days") or 14))
        if any(first <= day <= end for day in days):
            return True
    return False


#: the provenance a final event carries for ITS card (``store.provenance``): not copied over
_OWN_KEYS = frozenset({"code", "origin", "created_by"})


async def share_frozen_finals(session: AsyncSession, shop_id: uuid.UUID) -> int:
    """D423: a closed set read in full is frozen (``running.is_frozen``), so a member confirmed
    after the close is never read on its own; it takes the set's closed reading as its final
    (same start, window and figure), so every member shows one reading and none is left
    without. Idempotent (the reading's own key); returns the finals written."""
    sets = [
        cs
        for cs in await change_sets.sets_for(session, shop_id, status=[change_sets.SET_DONE])
        if running.is_frozen(cs) and len(cs.card_ids or []) > 1
    ]
    if not sets:
        return 0
    members = {uuid.UUID(str(c)) for cs in sets for c in cs.card_ids or []}
    rows = await session.scalars(
        select(CardEvent).where(
            CardEvent.shop_id == shop_id,
            CardEvent.event_type == EVENT_IMPACT_FINAL,
            CardEvent.card_id.in_(members),
        )
    )
    finals: dict[uuid.UUID, list[CardEvent]] = defaultdict(list)
    for e in rows:
        if e.card_id is not None:
            finals[e.card_id].append(e)
    cards = {p.id: (p, card) for p, card in await store.list_cards(
        session, shop_id, statuses=[STATUS_EXECUTED]
    )}  # fmt: skip
    clocks = await verification.clocks(session, shop_id, members)
    written = 0
    for cs in sets:
        ids = [uuid.UUID(str(c)) for c in cs.card_ids or []]
        read = [e for i in ids for e in finals.get(i, [])]
        if not read:
            continue
        closed = max(read, key=lambda e: e.occurred_at)
        start = verification.reading_day(closed.occurred_at, closed.payload)
        days = (closed.payload or {}).get("post_days")
        for i in ids:
            if finals.get(i) or i not in cards or clocks[i].day is None:
                continue
            p, card = cards[i]
            items = card["scope"]["product_ids"]
            impact_pct = (closed.payload or {}).get("impact_pct")
            written += await store.write_event(
                session,
                shop_id,
                i,
                event_type=EVENT_IMPACT_FINAL,
                actor=ACTOR_SYSTEM,
                occurred_at=closed.occurred_at,
                dedup_key=await _impact_key(
                    session, shop_id, EVENT_IMPACT_FINAL, i, start or closed.occurred_at.date(),
                    days if isinstance(days, int) else None, impact_pct,
                ),
                code=p.code,
                family=card["family"],
                card=card,
                change_kind=card["change_kind"],
                subject=("item", items[0]) if items else ("shop", str(p.id)),
                payload={
                    **{k: v for k, v in (closed.payload or {}).items() if k not in _OWN_KEYS},
                    "shared_from": str(closed.card_id),
                },
            )  # fmt: skip
    if written:
        await session.flush()
    return written


async def read_plan_totals(
    session: AsyncSession, shop_id: uuid.UUID, today: date, report: LearningReport
) -> int:
    """The plan's shop total (P91 D-7): once every change set of an executed plan is read, the
    shop's GMV effect over the plan's window is compared with the plan's predicted dGMV (the
    aggregate frozen on confirm). The result is added to the plan's aggregate as ``shop_result``;
    it calibrates nothing (the shop total is context for the joint reading)."""
    done = 0
    plans_ = (
        await session.scalars(
            select(ShopRecoPlan).where(
                ShopRecoPlan.shop_id == shop_id, ShopRecoPlan.status == PLAN_EXECUTED
            )
        )
    ).all()
    for plan_row in plans_:
        agg = dict(plan_row.aggregate or {})
        if not agg or "shop_result" in agg:
            continue
        sets = await change_sets.sets_for(session, shop_id, plan_id=plan_row.id)
        if not sets or any(cs.status == change_sets.SET_MEASURING for cs in sets):
            continue
        confirmed = await verification.set_starts(session, shop_id, sets)
        starts = [c.start for c in confirmed.values()]
        if any(day is None for day in starts):  # an unconfirmed change: no plan figure
            continue
        t = min(day for day in starts if day is not None)
        window = max(
            cs.window_days if cs.status != change_sets.SET_CUT else (cs.cut_days or 0)
            for cs in sets
        )
        if window < config.CUT_MIN_DAYS or today < t + timedelta(days=window + 1):
            continue
        first, last = t - timedelta(days=impact.PRE_DAYS + 1), t + timedelta(days=window)
        shop_days = await load_shop_days(session, shop_id, first, last)
        traffic = await load_traffic_controls(session, shop_id, first, last)
        reading = impact.read_effect(
            series_of(shop_days, "gmv", first, last), traffic, t, post_days=window
        )
        base = float((agg.get("today") or {}).get("gmv_30d") or 0)
        total = (agg.get("dgmv_month") or {}).get("total") or {}
        rel = {q: (None if not base or total.get(q) is None else total[q] / base) for q in total}
        agg["shop_result"] = {
            "post_days": window,
            "predicted_rel_gmv": rel,
            "in_range": _in_range(reading.impact_pct, rel.get("p10"), rel.get("p90")),
            "label": f"Đo xong sau {window} ngày",
            **_reading_json(reading, window),
        }
        plan_row.aggregate = agg
        await decisions.writer.mirror_plan(
            session,
            plan_row,
            list(
                await session.scalars(
                    select(ShopRecoPlanCard).where(ShopRecoPlanCard.plan_id == plan_row.id)
                )
            ),
        )
        done += 1
    return done


def _from_reset(ref: str, reset: set[str]) -> bool:
    """An observation's ref is the card id, ``cs:<set>`` or ``<set>:<card>``."""
    return bool(reset) and any(part in reset for part in str(ref).split(":"))


async def rebuild_outdated_isolated(
    session: AsyncSession, shop_id: uuid.UUID, failures: isolation.Failures | None
) -> int:
    """F7.10 at the learning job's call site: the stored days an older rule built are rebuilt in
    one SAVEPOINT; when that fails it is logged (type / step / frames) and each day is retried in
    its own SAVEPOINT, so one bad day never holds back the rest (r4: Jan-Feb stayed v4/v5)."""
    with loaders.fee_learning_scope():  # EG-8a: the stamp check and the rebuilds learn once
        return await _rebuild_outdated_isolated(session, shop_id, failures)


async def _rebuild_outdated_isolated(
    session: AsyncSession, shop_id: uuid.UUID, failures: isolation.Failures | None
) -> int:
    days = (await materialize.outdated_days(session, shop_id))[-materialize.OUTDATED_DAYS_PER_RUN :]
    if not days:
        return 0
    data_version.bump_after_commit(session, shop_id)
    ok, n = await isolation.isolated(
        session,
        failures,
        "rebuild_outdated",
        partial(materialize.rebuild_days, session, shop_id, days),
        shop_id=shop_id,
        item=f"{len(days)}_days",
    )
    if ok:
        return n or 0
    done = 0
    for day in days:
        ok, n = await isolation.isolated(
            session,
            failures,
            "rebuild_outdated_day",
            partial(materialize.rebuild_days, session, shop_id, [day]),
            shop_id=shop_id,
            item=day.isoformat(),
        )
        done += n or 0
    return done


async def unlearnable(session: AsyncSession, shop_id: uuid.UUID) -> tuple[set[str], set[str]]:
    """``(never, outdated)`` observation refs. ``never``: executed cards that are unconfirmed or
    whose read-back failed -- nothing they produced is learned from. ``outdated``: cards whose
    stored readings were all read from another day than their start (an older rule): what was
    stored from them goes, a new reading may teach again. Both include the change sets holding
    such a card (an older release's joint refs name the set)."""
    ids = [p.id for p, _ in await store.list_cards(session, shop_id, statuses=[STATUS_EXECUTED])]
    clocks = await verification.clocks(session, shop_id, ids)
    rows = await session.execute(
        select(CardEvent.card_id, CardEvent.occurred_at, CardEvent.payload).where(
            CardEvent.shop_id == shop_id,
            CardEvent.event_type == EVENT_IMPACT_FINAL,
            CardEvent.card_id.in_(ids),
        )
    )
    read: dict[uuid.UUID, set[date | None]] = defaultdict(set)
    for r in rows:
        read[r.card_id].add(verification.reading_day(r.occurred_at, r.payload))
    never = {str(i) for i, c in clocks.items() if c.day is None or not c.learns}
    outdated = {
        str(i) for i, days in read.items() if None not in days and clocks[i].day not in days
    }
    sets = await change_sets.sets_for(session, shop_id)

    def with_sets(cards: set[str]) -> set[str]:
        return cards | {str(cs.id) for cs in sets if cards & {str(c) for c in cs.card_ids or []}}

    return with_sets(never), with_sets(outdated)


async def run_learning(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    now: datetime,
    include_natural: bool = True,
    checkpoint: Callable[[], Awaitable[None]] | None = None,
) -> LearningReport:
    """Score every finished plan, pool with the stored natural experiments, recompute the
    shop's calibration (per change_kind and metric; bundles excluded) and coverage.

    r4: every step and every item (card / change set / group / running Thực tế target) runs in
    its own SAVEPOINT (:mod:`.isolation`): a failure is rolled back alone, counted in
    ``report.failures`` and logged with type / step / frames, and the rest goes on. The daily job
    passes ``checkpoint`` (commit + re-apply the shop scope): it runs right after the running
    Thực tế, so the measured actuals are durable whatever a later step does."""
    report = LearningReport()
    failures = report.failures
    today = lifecycle.vn_day(now)  # L5

    async def step(name: str, run: Callable[[], Awaitable[T]]) -> T | None:
        return (await isolation.isolated(session, failures, name, run, shop_id=shop_id))[1]

    await rebuild_outdated_isolated(session, shop_id, failures)
    # results frozen before the verdict fix (owner #291) take the whole campaign spend: automatic,
    # idempotent, a few cards per run
    await step("rebase_frozen_results", partial(result_store.rebase_frozen, session, shop_id))
    # imports and failed read-backs: the first saved reading that shows the new setting
    await step(
        "confirm_saved_readings",
        partial(verification.confirm_saved_readings, session, shop_id, failures),
    )
    # judged before this run reads: what is stored from a reading of another start day goes
    barred = await step("unlearnable", partial(unlearnable, session, shop_id))
    outdated = set() if barred is None else barred[1]
    card_obs = await read_cards(session, shop_id, today, report, failures)
    # F7.6: overlapping sets (and the sets an older release cut) are one group, read together
    grouping = await step("regroup", partial(running.regroup, session, shop_id, now))
    if grouping is None:  # the regroup's writes failed: group the same sets without them
        rows = await change_sets.sets_for(
            session, shop_id, status=[change_sets.SET_MEASURING, change_sets.SET_CUT]
        )
        confirmed = await verification.set_starts(session, shop_id, rows)
        starts = {i: c.start for i, c in confirmed.items() if c.start is not None}
        grouping = running.Grouping(running.group_sets(rows, starts))
    await running.refresh_actuals(session, shop_id, now, grouping, failures)  # F7.5: Thực tế
    # closed sets: read again once per rows_version over their own window (isolated per set)
    await step(
        "reread_closed_actuals", partial(running.reread_closed, session, shop_id, now, failures)
    )
    # D423: a member confirmed after its frozen set closed takes the set's closed reading
    await step("share_frozen_finals", partial(share_frozen_finals, session, shop_id))
    if checkpoint is not None:
        await checkpoint()
        await isolation.reload_expired(session)
    card_obs += await read_change_sets(
        session, shop_id, today, report, skip=grouping.grouped_ids, failures=failures
    )
    card_obs += await read_groups(session, shop_id, today, report, grouping, failures)
    await step("read_plan_totals", partial(read_plan_totals, session, shop_id, today, report))
    # P99b: new-campaign read-back
    await step("ads_readback", partial(ads_readback.refresh_shop, session, shop_id, today))
    old = await store.load_observations(session, shop_id)
    natural = [o for o in old if o.source == "natural"] if include_natural else []
    prior_cards = {o.ref: o for o in old if o.source == "card" and not _from_reset(o.ref, outdated)}
    merged = {**prior_cards, **{o.ref: o for o in card_obs}}
    # a card the owner's board reset withdrew never calibrates (the shop's rows feed the pool)
    reset = await store.reset_card_ids(session, shop_id)
    # nor one an unconfirmed or failed card produced (stored by an older rule). When that check
    # fails nothing is saved: the stored calibration stays as it was
    after = await step("unlearnable", partial(unlearnable, session, shop_id))
    if barred is None or after is None:
        await step("requeue_shop", partial(product_queue.requeue_shop, session, shop_id, now))
        return report
    reset |= after[0]
    all_obs = [*natural, *(o for o in merged.values() if not _from_reset(o.ref, reset))]
    states = learning.calibrate_all(all_obs)
    # a (kind, metric) whose last observation was just dropped is saved empty, not left as it was
    kept = {o.ref for o in all_obs}
    for o in old:
        if o.source == "card" and o.ref not in kept:
            key = (o.change_kind, o.metric)
            states.setdefault(key, learning.CalibrationState(*key))
    report.observations_total = len(all_obs)
    saved = await step(
        "save_calibrations",
        partial(store.save_calibrations, session, shop_id, states, all_obs, now=now),
    )
    report.states = saved or 0
    # a read-back or reading may close a card
    await step("requeue_shop", partial(product_queue.requeue_shop, session, shop_id, now))
    return report


# ----------------------------------------------------------- natural-experiment backfill


#: A voucher whose minimum spend was never read is its own bucket, outside both voucher types.
VOUCHER_UNKNOWN_MINIMUM = "voucher_unknown_minimum"
NOT_ENOUGH_DATA = "chua_du_du_lieu"


def voucher_kind_of(min_spend: object) -> tuple[str, str] | None:
    """``(kind, metric)`` of a read voucher from its minimum spend: a minimum above 0 is a
    ``min_spend_voucher`` (AOV), an explicit 0 a ``review_voucher`` (CTOR); a missing or unreadable
    minimum is None = chưa đủ dữ liệu (never 0)."""
    if not isinstance(min_spend, int | float | str | Decimal) or isinstance(min_spend, bool):
        return None
    try:
        value = float(min_spend)
    except ValueError:
        return None
    return ("min_spend_voucher", "aov") if value > 0 else ("review_voucher", "ctor")


@dataclass
class BackfillReport:
    candidates: dict[str, int] = field(default_factory=dict)
    usable: dict[str, int] = field(default_factory=dict)
    skipped: dict[str, dict[str, int]] = field(default_factory=dict)
    in_range: dict[str, int] = field(default_factory=dict)
    #: read without a control series: kept, shown, but not used for calibration or coverage
    uncontrolled: dict[str, int] = field(default_factory=dict)

    def bump(self, table: dict[str, int], kind: str) -> None:
        table[kind] = table.get(kind, 0) + 1

    def skip(self, kind: str, why: str) -> None:
        d = self.skipped.setdefault(kind, {})
        d[why] = d.get(why, 0) + 1

    def json(self) -> dict[str, Any]:
        kinds = sorted({*self.candidates, *self.usable})
        return {
            k: {
                "candidates": self.candidates.get(k, 0),
                "usable": self.usable.get(k, 0),
                "uncontrolled": self.uncontrolled.get(k, 0),
                "skipped": self.skipped.get(k, {}),
                "in_range": self.in_range.get(k, 0),
                "coverage": None
                if not self.usable.get(k)
                else round(self.in_range.get(k, 0) / self.usable[k], 3),
            }
            for k in kinds
        }


def natural_prior(kind: str, magnitude_pct: float | None) -> tuple[float, float]:
    """The range the model would have predicted for this change (bucket 'unknown')."""
    s = KINDS[kind]
    return prior_range(s, magnitude_pct, "unknown")


def score_natural(
    kind: str,
    metric: str,
    series: Mapping[date, float],
    controls: Mapping[str, Mapping[date, float]],
    t: date,
    magnitude_pct: float | None,
    ref: str,
    report: BackfillReport,
    *,
    post_days: int = 14,
    excluded: frozenset[date] = frozenset(),
    floor: float = 0.0,
) -> Observation | None:
    report.bump(report.candidates, kind)
    reading = impact.read_effect(
        series, controls, t, post_days=post_days, excluded=excluded, volume_floor_per_day=floor
    )
    if reading.impact_pct is None or reading.confidence == "suppressed":
        report.skip(kind, reading.reason or "suppressed")
        return None
    lo, hi = natural_prior(kind, magnitude_pct)
    if lo == hi == 0.0:
        report.skip(kind, "no_prediction")
        return None
    obs = Observation(
        kind,
        metric,
        lo,
        hi,
        reading.impact_pct,
        reading.se_rel,
        "natural",
        False,
        ref,
        not reading.fallback,
        tier=reading.confidence,
    )
    if obs.controlled:
        report.bump(report.usable, kind)
        if obs.in_range:
            report.bump(report.in_range, kind)
    else:
        report.bump(report.uncontrolled, kind)
    return obs


async def backfill_natural(
    session: AsyncSession, shop_id: uuid.UUID, *, now: datetime
) -> tuple[BackfillReport, list[Observation]]:
    """Score the shop's own past ad changes (ROAS target / budget) and vouchers once, as
    natural experiments, to seed its calibration. Reports counts and coverage only."""
    report = BackfillReport()
    obs: list[Observation] = []
    today = lifecycle.vn_day(now)  # L5
    first_all = today - timedelta(days=400)
    camp = await load_campaign_days(session, shop_id, first_all, today)
    settings = await PlatformDailyMetricsRepo(session).window(
        shop_id, datasets=[ADS_DAILY], start=first_all, end=today, any_item=True
    )
    by_seg: dict[str, list[Any]] = defaultdict(list)
    for r in sorted(settings, key=lambda r: (r.segment, r.day)):
        if r.segment != "all":
            by_seg[r.segment].append(r)
    # ROAS target changes: the target series of the campaign day by day
    for seg, rows in by_seg.items():
        prev = None
        for r in rows:
            cur = (r.extra or {}).get("roi_two_target")
            if cur is None:
                continue
            if prev is not None and float(cur) != float(prev):
                mag = (float(cur) - float(prev)) / float(prev) * 100 if float(prev) else None
                first, last = r.day - timedelta(days=16), r.day + timedelta(days=15)
                series = series_of(camp[seg], "roas", first, last)
                ctrl = {
                    k: series_of(v, "roas", first, last)
                    for k, v in camp.items()
                    if k not in (seg, campaign_ad_days.UNATTRIBUTED)
                }
                o = score_natural(
                    "ads_roas_target",
                    "roas",
                    series,
                    ctrl,
                    r.day,
                    mag,
                    f"roas:{seg}:{r.day}",
                    report,
                )
                if o:
                    obs.append(o)
            prev = cur
    # budget changes: the ads change log (budget_from -> budget_to by a user)
    logs = (
        await session.scalars(
            select(AdsChangeLog).where(
                AdsChangeLog.shop_id == shop_id,
                AdsChangeLog.budget_from.is_not(None),
                AdsChangeLog.budget_to.is_not(None),
            )
        )
    ).all()
    from juli_backend.services.ingest.mapping import campaign_segment

    for lg in logs:
        if not lg.budget_from or lg.budget_from == lg.budget_to or lg.item_id:
            continue
        report.bump(report.candidates, "ads_budget")
        if lg.actor_kind != "user":
            report.skip("ads_budget", "shopee_optimiser_not_a_seller_change")
            continue
        seg = campaign_segment(lg.campaign_id)
        if seg not in camp:
            report.skip("ads_budget", "no_campaign_series")
            continue
        d = lg.occurred_at.date()
        assert lg.budget_to is not None and lg.budget_from is not None
        mag = float((lg.budget_to - lg.budget_from) / lg.budget_from * 100)
        first, last = d - timedelta(days=16), d + timedelta(days=15)
        series = series_of(camp[seg], "ads_gmv", first, last)
        ctrl = {
            k: series_of(v, "ads_gmv", first, last)
            for k, v in camp.items()
            if k not in (seg, campaign_ad_days.UNATTRIBUTED)
        }
        o = score_natural(
            "ads_budget", "ads_gmv", series, ctrl, d, mag, f"budget:{lg.campaign_id}:{d}", report
        )
        report.candidates["ads_budget"] -= 1  # score_natural counted it again
        if o:
            obs.append(o)
    # vouchers: the shop's own daily orders before and after each voucher's start (no controls;
    # traffic is not held fixed, so the reading is a proxy and the card says so)
    shop_days = await load_shop_days(session, shop_id, first_all, today)
    traffic = await load_traffic_controls(session, shop_id, first_all, today)
    prom = await PlatformPromotionsRepo(session).overlapping(
        shop_id, promo_types=["voucher"], start=first_all, end=today, order_types=["confirmed"]
    )
    seen: set[tuple[str, date]] = set()
    for p in prom:
        if p.starts_at is None:
            continue
        key = (p.program_name, p.starts_at.date())
        if key in seen:
            continue
        seen.add(key)
        extra = p.extra or {}
        d = p.starts_at.date()
        classed = voucher_kind_of(extra.get("min_spend"))
        if (
            classed is None
        ):  # the minimum was never read: "chưa đủ dữ liệu", never "không tối thiểu"
            report.bump(report.candidates, VOUCHER_UNKNOWN_MINIMUM)
            report.skip(VOUCHER_UNKNOWN_MINIMUM, NOT_ENOUGH_DATA)
            continue
        kind, metric = classed
        if extra.get("created_by_shopee"):
            report.bump(report.candidates, kind)
            report.skip(kind, "created_by_shopee_not_a_seller_change")
            continue
        if not any(first_all <= x <= today for x in (d,)) or d - timedelta(days=15) < first_all:
            report.bump(report.candidates, kind)
            report.skip(kind, "before_the_data_starts")
            continue
        post = 14
        if p.ends_at is not None:
            post = min(post, (p.ends_at.date() - d).days)
            if post < 7:
                report.bump(report.candidates, kind)
                report.skip(kind, "ran_less_than_a_week")
                continue
        lo_day, hi_day = d - timedelta(days=16), d + timedelta(days=post + 1)
        series = series_of(shop_days, "aov" if metric == "aov" else "orders", lo_day, hi_day)
        controls = {
            k: {day: v for day, v in c.items() if lo_day <= day <= hi_day}
            for k, c in traffic.items()
        }
        o = score_natural(
            kind,
            metric,
            series,
            controls,
            d,
            None,
            f"voucher:{d}",
            report,
            post_days=post,
            floor=1.0,
        )
        if o:
            obs.append(o)
    return report, obs


async def apply_backfill(
    session: AsyncSession, shop_id: uuid.UUID, *, now: datetime
) -> BackfillReport:
    """Run the backfill and merge its observations into the calibration (idempotent)."""
    report, new = await backfill_natural(session, shop_id, now=now)
    old = await store.load_observations(session, shop_id)
    kept = [o for o in old if o.source != "natural"]
    all_obs = [*kept, *new]
    states = learning.calibrate_all(all_obs)
    await store.save_calibrations(session, shop_id, states, all_obs, now=now)
    return report


__all__ = ["Decimal", "factor_from", "spec", "config"]
