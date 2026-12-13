"""F7.5 / F7.6: the running Thực tế of executed cards and the groups of overlapping change sets.

**Thực tế (F7.5).** For a change set (or a group of them) started on ``start`` with a window of
``N`` days, the daily job reads the stored daily rows (``product_metrics_daily`` for a product set,
``shop_metrics_daily`` for a shop-wide one) for the ``k`` days measured so far (``k <= N``: the
start day up to the newest day with data) and compares them with the ``k`` days just before the
start ("hiện tại"). Five metrics: profit (after ads: a product's stored profit already carries
its ad cost, decision #39, as a shop's does), gmv, orders, aov, margin_pct (÷ doanh thu thực,
P9). Nothing
is estimated: the figures are the stored days' sums. At ``k == N`` the profit Δ is judged against
the forecast band (Trong / Vượt / Dưới khoảng, G16).

**Start (owner 2026-12-01).** A set is measured from the day all its CONFIRMED cards are
running (``verification``: the Connector's confirming reading, else "Đã làm" for a kind without
a read-back), never from an unconfirmed card's date; a set with no confirmed card has no figure,
and a figure or finished reading an older rule read from another day is withdrawn
(:func:`_withdraw_stale`) and measured again.

**Groups (F7.6).** A change that starts while another set of the same product (or both shop-wide)
is measuring joins it: the sets are ONE group, measured over the first start to the last end,
members listed. Groups are derived from the sets themselves (same scope and product, windows
overlapping, or a ``cut_by_change_set`` link), so a set that an older release cut is read as a
group again by the daily job (:func:`regroup`), with no manual step. A group result is never
``clean`` (it feeds no calibration).
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import partial
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.shop_proposals import STATUS_EXECUTED, ShopProposal
from juli_backend.models.shopee_metrics import ShopeeProductMetricsDaily, ShopeeShopMetricsDaily
from juli_backend.models.shopee_plans import (
    SET_CUT,
    SET_DONE,
    SET_MEASURING,
    ShopRecoChangeSet,
)
from juli_backend.services.metrics.compute import ratio_value
from juli_backend.services.shop_proposals import lifecycle
from juli_backend.services.shopee_analytics import materialize, stored
from juli_backend.services.shopee_analytics.stored import ORDER_TYPE
from juli_backend.services.shopee_profit import registry_ratios as rr
from juli_backend.services.shopee_recommendations import (
    change_sets,
    isolation,
    result_store,
    store,
    verification,
)
from juli_backend.services.shopee_recommendations.config import REREAD_PER_RUN

METRICS = ("profit", "gmv", "orders", "aov", "margin_pct")
VERDICT_IN = "trong_khoang"
VERDICT_ABOVE = "vuot_khoang"
VERDICT_BELOW = "duoi_khoang"
VERDICT_VI = {
    VERDICT_IN: "Trong khoảng",
    VERDICT_ABOVE: "Vượt khoảng",
    VERDICT_BELOW: "Dưới khoảng",
}
LABEL_RUNNING = "Đang đo"


@dataclass
class Day:
    gmv: float = 0.0
    orders: float = 0.0
    #: profit after ads; ``None`` = the day's profit is unknown (a cost is missing)
    profit: float | None = None
    #: P9 (#44): doanh thu thực of the day (the margin's denominator); ``None`` = unknown
    net: float | None = None


@dataclass
class Group:
    """Sets of one scope / product measured together (``sets`` is ordered by start)."""

    sets: list[ShopRecoChangeSet]
    #: set id -> its confirmed start; empty = the sets' own ``started_at``
    starts: Mapping[uuid.UUID, date] = field(default_factory=dict)

    @property
    def primary(self) -> ShopRecoChangeSet:
        return self.sets[0]

    def start_of(self, cs: ShopRecoChangeSet) -> date:
        return self.starts.get(cs.id) or lifecycle.vn_day(cs.started_at)

    @property
    def start(self) -> date:
        return min(self.start_of(s) for s in self.sets)

    @property
    def end_excl(self) -> date:
        """The day after the last measured day (the latest member window's end)."""
        return max(self.start_of(s) + timedelta(days=s.window_days) for s in self.sets)

    @property
    def days(self) -> int:
        return (self.end_excl - self.start).days

    @property
    def id(self) -> str:
        return str(self.primary.id)


# ----------------------------------------------------------------------------- grouping (pure)


def _is_candidate(cs: ShopRecoChangeSet) -> bool:
    """A set that can be part of a group: it still holds cards (a reset / reverted set is
    history), and it is running or was cut by a later change (the old release's cut)."""
    if not cs.card_ids:
        return False
    if cs.status == SET_MEASURING:
        return True
    return cs.status == SET_CUT and bool((cs.result or {}).get("cut_by_change_set"))


def group_sets(
    sets: Sequence[ShopRecoChangeSet], starts: Mapping[uuid.UUID, date] | None = None
) -> list[Group]:
    """Group the running / cut-by-overlap sets: same scope and product, the next set starting
    before the group's last day is over, or linked by ``cut_by_change_set``. Pure.

    ``starts``: each set's confirmed start; a set without one is in no group. ``None``: the
    sets' own ``started_at``."""
    by_key: dict[tuple[str, str | None], list[ShopRecoChangeSet]] = {}
    for cs in sets:
        if _is_candidate(cs) and (starts is None or cs.id in starts):
            by_key.setdefault((cs.scope, cs.product_id), []).append(cs)
    known = dict(starts or {})
    out: list[Group] = []
    for rows in by_key.values():
        rows.sort(key=lambda c: (known.get(c.id) or c.started_at.date(), c.started_at, str(c.id)))
        current: list[ShopRecoChangeSet] = []
        end: date | None = None
        for cs in rows:
            s = known.get(cs.id) or lifecycle.vn_day(cs.started_at)
            linked = any(
                str((c.result or {}).get("cut_by_change_set")) == str(cs.id)
                or str((cs.result or {}).get("cut_by_change_set")) == str(c.id)
                for c in current
            )
            if current and end is not None and (s < end or linked):
                current.append(cs)
                end = max(end, s + timedelta(days=cs.window_days))
            else:
                if current:
                    out.append(Group(current, known))
                current = [cs]
                end = s + timedelta(days=cs.window_days)
        if current:
            out.append(Group(current, known))
    return out


# ------------------------------------------------------------------------------ the figures


def totals(days: Mapping[date, Day], keys: Sequence[date]) -> dict[str, float | None]:
    """The five metrics over ``keys`` (days missing from ``days`` count as 0 sales)."""
    gmv = sum(days[d].gmv for d in keys if d in days)
    orders = sum(days[d].orders for d in keys if d in days)
    known = [days[d].profit for d in keys if d in days and days[d].profit is not None]
    unknown = any(d in days and days[d].profit is None for d in keys)
    profit = None if unknown or not known else float(sum(v for v in known if v is not None))
    nets = [days[d].net for d in keys if d in days]
    net = None if not nets or any(v is None for v in nets) else sum(v or 0.0 for v in nets)
    return {
        "profit": profit,
        "gmv": gmv,
        "orders": orders,
        "aov": _f(rr.aov(gmv, orders)),
        # P9 (#44): registry ``margin`` = lợi nhuận (after ads) ÷ doanh thu thực, in points as the
        # dashboard rounds them (never ÷ GMV); unknown profit or net <= 0 is None
        "margin_pct": rr.margin_points(profit, net, metric="margin"),
    }


def _delta(now: float | None, before: float | None) -> tuple[float | None, float | None]:
    if now is None or before is None:
        return None, None
    d = now - before
    return d, (d / abs(before) * 100 if before else None)


def profit_band(
    cards: Sequence[Mapping[str, Any]], days: int, hien_tai: float | None
) -> tuple[float, float] | None:
    """The Δ lợi nhuận band (P10, P90) over ``days`` the cards were approved with, summed:
    the stored result's band; else ``forecast.metrics.profit`` (low / high around its own
    ``hien_tai``). ``None`` when any card has neither."""
    lo = hi = 0.0
    for card in cards:
        got = result_store.profit_band(result_store.measured_block(card), days)
        a, b = got.get("p10"), got.get("p90")
        if a is None or b is None:
            m = ((card.get("forecast") or {}).get("metrics") or {}).get("profit") or {}
            base = m.get("hien_tai")
            if m.get("low") is None or m.get("high") is None or base is None:
                return None
            a, b = float(m["low"]) - float(base), float(m["high"]) - float(base)
        lo += float(a)
        hi += float(b)
    return (min(lo, hi), max(lo, hi))


def verdict_of(delta: float | None, band: tuple[float, float] | None) -> dict[str, Any] | None:
    if delta is None or band is None:
        return None
    key = VERDICT_ABOVE if delta > band[1] else VERDICT_BELOW if delta < band[0] else VERDICT_IN
    return {"key": key, "label": VERDICT_VI[key], "band": [band[0], band[1]]}


def build_actual(
    days: Mapping[date, Day],
    data_days: frozenset[date],
    *,
    start: date,
    n: int,
    band: tuple[float, float] | None = None,
) -> dict[str, Any] | None:
    """Running Thực tế vs hiện tại. Pure. ``data_days``: the days with stored order data; ``None``
    when none of the window's days has data yet. ``k`` = measured days so far."""
    measured = [d for d in (start + timedelta(days=i) for i in range(n)) if d in data_days]
    k = len(measured)
    if k == 0:
        return None
    before = [start - timedelta(days=i) for i in range(k, 0, -1)]
    now_t, base_t = totals(days, measured), totals(days, before)
    metrics: dict[str, dict[str, Any]] = {}
    for key in METRICS:
        d, pct = _delta(now_t[key], base_t[key])
        metrics[key] = {
            "thuc_te": now_t[key],
            "hien_tai": base_t[key],
            "delta": d,
            "delta_pct": pct,
            "days_measured": k,
            "days": n,
        }
    final = k >= n
    verdict = verdict_of(metrics["profit"]["delta"], band) if final else None
    return {
        "metrics": metrics,
        "days_measured": k,
        "days": n,
        "label": f"Đã đo {k}/{n} ngày",
        "final": final,
        "from": measured[0].isoformat(),
        "to": measured[-1].isoformat(),
        "base_from": before[0].isoformat(),
        "base_to": before[-1].isoformat(),
        "verdict": verdict,
    }


# ------------------------------------------------------------- ads cards (F6, owner #121)

#: change kinds measured on their campaign's own days (``ads_campaign_daily``)
ADS_KINDS = frozenset({"ads_budget", "ads_roas_target", "ads_add_product", "ads_remove_product"})
ADS_METRICS = ("spend", "orders", "gmv", "cpa", "roas", "profit")


@dataclass
class AdDayFig:
    """One campaign day on the forecast's basis: spend, own-product orders (direct × (1 − cancel
    rate)) and own-product GMV (direct)."""

    #: ``None`` = a row of the day states no cost: the spend is unknown, never 0 (T5)
    spend: float | None
    orders: float
    gmv: float


def _cpa(spend: float | None, orders: float | None) -> float | None:
    """Registry ``cpa`` = cost_ads ÷ ads_orders; None when a part is unknown or orders are 0."""
    if spend is None or not orders:
        return None
    return _f(ratio_value("cpa", cost_ads=Decimal(str(spend)), ads_orders=Decimal(str(orders))))


def _roas(gmv: float | None, spend: float | None) -> float | None:
    """Registry ``roas_direct`` = the campaign's own GMV ÷ its spend; None without a spend."""
    if gmv is None or not spend:
        return None
    return _f(rr.roas_direct(gmv, spend))


def is_ads_card(card: Mapping[str, Any]) -> bool:
    return card.get("change_kind") in ADS_KINDS


def stored_ads(card: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The ads block the card was approved with (``OptionResult.json()["ads"]``)."""
    block = result_store.measured_block(card) or {}
    ads = (block.get("option") or {}).get("ads")
    return ads if isinstance(ads, Mapping) else None


def _f(x: Any) -> float | None:
    return None if x is None or isinstance(x, bool) else float(x)


def build_ads_actual(
    days: Mapping[date, AdDayFig],
    card: Mapping[str, Any],
    *,
    start: date,
    n: int,
    current_profit_per_order: float | None,
) -> dict[str, Any] | None:
    """Thực tế vs dự kiến of an applied ads card over the same measured days. Pure.

    Real: the campaign's days from ``start`` (spend, own orders, own GMV); CPA = spend ÷ orders;
    profit = own orders × profit per order − spend. Expected: the stored ads block's "after"
    figures per day × the measured days, its profit on the SAME profit per order. The profit per
    order is the one stored with the card (``basis`` "stored"); a card approved before it was
    stored takes today's (``current``). ``None`` = not an ads card, no stored block or no day."""
    if not is_ads_card(card):
        return None
    ads = stored_ads(card)
    if ads is None:
        return None
    measured = [d for d in (start + timedelta(days=i) for i in range(n)) if d in days]
    k = len(measured)
    exp_days = int(ads.get("days") or 0)
    if k == 0 or exp_days <= 0:
        return None
    stored = _f(ads.get("profit_per_order"))
    ppo, basis = (stored, "stored") if stored is not None else (current_profit_per_order, "current")
    spends = [days[d].spend for d in measured]
    spend = None if any(v is None for v in spends) else sum(v or 0.0 for v in spends)
    orders = sum(days[d].orders for d in measured)
    gmv = sum(days[d].gmv for d in measured)
    share = k / exp_days

    def after(key: str) -> float | None:
        v = _f((ads.get(key) or {}).get("after"))
        return None if v is None else v * share

    e_spend, e_orders, e_gmv = after("spend"), after("orders"), after("gmv")

    def profit(o: float | None, s: float | None) -> float | None:
        return None if ppo is None or o is None or s is None else o * ppo - s

    real = {
        "spend": spend,
        "orders": orders,
        "gmv": gmv,
        "cpa": _cpa(spend, orders),
        "roas": _roas(gmv, spend),
        "profit": profit(orders, spend),
    }
    expected = {
        "spend": e_spend,
        "orders": e_orders,
        "gmv": e_gmv,
        "cpa": _cpa(e_spend, e_orders),
        "roas": _roas(e_gmv, e_spend),
        "profit": profit(e_orders, e_spend),
    }
    metrics = {}
    for key in ADS_METRICS:
        r, e = real[key], expected[key]
        metrics[key] = {
            "thuc_te": r,
            "du_kien": e,
            "delta": None if r is None or e is None else r - e,
            "days_measured": k,
            "days": n,
        }
    return {
        "kind": "ads",
        "card_id": card.get("id"),
        "campaign_key": (card.get("scope") or {}).get("campaign_key"),
        "metrics": metrics,
        "profit_per_order": ppo,
        "profit_per_order_basis": basis,
        "days_measured": k,
        "days": n,
        "label": f"Đã đo {k}/{n} ngày",
        "final": k >= n,
        "from": measured[0].isoformat(),
        "to": measured[-1].isoformat(),
    }


async def _ads_actuals(
    session: AsyncSession,
    shop_id: uuid.UUID,
    cards: Sequence[Mapping[str, Any]],
    *,
    start: date,
    n: int,
) -> list[dict[str, Any]]:
    """The ads branch of a set: each applied ads card on its campaign's own days."""
    from juli_backend.services.shopee_recommendations import measure

    ads_cards = [c for c in cards if is_ads_card(c) and stored_ads(c) is not None]
    if not ads_cards:
        return []
    camp = await measure.load_campaign_days(session, shop_id, start, start + timedelta(days=n))
    current: dict[str, float | None] | None = None
    out = []
    for card in ads_cards:
        key = str((card.get("scope") or {}).get("campaign_key") or "")
        stored = stored_ads(card) or {}
        ppo_now: float | None = None
        if stored.get("profit_per_order") is None:
            if current is None:
                current = await _current_profit_per_order(session, shop_id)
            ppo_now = current.get(key)
        days = {
            d: AdDayFig(None if a.spend_unknown else a.spend, a.orders, a.gmv)
            for d, a in camp.get(key, {}).items()
        }
        got = build_ads_actual(days, card, start=start, n=n, current_profit_per_order=ppo_now)
        if got is not None:
            out.append(got)
    return out


async def _current_profit_per_order(
    session: AsyncSession, shop_id: uuid.UUID
) -> dict[str, float | None]:
    """Today's profit per order of every campaign (the forecast's rule:
    ``integrate.campaign_profit_per_order``), for cards approved before it was stored."""
    from juli_backend.services.shopee_builder.engine_families import integrate
    from juli_backend.services.shopee_recommendations.loader import load_env

    env = await load_env(session, shop_id)
    if env is None:
        return {}
    out: dict[str, float | None] = {}
    for c in integrate.ads_history(env):
        v = integrate.campaign_profit_per_order(env, c.key, c)
        out[c.key] = None if v is None else float(v)
    return out


# --------------------------------------------------------------------------------- DB reads


def _net(r: ShopeeShopMetricsDaily) -> float | None:
    """The shop day's doanh thu thực (covered buyer paid, the margin's denominator)."""
    return None if r.buyer_paid_known is None else float(r.buyer_paid_known)


def stored_day_profit(r: ShopeeShopMetricsDaily) -> float | None:
    """R1: a stored day's profit, ``None`` when the day has orders but no costed one: rows written
    before the in-transit fix hold ``-ads`` there (``stored.known_profit``)."""
    profit = stored.known_profit(r)
    return None if profit is None else float(profit)


def _net_ratio(r: ShopeeShopMetricsDaily) -> float | None:
    """The shop day's doanh thu thực per đồng of line GMV: a product row carries no doanh thu
    thực of its own, so its line GMV x this ratio stands for it (one basis with the shop)."""
    if r.buyer_paid_known is None or not r.line_gmv:
        return None
    return float(r.buyer_paid_known) / float(r.line_gmv)


async def load_days(
    session: AsyncSession,
    shop_id: uuid.UUID,
    product_id: str | None,
    first: date,
    last: date,
) -> tuple[dict[date, Day], frozenset[date]]:
    """Per-day figures of the product (or the shop) over ``[first, last]`` and the days with
    stored order data (a day with no data is "chưa có dữ liệu", never 0)."""
    s = ShopeeShopMetricsDaily
    srows = (
        await session.scalars(
            select(s).where(
                s.shop_id == shop_id,
                s.order_type == ORDER_TYPE,
                s.day >= first,
                s.day <= last,
                s.orders.is_not(None),
            )
        )
    ).all()
    data = frozenset(r.day for r in srows)
    out: dict[date, Day] = {}
    if product_id is None:
        for r in srows:
            profit = stored_day_profit(r)
            out[r.day] = Day(float(r.gmv or 0), float(r.orders or 0), profit, _net(r))
        return out, data
    p = ShopeeProductMetricsDaily
    prows = (
        await session.scalars(
            select(p).where(
                p.shop_id == shop_id,
                p.order_type == ORDER_TYPE,
                p.item_id == product_id,
                p.variation_id.is_(None),
                p.day >= first,
                p.day <= last,
            )
        )
    ).all()
    by_day = {r.day: r for r in prows}
    by_shop = {r.day: r for r in srows}
    for d in data:
        row = by_day.get(d)
        if row is None:  # a data day with no row for the product = no sales that day
            out[d] = Day(0.0, 0.0, 0.0, 0.0)
            continue
        # the stored product profit is already after the product's ad cost (decision #39: the one
        # ad cost per product, ``ProductProfit.profit`` = contribution - ad_spend); a day with an
        # ad cost and no sale is a row of -ad cost, a day with no row is no sale and no ad cost
        shop_row = by_shop.get(d)
        profit = (
            None
            if row.profit is None or (shop_row is not None and stored.no_costed_order(shop_row))
            else float(row.profit)
        )
        ratio = None if shop_row is None else _net_ratio(shop_row)
        net = None if ratio is None else float(row.line_gmv or 0) * ratio
        out[d] = Day(float(row.gmv or 0), float(row.orders or 0), profit, net)
    return out, data


async def actual_for(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    product_id: str | None,
    start: date,
    n: int,
    cards: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any] | None:
    """The running Thực tế of a set / group over ``start`` and ``n`` days."""
    days, data = await load_days(
        session, shop_id, product_id, start - timedelta(days=n), start + timedelta(days=n)
    )
    first = build_actual(days, data, start=start, n=n)
    if first is None:
        return None
    k = first["days_measured"]
    band = profit_band(cards, n, first["metrics"]["profit"]["hien_tai"]) if cards else None
    return build_actual(days, data, start=start, n=n, band=band) if k >= n else first


async def data_through(session: AsyncSession, shop_id: uuid.UUID) -> date | None:
    s = ShopeeShopMetricsDaily
    return await session.scalar(
        select(func.max(s.day)).where(
            s.shop_id == shop_id, s.order_type == ORDER_TYPE, s.orders.is_not(None)
        )
    )


# ----------------------------------------------------------------------------- the job side


@dataclass
class Grouping:
    groups: list[Group] = field(default_factory=list)

    @property
    def grouped_ids(self) -> set[uuid.UUID]:
        return {s.id for g in self.groups if len(g.sets) > 1 for s in g.sets}

    @property
    def multi(self) -> list[Group]:
        return [g for g in self.groups if len(g.sets) > 1]


async def _members(
    session: AsyncSession,
    shop_id: uuid.UUID,
    group: Group,
    confirmed: Mapping[uuid.UUID, verification.SetStart],
) -> list[dict[str, Any]]:
    """The group's confirmed cards, each with the day it started."""
    out: list[dict[str, Any]] = []
    for cs in group.sets:
        for cid, day in confirmed[cs.id].days.items():
            p = await session.get(ShopProposal, uuid.UUID(cid))
            out.append(
                {
                    "card_id": cid,
                    "code": None if p is None else p.code,
                    "change_set": str(cs.id),
                    "started_on": day.isoformat(),
                }
            )
    return out


def group_json(group: Group, members: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": group.id,
        "change_sets": [str(s.id) for s in group.sets],
        "members": members,
        "codes": [m["code"] for m in members if m["code"]],
        "from": group.start.isoformat(),
        "to": (group.end_excl - timedelta(days=1)).isoformat(),
        "days": group.days,
        "clean": False,
    }


#: a set result's figures, all read from its start; ``reset_card_ids`` / ``cut_by_change_set``
#: are history and stay
FIGURE_KEYS = (
    "actual", "ads_actual", "group", "clean", "clean_reasons", "measurement", "impact_pct",
    "confidence", "reason", "se_rel", "post_days", "in_range", "predicted_range", "joint",
    "read", "state", "label", "with_shop_wide",
)  # fmt: skip


def actual_start(actual: Mapping[str, Any] | None) -> date | None:
    """The day a stored running Thực tế was read from (the day after its baseline)."""
    last = (actual or {}).get("base_to")
    return None if not last else date.fromisoformat(str(last)) + timedelta(days=1)


def _reading_start(result: Mapping[str, Any]) -> date | None:
    """The day a stored final reading was read from (its window starts the day after)."""
    window = (result.get("measurement") or {}).get("window") or {}
    first = window.get("from")
    return None if not first else date.fromisoformat(str(first)) - timedelta(days=1)


def lacks_a_card(cs: ShopRecoChangeSet, days: Mapping[str, date]) -> bool:
    """A finished reading taken without a card that is confirmed now (``days``: the set's
    confirmed cards): a group's result lists its members; a set's own reading starts the day
    all of them run."""
    result = cs.result or {}
    read_from = _reading_start(result)
    if cs.status != SET_DONE or read_from is None:
        return False
    members = (result.get("group") or {}).get("members")
    if members:
        return bool(set(days) - {str(m["card_id"]) for m in members})
    return max(days.values(), default=read_from) > read_from


def _withdraw_stale(
    cs: ShopRecoChangeSet, confirmed: frozenset[date], now: datetime, *, late: bool = False
) -> None:
    """Drop what a set shows when none of its cards is confirmed, a figure / finished reading
    was read from a day no card (of the set or its group) started on, or (``late``) a card was
    confirmed after the reading; a finished set then runs again, so the daily job reads it from
    the confirmed start."""
    result = dict(cs.result or {})
    read_from = _reading_start(result)
    stale = late or not confirmed or (read_from is not None and read_from not in confirmed)
    if stale:
        for key in FIGURE_KEYS:
            result.pop(key, None)
    else:
        ran_from = actual_start(result.get("actual"))
        if ran_from is not None and ran_from not in confirmed:
            result.pop("actual")
        first = min(confirmed).isoformat()
        if any(str(a.get("from") or first) < first for a in result.get("ads_actual") or []):
            result.pop("ads_actual")
    if result == (cs.result or {}) and not (stale and cs.status == SET_DONE):
        return
    cs.result = result or None
    if stale and cs.status == SET_DONE:
        cs.status = SET_MEASURING
    cs.updated_at = now


async def regroup(session: AsyncSession, shop_id: uuid.UUID, now: datetime) -> Grouping:
    """Group the shop's running sets on their confirmed starts; a set an older release cut
    because of a later change comes back to measuring inside its group (its cut result and mark
    go); a figure read from a day that is no card's start, or without a card confirmed since,
    is withdrawn."""
    rows = await change_sets.sets_for(session, shop_id, status=[SET_MEASURING, SET_CUT, SET_DONE])
    confirmed = await verification.set_starts(session, shop_id, rows)
    starts = {i: c.start for i, c in confirmed.items() if c.start is not None}
    grouping = Grouping(group_sets([c for c in rows if c.status != SET_DONE], starts))
    covers: dict[uuid.UUID, frozenset[date]] = {
        i: frozenset(c.days.values()) for i, c in confirmed.items()
    }
    # the sets read together share their starts (running groups, and the finished ones' own)
    together: list[list[uuid.UUID]] = [[s.id for s in g.sets] for g in grouping.multi]
    for cs in rows:
        ids = ((cs.result or {}).get("group") or {}).get("change_sets") or []
        if cs.status == SET_DONE and ids:
            together.append([cs.id, *(uuid.UUID(str(i)) for i in ids)])
    for ids in together:
        shared = frozenset(d for i in ids if i in confirmed for d in confirmed[i].days.values())
        for i in ids:
            if i in covers and confirmed[i].days:
                covers[i] = covers[i] | shared
    readable = {
        str(p.id) for p, _ in await store.list_cards(session, shop_id, statuses=[STATUS_EXECUTED])
    }
    late: set[uuid.UUID] = set()
    for cs in rows:
        got = confirmed[cs.id].days
        if lacks_a_card(cs, {c: d for c, d in got.items() if c in readable}):
            ids = ((cs.result or {}).get("group") or {}).get("change_sets") or []
            late |= {cs.id, *(uuid.UUID(str(i)) for i in ids)}  # a group is read again whole
    for cs in rows:
        # Q139 (2): the freeze stops refreshes and re-reads, never this correction: a figure
        # read from a day no card started on, or before a member was confirmed, is a data error
        if cs.card_ids and cs.status != SET_CUT:
            _withdraw_stale(cs, covers[cs.id], now, late=cs.id in late)
    # a set that runs again is grouped in this run, before anything reads it on its own
    grouping = Grouping(group_sets([c for c in rows if c.status != SET_DONE], starts))
    grouped = grouping.grouped_ids
    for cs in rows:
        if not cs.card_ids:
            continue
        if cs.status == SET_MEASURING and cs.id not in grouped and (cs.result or {}).get("group"):
            cs.result = {
                k: v for k, v in (cs.result or {}).items() if k not in ("group", "clean")
            } or None
            cs.updated_at = now
    for g in grouping.multi:
        members = await _members(session, shop_id, g, confirmed)
        info = group_json(g, members)
        for cs in g.sets:
            if cs.status == SET_CUT:
                kept = {k: v for k, v in (cs.result or {}).items() if k == "reset_card_ids"}
                cs.status = SET_MEASURING
                cs.cut_at = None
                cs.cut_days = None
                cs.result = kept or None
                for cid in cs.card_ids or []:
                    await store.set_meta(
                        session, shop_id, uuid.UUID(str(cid)), {"measure_cut_at": None}
                    )
            cs.result = {**(cs.result or {}), "group": info, "clean": False}
            cs.updated_at = now
    await session.flush()
    return grouping


async def _cards_of(
    session: AsyncSession, shop_id: uuid.UUID, ids: Sequence[Any]
) -> list[dict[str, Any]]:
    wanted = {str(i) for i in ids}
    return [
        card
        for p, card in await store.list_cards(session, shop_id, statuses=[STATUS_EXECUTED])
        if str(p.id) in wanted
    ]


async def refresh_actuals(
    session: AsyncSession,
    shop_id: uuid.UUID,
    now: datetime,
    grouping: Grouping,
    failures: isolation.Failures | None = None,
) -> int:
    """Recompute the running Thực tế of every running set / group (daily, as data arrives) and
    of a finished set whose last days had not arrived when it closed. Returns the sets written.

    r4: each set / group runs in its own SAVEPOINT; one that fails is rolled back alone, counted
    in ``failures`` and logged (type / step / frames), and the others are still written."""
    n_written = 0
    in_group = grouping.grouped_ids
    targets: list[tuple[list[ShopRecoChangeSet], date | None, int]] = [
        (g.sets, g.start, g.days) for g in grouping.multi
    ]
    for cs in await change_sets.sets_for(session, shop_id, status=[SET_MEASURING, SET_DONE]):
        if cs.id in in_group or not cs.card_ids:
            continue
        if cs.status == SET_DONE and (cs.result or {}).get("group"):
            continue
        targets.append(([cs], None, cs.window_days))
    for sets, start, n in targets:
        set_id = sets[0].id  # read before the savepoint: a rollback expires the sets
        ok, written = await isolation.isolated(
            session,
            failures,
            "refresh_actuals",
            partial(_refresh_target, session, shop_id, now, sets, start, n),
            shop_id=shop_id,
            item=set_id,
        )
        if ok and written:
            n_written += written
    await session.flush()
    return n_written


async def _refresh_target(
    session: AsyncSession,
    shop_id: uuid.UUID,
    now: datetime,
    sets: list[ShopRecoChangeSet],
    start: date | None,
    n: int,
) -> int:
    """Each set's running Thực tế over its confirmed cards (``start`` None: the single set's
    confirmed start); returns the sets written. A group's members are each read over their OWN
    window (own confirmed start, own days), never the group's: a member that starts late shows
    nothing from before its start, one that ends first finishes at its own end. The group-level
    figures (``group`` block, the joint reading) stay the group's."""
    n_written = 0
    grouped = len(sets) > 1
    confirmed = await verification.set_starts(session, shop_id, sets)
    days = {cid: d for c in confirmed.values() for cid, d in c.days.items()}
    if start is None:
        start = max(days.values(), default=None)
    if start is None or not days:  # nothing confirmed: no figure
        for cs in sets:
            if is_frozen(cs):
                continue
            if cs.result and {"actual", "ads_actual"} & set(cs.result):
                cs.result = {
                    k: v for k, v in cs.result.items() if k not in ("actual", "ads_actual")
                } or None
                cs.updated_at = now
        await session.flush()
        return 0
    for cs in sets:
        if is_frozen(cs):  # D423: a closed card's figures and verdict never change
            continue
        own_days = confirmed[cs.id].days
        own_start = start
        if grouped:
            own_start = confirmed[cs.id].start or lifecycle.vn_day(cs.started_at)
        if grouped and not own_days:  # no confirmed card of its own: nothing to read
            continue
        cards = await _cards_of(session, shop_id, list(own_days if grouped else days))
        own_n = cs.window_days if grouped else n
        actual = await actual_for(
            session, shop_id, product_id=cs.product_id, start=own_start, n=own_n, cards=cards
        )
        # F6 (owner #121): an applied ads card is also read on its campaign's own days
        ads_actual = await _ads_actuals(session, shop_id, cards, start=own_start, n=own_n)
        if actual is None and not ads_actual:
            if not grouped:
                return 0
            # a group's figure written over the group's window is not this member's
            if {"actual", "ads_actual"} & set(cs.result or {}):
                cs.result = {
                    k: v for k, v in (cs.result or {}).items() if k not in ("actual", "ads_actual")
                } or None
                cs.updated_at = now
            continue
        cs.result = dict(cs.result or {})
        if actual is not None:
            if cs.status == SET_DONE and cs.result.get("actual"):
                # a closed set whose last days had not arrived (not `final`): the figures refresh
                # (stamped), the verdict, label and `final` it was shown with stay as stored
                # (owner 2026-12-03); once `final` it is frozen (``is_frozen``, D423)
                prev = cs.result["actual"]
                actual = {
                    **actual,
                    **{k: prev[k] for k in ("verdict", "label", "final") if k in prev},
                }
            cs.result["actual"] = stamped(actual, now)
        if ads_actual:
            cs.result["ads_actual"] = [stamped(a, now) for a in ads_actual]
        else:
            cs.result.pop("ads_actual", None)
        label = (actual or ads_actual[0])["label"]
        if cs.status == SET_MEASURING:
            result = cs.result
            result.setdefault("state", "running")
            result.setdefault("label", label)
            if result.get("state") == "running":
                result["label"] = label
        cs.updated_at = now
        n_written += 1
    await session.flush()
    return n_written


def stamped(figure: Mapping[str, Any], now: datetime) -> dict[str, Any]:
    """A Thực tế figure with the day-row rule (``rows_version``) and the time it was computed, so
    a figure read from older rows is visible as stale. API / ops only: no screen prints it."""
    return {
        **figure,
        "computed_at": now.isoformat(),
        "rows_version": materialize.ROWS_VERSION,
    }


def is_frozen(cs: ShopRecoChangeSet) -> bool:
    """D423 (TD-14): a DONE set whose Thực tế was read in full (``final``) is frozen at close: no
    refresh, re-read or start change ever replaces its figures, label or verdict."""
    actual = (cs.result or {}).get("actual")
    return cs.status == SET_DONE and isinstance(actual, Mapping) and bool(actual.get("final"))


def _is_stale(cs: ShopRecoChangeSet) -> bool:
    if is_frozen(cs):
        return False
    actual = (cs.result or {}).get("actual")
    return isinstance(actual, Mapping) and actual.get("rows_version") != materialize.ROWS_VERSION


async def reread_closed(
    session: AsyncSession,
    shop_id: uuid.UUID,
    now: datetime,
    failures: isolation.Failures | None = None,
    *,
    limit: int = REREAD_PER_RUN,
) -> int:
    """Read the Thực tế of the CLOSED change sets (done / cut) again, once, from today's day rows
    over each card's OWN window (never the group's). A set whose window overlaps an outdated
    day row is skipped and retried later. A set whose figure carries the current
    ``rows_version`` is not read again (idempotent); at most ``limit`` sets per run, oldest
    first, so a backlog clears over days with no manual step. Returns the sets re-read.

    A DONE set whose figure is ``final`` is frozen (D423, ``is_frozen``) and never re-read.
    Only ``actual`` and ``ads_actual`` are replaced: the forecast, the approval-time block, the
    learning verdict, ``state`` and ``group`` stay as stored (owner #307). The card-level
    verdict (``actual.verdict``) and the ``final`` flag that gates it keep their stored value:
    only the measured figures and the stamp are replaced. A set that was withdrawn to measuring
    (``_withdraw_stale``) is not closed and is left to the running read."""
    closed = await change_sets.sets_for(session, shop_id, status=[SET_DONE, SET_CUT])
    stale = [cs for cs in closed if cs.card_ids and _is_stale(cs)]
    todo = (await _on_current_rows(session, shop_id, stale))[:limit]
    n_done = 0
    for cs in todo:
        set_id = cs.id  # read before the savepoint: a rollback expires the set
        ok, written = await isolation.isolated(
            session,
            failures,
            "reread_closed_actuals",
            partial(_reread_one, session, shop_id, now, cs),
            shop_id=shop_id,
            item=set_id,
        )
        n_done += 1 if ok and written else 0
    await session.flush()
    return n_done


async def _on_current_rows(
    session: AsyncSession, shop_id: uuid.UUID, sets: list[ShopRecoChangeSet]
) -> list[ShopRecoChangeSet]:
    """The sets whose window holds no outdated day row. ``rebuild_outdated`` is capped per run
    (newest days first), so after a ROWS_VERSION bump an old window can still sit on old rows:
    such a set is skipped (not stamped, not written) and retried on a later run."""
    if not sets:
        return []
    outdated = set(await materialize.outdated_days(session, shop_id))
    if not outdated:
        return sets
    starts = await verification.set_starts(session, shop_id, sets)
    keep: list[ShopRecoChangeSet] = []
    for cs in sets:
        start = starts[cs.id].start
        n = cs.window_days
        if cs.status == SET_CUT and cs.cut_days:
            n = max(1, min(int(cs.cut_days), n))
        # the figures also read the baseline: the n days before the start (older, so
        # rebuild_outdated reaches them last)
        window = {start + timedelta(days=i) for i in range(-n, n)} if start is not None else set()
        if not window & outdated:
            keep.append(cs)
    return keep


async def _reread_one(
    session: AsyncSession, shop_id: uuid.UUID, now: datetime, cs: ShopRecoChangeSet
) -> bool:
    result = dict(cs.result or {})
    prev = result["actual"]
    confirmed = (await verification.set_starts(session, shop_id, [cs]))[cs.id]
    start = confirmed.start
    n = cs.window_days
    if cs.status == SET_CUT and cs.cut_days:
        n = max(1, min(int(cs.cut_days), n))  # a cut set's window ends where it was cut
    actual = None
    ads_actual: list[dict[str, Any]] = []
    if start is not None:
        cards = await _cards_of(session, shop_id, list(confirmed.days))
        actual = await actual_for(
            session, shop_id, product_id=cs.product_id, start=start, n=n, cards=cards
        )
        ads_actual = await _ads_actuals(session, shop_id, cards, start=start, n=n)
    if actual is None or int(actual["days_measured"]) < int(prev.get("days_measured") or 0):
        # data is missing today: the figure read then stays (never downgraded), marked as checked
        result["actual"] = {**prev, "rows_version": materialize.ROWS_VERSION, "kept": True}
        cs.result = result
        return False
    # the figures refresh; the verdict a closed card was shown with never moves (owner #307), and
    # `final` is the gate that shows it, so both stay as stored
    result["actual"] = stamped(
        {**actual, "verdict": prev.get("verdict"), "final": bool(prev.get("final"))}, now
    )
    if ads_actual:
        result["ads_actual"] = [stamped(a, now) for a in ads_actual]
    cs.result = result
    cs.updated_at = now
    return True


__all__ = [
    "ADS_KINDS",
    "METRICS",
    "AdDayFig",
    "build_ads_actual",
    "is_ads_card",
    "Group",
    "Grouping",
    "actual_for",
    "actual_start",
    "build_actual",
    "group_sets",
    "is_frozen",
    "lacks_a_card",
    "profit_band",
    "refresh_actuals",
    "reread_closed",
    "regroup",
    "stamped",
    "totals",
    "verdict_of",
]
