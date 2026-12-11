"""P98 / ADR-122 d.1, d.4, d.5: the funnel engine. One option in, one ``OptionResult`` out.

Method (pure; the only randomness is a ``random.Random(seed)`` -- stdlib, no new dependency):

* **Before** = the base scaled to the duration (sums x days / window days), per source, no range.
* **Each driver's band** (P10 / P50 / P90) is fitted by a *split normal at the median*: the median
  is P50, the left sigma is (P50 - P10) / z90 and the right sigma (P90 - P50) / z90, half of the
  mass on each side, so the fitted distribution reproduces the three given quantiles exactly
  (a skewed band stays skewed; a flat band is a constant). Drivers, extra shares and offer use
  shares are drawn **independently**, in a fixed order, so the same seed gives the same numbers.
* **A scenario** propagates the draws through the funnel per source: lifts multiply the base
  metric on the driver's sources only (views, CTR, CTOR, AOV; CTR and CTOR are capped at 100 %),
  ``AddedTraffic`` adds views, clicks and orders (views x ctr x ctor x extra share) to its first
  source. Ratios are always derived from the sums, so Views x CTR x CTOR = Orders and
  Orders x AOV = GMV hold exactly in every column and per source.
* **Profit** = before profit + (extra orders x profit per order) + price effect + AOV effect
  (change in AOV x orders x contribution rate) - offers - fixed cost. Offers and the fixed cost are
  allocated to the sources by order share, so the sources add up to the total.
* **Ranking.** All ``n`` scenarios are ranked by delta profit (by delta GMV when profit is unknown);
  low / likely / high (5a, owner #99) are each the field-by-field MEAN of the scenarios ranked
  within +-5 % of n around P10 / P50 / P90 (ranks 5-15 %, 45-55 %, 85-95 %): one drawn scenario
  made the shown Δ GMV near-random when profit barely varies. Ratios come from the averaged sums
  (AOV = mean GMV / mean orders). Build-up, cost, break-even and the noise check read these.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Literal

from juli_backend.services.forecast.noise import within_noise
from juli_backend.services.metrics.compute import ratio_float
from juli_backend.services.shopee_builder.engine.contract import (
    RESIDUAL,
    AddedTraffic,
    Band,
    Basis,
    BuildUpPart,
    Driver,
    DriverEffect,
    FunnelBase,
    OfferCost,
    OfferLine,
    OptionInput,
    OptionResult,
    Scenario,
    base_scale,
)
from juli_backend.services.shopee_builder.engine.vn import (
    DRIVER_LABELS,
    SOURCE_LABELS,
    count,
    signed_orders,
    vnd,
)
from juli_backend.services.shopee_builder.reasons import stale_reason

Z90 = 1.2815515655446004  # standard normal quantile at 0.90 (config.Z_P90)
DEFAULT_DAYS = 30
#: 5a (owner #99): a column is the mean of the scenarios ranked within +-WINDOW of its quantile
WINDOW = 0.05
_BASIS_ORDER: tuple[Basis, ...] = (
    "measured",
    "product_history",
    "shop",
    "pooled",
    "prior",
    "not_estimable",
)


# -- band sampling -------------------------------------------------------------------------------


def _draw(rng: random.Random, band: Band) -> float:
    """One draw from the split normal fitted through the band's P10 / P50 / P90."""
    p10, p50, p90 = float(band.p10), float(band.p50), float(band.p90)
    z = rng.gauss(0.0, 1.0)
    if z < 0:
        return p50 + max(0.0, p50 - p10) / Z90 * z
    return p50 + max(0.0, p90 - p50) / Z90 * z


def _clamp01(x: float) -> float:
    return min(1.0, max(0.0, x))


def _upgrade_draw(rng: random.Random, offer: OfferCost) -> float:
    """Owner #116: the share of all orders that move up to use ``offer`` in one scenario, kept
    within 0 .. its cap (the near share); 0 without upgraders (no draw: the seed's other draws
    stay as they were)."""
    if offer.upgrade is None:
        return 0.0
    return min(float(offer.upgrade.cap), max(0.0, _draw(rng, offer.upgrade.share)))


# -- prepared inputs -----------------------------------------------------------------------------


@dataclass(frozen=True)
class _Src:
    key: str
    v: float | None
    k: float | None
    o: float
    g: float
    p: float | None
    capable: bool  # views and clicks > 0: views / CTR / CTOR levers can act
    aov: float | None
    ppo: float | None
    po: float = 0.0  # the orders the profit stands on (P99: the days with costs)
    ctr: float | None = None  # today's rates the 100 % caps use (F1: the adaptive window's)
    ctor: float | None = None


@dataclass
class _Eff:
    """The draws of one scenario (multipliers per base source; 1.0 = untouched)."""

    mv: list[float]
    mc: list[float]
    mt: list[float]
    ma: list[float]
    added_idx: int | None = None
    added_views: float = 0.0
    added_share: float = 0.0
    use_shares: list[float] = field(default_factory=list)
    #: owner #116: per base source, the đ added per order by an offer's upgraders (one draw)
    upgrade_gmv: list[float] = field(default_factory=list)
    #: owner #116: per offer, the drawn share of all orders that move up to use it
    upgrade_shares: list[float] = field(default_factory=list)


@dataclass
class _Draw:
    rows: list[tuple[float | None, float | None, float, float, float | None]]  # v k o g profit
    orders: float
    gmv: float
    profit: float | None
    offer_cost: float
    offer_uses: list[float]
    orders_term: float
    price_term: float
    aov_term: float
    aov_orders: float  # orders after the change on the sources an AOV lever acts on
    revenue_offer_cost: float = 0.0  # the offers that lower doanh thu thực
    #: owner #116: per offer, the uses by the orders that moved up to it (part of ``offer_uses``)
    upgrade_uses: list[float] = field(default_factory=list)


def _neutral(n_src: int, n_offers: int) -> _Eff:
    one = [1.0] * n_src
    return _Eff(
        list(one), list(one), list(one), list(one), None, 0.0, 0.0, [0.0] * n_offers, [0.0] * n_src
    )


def _prepare(base: FunnelBase, scale: float) -> list[_Src]:
    out: list[_Src] = []
    for s in base.sources:
        v = None if s.views is None else float(s.views) * scale
        k = None if s.clicks is None else float(s.clicks) * scale
        o = float(s.orders) * scale
        g = float(s.gmv) * scale
        p = None if s.profit is None else float(s.profit) * scale
        # P99: profit is summed over the days with costs, so per order it is ÷ those days' orders
        # (``profit_orders``); a base that does not carry them (0) divides by every order
        po = float(s.profit_orders) * scale if s.profit_orders > 0 else o
        capable = v is not None and k is not None and v > 0 and k > 0
        out.append(
            _Src(
                s.source,
                v,
                k,
                o,
                g,
                p,
                capable,
                g / o if o > 0 else None,
                p / po if (p is not None and po > 0) else None,
                po,
                _rate(s.ctr_rate, k, v),
                _rate(s.ctor_rate, o, k),
            )
        )
    return out


def _rate(measured: Decimal | None, num: float | None, den: float | None) -> float | None:
    """The measured rate of the adaptive window, else this base's own ratio."""
    if measured is not None:
        return float(measured)
    return None if num is None or not den or den <= 0 else num / den


def _cap(m: float, rate: float | None) -> float:
    """A lift may not push a rate over 100 %; it never turns into a loss when the 30 days' own
    ratio is already over it (traffic known on fewer days than the orders)."""
    return m if not rate or rate <= 0 else min(m, max(1.0, 1.0 / rate))


def _carriers(srcs: list[_Src], driver: DriverEffect) -> list[int]:
    """Indexes of the base sources the driver can act on."""
    idx = {s.key: i for i, s in enumerate(srcs)}
    if driver.added is not None:
        i = idx.get(driver.sources[0]) if driver.sources else None
        if i is None or srcs[i].v is None or srcs[i].k is None:
            return []
        return [i]
    out = []
    for key in driver.sources:
        i = idx.get(key)
        if i is None:
            continue
        ok = srcs[i].aov is not None if driver.metric == "aov" else srcs[i].capable
        if ok:
            out.append(i)
    return out


def _scenario(
    srcs: list[_Src],
    eff: _Eff,
    option: OptionInput,
    cr: float | None,
    profit_known: bool,
    aov_idx: set[int],
    added: AddedTraffic | None,
    with_fixed: bool,
) -> _Draw:
    n_src = len(srcs)
    vs: list[float | None] = []
    ks: list[float | None] = []
    os_: list[float] = []
    gs: list[float] = []
    ps: list[float] = []  # gross profit per source (before offers / fixed)
    orders_term = price_term = aov_term = aov_orders = 0.0
    ppo_after = (
        None if option.profit_per_order_after is None else float(option.profit_per_order_after)
    )
    for i, s in enumerate(srcs):
        mv, mc, mt, ma = eff.mv[i], eff.mc[i], eff.mt[i], eff.ma[i]
        v, k, o = s.v, s.k, s.o
        if s.capable and v is not None and k is not None:
            if mc != 1.0:
                mc = _cap(mc, s.ctr)  # CTR <= 100 %
            if mt != 1.0 and s.o > 0:
                mt = _cap(mt, s.ctor)  # CTOR <= 100 %
            if mv != 1.0:
                v, k, o = v * mv, k * mv, o * mv
            if mc != 1.0:
                k, o = k * mc, o * mc
            if mt != 1.0:
                o = o * mt
        g = s.g * (o / s.o) if (s.o > 0 and o != s.o) else s.g
        up = eff.upgrade_gmv[i] if eff.upgrade_gmv else 0.0
        if up and s.aov:
            # owner #116: the upgraders' added spend on this source's own AOV, so its ΔGMV =
            # orders × upgrader share × added spend exactly (the same draw as their uses)
            ma = ma * (1.0 + up / s.aov)
        p = s.p if s.p is not None else 0.0
        if s.ppo is not None:
            orders_term += (o - s.o) * s.ppo
            p += (o - s.o) * s.ppo
            if ppo_after is not None:
                price_term += o * (ppo_after - s.ppo)
                p += o * (ppo_after - s.ppo)
        if ma != 1.0 and s.aov is not None:
            g = g * ma
            # a price change states its new profit per order (``profit_per_order_after``): the
            # price effect is already in ``price_term``: the AOV term moves GMV only (counted once)
            a = 0.0 if ppo_after is not None else s.aov * (ma - 1.0) * o * (cr or 0.0)
            aov_term += a
            p += a
        if i in aov_idx:
            aov_orders += o
        vs.append(v)
        ks.append(k)
        os_.append(o)
        gs.append(g)
        ps.append(p)
    if added is not None and eff.added_idx is not None and added.signed and eff.added_views < 0:
        i = eff.added_idx
        # F2: less money than the product spends today: its clicks and their orders go away, the
        # card source first, then the others; the scope's orders and GMV stop at 0
        lost_views = -eff.added_views
        wanted = lost_views * float(added.ctr) * float(added.ctor) * eff.added_share
        lost = min(wanted, sum(os_))
        lost_gmv = sum(gs) if lost >= sum(os_) else min(lost * float(added.aov), sum(gs))
        os_ = _take_away(os_, i, lost)
        gs = _take_away(gs, i, lost_gmv)
        if vs[i] is not None:
            vs[i] = max(0.0, (vs[i] or 0.0) - lost_views)
        if ks[i] is not None:
            ks[i] = max(0.0, (ks[i] or 0.0) - lost_views * float(added.ctr))
        if added.profit_per_order is not None:
            t = -lost * float(added.profit_per_order)
            orders_term += t
            ps[i] += t
    elif added is not None and eff.added_idx is not None:
        i = eff.added_idx
        # P100 B.15: an Ads edit can take traffic away (a lower budget): never below zero views
        av = max(eff.added_views, -(vs[i] or 0.0))
        oa = av * float(added.ctr) * float(added.ctor) * eff.added_share
        vs[i] = (vs[i] or 0.0) + av
        ks[i] = (ks[i] or 0.0) + av * float(added.ctr)
        os_[i] += oa
        gs[i] += oa * float(added.aov)
        if added.profit_per_order is not None:
            t = oa * float(added.profit_per_order)
            orders_term += t
            ps[i] += t
    total_o = sum(os_)
    offer_cost = rev_offer = 0.0
    uses: list[float] = []
    up_uses: list[float] = []
    ups = eff.upgrade_shares or [0.0] * len(option.offers)
    for offer, share, up in zip(option.offers, eff.use_shares, ups, strict=True):
        n_use = total_o * share
        if offer.use_cap is not None:
            n_use = min(n_use, float(offer.use_cap))
        uses.append(n_use)
        # the movers' part of the uses (a use cap trims every user alike)
        up_uses.append(n_use * min(1.0, up / share) if share > 0 else 0.0)
        offer_cost += n_use * float(offer.per_use)
        if offer.reduces_revenue:
            rev_offer += n_use * float(offer.per_use)
    costs = offer_cost + (float(option.fixed_cost) if with_fixed else 0.0)
    rows: list[tuple[float | None, float | None, float, float, float | None]] = []
    for i in range(n_src):
        share_i = os_[i] / total_o if total_o > 0 else 1.0 / n_src
        prof = ps[i] - costs * share_i if profit_known else None
        rows.append((vs[i], ks[i], os_[i], gs[i], prof))
    total_p = sum(r[4] for r in rows if r[4] is not None) if profit_known else None
    return _Draw(
        rows,
        total_o,
        sum(gs),
        total_p,
        offer_cost,
        uses,
        orders_term,
        price_term,
        aov_term,
        aov_orders,
        rev_offer,
        up_uses,
    )


def _take_away(values: list[float], first: int, amount: float) -> list[float]:
    """``values`` less ``amount``: from ``first``, then from the others in proportion to what they
    hold; no value goes below 0."""
    out = list(values)
    cut = min(amount, max(0.0, out[first]))
    out[first] -= cut
    rest = amount - cut
    others = sum(v for j, v in enumerate(out) if j != first and v > 0)
    if rest > 0 and others > 0:
        k = min(1.0, rest / others)
        out = [v if j == first or v <= 0 else v - v * k for j, v in enumerate(out)]
    return out


def _mean(xs: list[float]) -> float:
    return sum(xs) / len(xs)


def _mean_opt(xs: list[float | None]) -> float | None:
    return None if any(x is None for x in xs) else _mean([x for x in xs if x is not None])


def _mean_draw(window: list[_Draw]) -> _Draw:
    """5a: one column = the field-by-field mean of ``window``'s scenarios. Every additive field
    (per source views, clicks, orders, GMV, profit; offer uses and costs; the build-up terms) is
    averaged; ratios are never averaged -- ``_to_scenario`` derives CTR, CTOR and AOV from the
    averaged sums (AOV = mean GMV / mean orders), so the funnel and Orders x AOV = GMV still hold
    exactly and the sources still add up to the total."""
    if len(window) == 1:
        return window[0]
    n_src = len(window[0].rows)
    rows = []
    for i in range(n_src):
        col = [w.rows[i] for w in window]
        rows.append(
            (
                _mean_opt([r[0] for r in col]),
                _mean_opt([r[1] for r in col]),
                _mean([r[2] for r in col]),
                _mean([r[3] for r in col]),
                _mean_opt([r[4] for r in col]),
            )
        )
    n_off = len(window[0].offer_uses)
    return _Draw(
        rows,
        _mean([w.orders for w in window]),
        _mean([w.gmv for w in window]),
        _mean_opt([w.profit for w in window]),
        _mean([w.offer_cost for w in window]),
        [_mean([w.offer_uses[j] for w in window]) for j in range(n_off)],
        _mean([w.orders_term for w in window]),
        _mean([w.price_term for w in window]),
        _mean([w.aov_term for w in window]),
        _mean([w.aov_orders for w in window]),
        _mean([w.revenue_offer_cost for w in window]),
        [
            _mean([w.upgrade_uses[j] if w.upgrade_uses else 0.0 for w in window])
            for j in range(n_off)
        ],
    )


# -- conversion ----------------------------------------------------------------------------------


def _d(x: float) -> Decimal:
    return Decimal(repr(float(x)))


def _opt(x: float | None) -> Decimal | None:
    return None if x is None else _d(x)


def _to_scenario(draw: _Draw, keys: list[str]) -> Scenario:
    by_source: dict[str, dict[str, Decimal | None]] = {}
    for key, (v, k, o, g, p) in zip(keys, draw.rows, strict=True):
        by_source[key] = {
            "views": _opt(v),
            "clicks": _opt(k),
            "ctr": _opt(k / v) if (v and k is not None) else None,
            "ctor": _opt(o / k) if (k and k > 0) else None,
            "orders": _d(o),
            "aov": _opt(g / o) if o > 0 else None,
            "gmv": _d(g),
            "profit": _opt(p),
        }
    # the residual carries orders but never traffic: it counts as 0 views / clicks (contract
    # FunnelBase.total, ADR-122 d.2), so the shop's CTOR = all orders ÷ clicks
    traffic = [r for key, r in zip(keys, draw.rows, strict=True) if key != RESIDUAL]
    vals_v = [r[0] for r in traffic]
    vals_k = [r[1] for r in traffic]
    views = (
        None
        if any(x is None for x in vals_v)
        else sum((by_source[k]["views"] or Decimal(0) for k in keys if k != RESIDUAL), Decimal(0))
    )
    clicks = (
        None
        if any(x is None for x in vals_k)
        else sum((by_source[k]["clicks"] or Decimal(0) for k in keys if k != RESIDUAL), Decimal(0))
    )
    profit = None if draw.profit is None else _d(draw.profit)
    if draw.profit is not None:
        # keep the exact sum of the (rounded-to-repr) sources
        profit = sum((by_source[k]["profit"] or Decimal(0) for k in keys), Decimal(0))
    return Scenario(
        views,
        clicks,
        sum((by_source[k]["orders"] or Decimal(0) for k in keys), Decimal(0)),
        sum((by_source[k]["gmv"] or Decimal(0) for k in keys), Decimal(0)),
        profit,
        _d(draw.offer_cost),
        by_source,
        _d(draw.revenue_offer_cost),
    )


# -- build-up and break-even ---------------------------------------------------------------------


def _build_up(
    draw: _Draw,
    d_orders: float,
    d_profit: float,
    option: OptionInput,
) -> tuple[BuildUpPart, ...]:
    fixed = float(option.fixed_cost)
    parts: dict[str, tuple[float, str]] = {}

    def orders_text(amount: float) -> str:
        if abs(d_orders) < 1e-9:
            return ""
        return f"{signed_orders(d_orders)} × {vnd(amount / d_orders)}"

    if abs(draw.orders_term) > 1e-9:
        parts["extra_orders"] = (draw.orders_term, orders_text(draw.orders_term))
    if abs(draw.price_term) > 1e-9:
        word = "cao" if draw.price_term > 0 else "thấp"
        parts["price"] = (
            draw.price_term,
            f"Lợi nhuận mỗi đơn {word} hơn {vnd(abs(draw.price_term))}",
        )
    if abs(draw.aov_term) > 1e-9:
        word = "cao" if draw.aov_term > 0 else "thấp"
        parts["aov"] = (draw.aov_term, f"AOV {word} hơn {vnd(abs(draw.aov_term))}")
    if draw.offer_cost > 1e-9:
        if len(option.offers) == 1:
            o = option.offers[0]
            text = f"− {o.label or 'ưu đãi'} {count(draw.offer_uses[0])} lượt × {vnd(o.per_use)}"
        else:
            text = f"− ưu đãi {vnd(draw.offer_cost)}"
        parts["offer"] = (-draw.offer_cost, text)
    if fixed > 1e-9:
        parts["fixed"] = (-fixed, f"− chi phí cố định {vnd(fixed)}")
    elif fixed < -1e-9:  # P100 B.15: an Ads edit that spends less saves that spend
        parts["fixed"] = (-fixed, f"+ chi phí giảm {vnd(-fixed)}")
    if len(parts) > 3 and "price" in parts:
        amt, _ = parts.pop("price")
        e_amt, _ = parts.get("extra_orders", (0.0, ""))
        total = e_amt + amt
        text = orders_text(total) or f"Lợi nhuận mỗi đơn thay đổi {vnd(amt)}"
        parts["extra_orders"] = (total, text)
    if len(parts) > 3 and "fixed" in parts and "offer" in parts:
        a1, _ = parts.pop("fixed")
        a2, _ = parts["offer"]
        parts["offer"] = (a1 + a2, f"− chi phí {vnd(-(a1 + a2))}")
    order: tuple[Literal["extra_orders", "price", "aov", "offer", "fixed"], ...] = (
        "extra_orders",
        "price",
        "aov",
        "offer",
        "fixed",
    )
    keys: list[Literal["extra_orders", "price", "aov", "offer", "fixed"]] = [
        k for k in order if k in parts
    ]
    total_r = int(round(d_profit))
    out: list[BuildUpPart] = []
    acc = 0
    for j, key in enumerate(keys):
        amt, text = parts[key]
        r = total_r - acc if j == len(keys) - 1 else int(round(amt))
        acc += r
        out.append(BuildUpPart(key, Decimal(r), text))
    return tuple(out)


def _offer_lines(draw: _Draw, option: OptionInput) -> tuple[OfferLine, ...]:
    """#78 / #87: each offer's expected uses (the column's, after its cap) x its cost per use."""
    out = []
    movers = draw.upgrade_uses or [0.0] * len(option.offers)
    for offer, uses, up in zip(option.offers, draw.offer_uses, movers, strict=True):
        u = _d(uses)
        out.append(
            OfferLine(
                offer.label,
                u,
                offer.per_use,
                u * offer.per_use,
                offer.max_discount,
                offer.takeup,
                upgrade_uses=None if offer.upgrade is None else _d(up),
            )
        )
    return tuple(out)


def _cost_of(lines: tuple[OfferLine, ...], option: OptionInput) -> Decimal:
    """The option's cost = its offers' totals + its fixed cost (one computation, #78)."""
    return sum((x.total for x in lines), Decimal(0)) + option.fixed_cost


def _weakest(drivers: tuple[DriverEffect, ...]) -> Basis:
    rank = [_BASIS_ORDER.index(d.basis) for d in drivers]
    return _BASIS_ORDER[max(rank)] if rank else "measured"


# -- run -----------------------------------------------------------------------------------------


def run(base: FunnelBase, option: OptionInput, seed: int = 0, n: int = 4000) -> OptionResult:
    """Simulate ``option`` on ``base``: ``n`` whole scenarios, ranked, P10 / P50 / P90 columns."""
    days = option.duration_days or DEFAULT_DAYS
    horizon: Literal["duration", "first_30_days"] = (
        "duration" if option.duration_days else "first_30_days"
    )
    scale = base_scale(days, base.days, base.window_days)
    srcs = _prepare(base, scale)
    keys = [s.key for s in srcs]
    cr = None if base.contribution_rate is None else float(base.contribution_rate)
    notes: list[str] = []
    if option.note:
        notes.append(option.note)
    metrics: list[Driver] = []
    for d in option.drivers:
        if d.metric not in metrics:
            metrics.append(d.metric)
    basis = _weakest(option.drivers)

    estimable = True
    blockers: list[str] = []  # F6: the notes that take the estimate away, in driver order
    carriers: list[list[int]] = []
    aov_idx: set[int] = set()
    for d in option.drivers:
        if d.note:
            notes.append(d.note)
        if d.basis == "not_estimable":
            estimable = False
            carriers.append([])
            if d.note:
                blockers.append(d.note)
            continue
        if d.metric in base.low_data:  # F2: no window has enough events: "ít dữ liệu"
            estimable = False
            carriers.append([])
            notes.append(f"Ít dữ liệu để đo {DRIVER_LABELS[d.metric]}.")
            blockers.append(notes[-1])
            continue
        c = _carriers(srcs, d)
        carriers.append(c)
        if not c:
            estimable = False
            notes.append(
                f"Chưa có dữ liệu để đòn bẩy {DRIVER_LABELS[d.metric]} tác động lên nguồn đã chọn."
            )
            blockers.append(notes[-1])
            continue
        if d.metric == "aov":
            aov_idx.update(c)
        named = {srcs[i].key for i in c}
        if d.added is None:
            for key in d.sources:
                if key in keys and key not in named and key != RESIDUAL:
                    notes.append(
                        f"Nguồn {SOURCE_LABELS.get(key, key)} chưa có dữ liệu nên không tính vào."
                    )
    added_driver = next((d for d in option.drivers if d.added is not None), None)
    added = None if added_driver is None else added_driver.added
    has_aov = any(d.metric == "aov" for d in option.drivers)
    profit_known = (
        all(s.p is not None for s in srcs)
        and (not has_aov or cr is not None or option.profit_per_order_after is not None)
        and (added is None or added.profit_per_order is not None)
    )

    # "before" is today: the option's new profit per order (a price change) never applies to it
    before_draw = _scenario(
        srcs,
        _neutral(len(srcs), len(option.offers)),
        replace(option, profit_per_order_after=None),
        cr,
        profit_known,
        aov_idx,
        added,
        False,
    )
    before = _to_scenario(before_draw, keys)
    ppo_be = _break_even_ppo(option, added, before_draw, srcs)

    ads_eval = option.ads
    if base.stale is not None:  # F2: the newest data is too old: no forecast numbers
        estimable = False
    if not estimable:
        # F5b / F6: the blocking reason leads the notes; old data before every other reason
        lead = (
            stale_reason(base.stale)["reason_text"]
            if base.stale is not None
            else option.blocking_note or next(iter(blockers), None)
        )
        if lead:
            notes = [lead, *(n for n in notes if n != lead)]
        if base.stale is not None and ads_eval and ads_eval.spend_basis == "not_estimable":
            # old data shows no ad-history sentence (owner #288)
            ads_eval = replace(ads_eval, spend_text=notes[0])
        mid = _neutral(len(srcs), len(option.offers))
        mid.use_shares = [
            float(o.use_share.p50) + (0.0 if o.upgrade is None else float(o.upgrade.share.p50))
            for o in option.offers
        ]
        cost_draw = _scenario(srcs, mid, option, cr, profit_known, aov_idx, None, True)
        lines = _offer_lines(cost_draw, option)
        cost_d = _cost_of(lines, option)
        cost = float(cost_d)
        return OptionResult(
            kind=option.kind,
            label=option.label,
            days=days,
            horizon=horizon,
            drivers=tuple(metrics),
            estimable=False,
            basis=basis,
            before=before,
            low=None,
            likely=None,
            high=None,
            build_up=(),
            cost_total=cost_d,
            offers=lines,
            break_even_orders=_be_orders(cost, ppo_be),
            break_even_aov=_be_aov(
                cost, 0.0, 0.0, srcs, aov_idx, before_draw.aov_orders, cr, has_aov
            ),
            notes=tuple(notes),
            ads=ads_eval,
            campaign_spend=option.campaign_spend,
            stale=base.stale,
            margin_basis=base.margin_basis,
            data_through=base.window_end,
            days_with_data=base.days,
            window_days=base.window_days,
            evidence=option.evidence,
        )

    if option.ends and added is not None and added_driver is not None:
        return _bounds_result(
            base, option, srcs, keys, cr, profit_known, aov_idx, added, carriers,
            added_driver, before_draw, before, ppo_be, notes, metrics, basis, days, horizon,
        )  # fmt: skip

    rng = random.Random(seed)
    draws: list[_Draw] = []
    n = max(1, n)
    for _ in range(n):
        eff = _neutral(len(srcs), len(option.offers))
        # owner #116: ONE draw of each offer's upgraders, shared by their uses and their GMV
        ups = [_upgrade_draw(rng, o) for o in option.offers]
        for d, cs in zip(option.drivers, carriers, strict=True):
            if d.basis == "not_estimable":
                continue
            if d.upgrade_of is not None:
                o = option.offers[d.upgrade_of]
                added_gmv = ups[d.upgrade_of] * float(o.upgrade.added if o.upgrade else 0)
                for i in cs:
                    eff.upgrade_gmv[i] += added_gmv
            elif d.added is not None:
                eff.added_idx = cs[0]
                drawn = _draw(rng, d.added.views)
                # a removal (every band end <= 0, P100 B.15) stays a removal; else no negatives
                lower = d.added.views.p90 <= 0
                eff.added_views = min(0.0, drawn) if lower else max(0.0, drawn)
                eff.added_share = _clamp01(_draw(rng, d.added.extra_share))
            elif d.lift is not None:
                m = max(0.0, 1.0 + _draw(rng, d.lift))
                arr = {"views": eff.mv, "ctr": eff.mc, "ctor": eff.mt, "aov": eff.ma}[d.metric]
                for i in cs:
                    arr[i] *= m
        eff.use_shares = [
            _clamp01(_draw(rng, o.use_share) + up) for o, up in zip(option.offers, ups, strict=True)
        ]
        eff.upgrade_shares = list(ups)
        draws.append(_scenario(srcs, eff, option, cr, profit_known, aov_idx, added, True))

    if profit_known and before_draw.profit is not None:
        bp = before_draw.profit
        keyed = [(x.profit - bp) if x.profit is not None else 0.0 for x in draws]
    else:
        keyed = [x.gmv - before_draw.gmv for x in draws]
    ranked = sorted(range(n), key=lambda i: keyed[i])

    def pick(q: float) -> _Draw:
        # 5a (owner #99): the mean of the scenarios ranked within +-5 % of n around ``q``
        lo = max(0, int(round((q - WINDOW) * (n - 1))))
        hi = min(n - 1, int(round((q + WINDOW) * (n - 1))))
        return _mean_draw([draws[ranked[j]] for j in range(lo, hi + 1)])

    d10, d50, d90 = pick(0.10), pick(0.50), pick(0.90)
    likely = d50
    lines = _offer_lines(likely, option)
    cost_d = _cost_of(lines, option)
    cost = float(cost_d)
    d_profit = (
        None
        if likely.profit is None or before_draw.profit is None
        else likely.profit - before_draw.profit
    )
    flagged = _within_noise(base, option, before_draw, d90, days)
    if (d_profit is not None and d_profit < 0) or (likely.profit is not None and likely.profit < 0):
        # F2 (E133): a negative mid profit is a loss and reads as one, never as "trong dao động"
        flagged = tuple(m for m in flagged if m != "profit")
    build_up = (
        ()
        if d_profit is None
        else _build_up(likely, likely.orders - before_draw.orders, d_profit, option)
    )
    return OptionResult(
        kind=option.kind,
        label=option.label,
        days=days,
        horizon=horizon,
        drivers=tuple(metrics),
        estimable=True,
        basis=basis,
        before=before,
        low=_to_scenario(d10, keys),
        likely=_to_scenario(d50, keys),
        high=_to_scenario(d90, keys),
        build_up=build_up,
        cost_total=cost_d,
        offers=lines,
        break_even_orders=_be_orders(cost, ppo_be),
        break_even_aov=_be_aov(
            cost,
            likely.orders_term,
            likely.price_term,
            srcs,
            aov_idx,
            likely.aov_orders,
            cr,
            has_aov,
        ),
        notes=tuple(notes),
        ads=option.ads,
        campaign_spend=option.campaign_spend,
        within_noise=flagged,
        margin_basis=base.margin_basis,
        data_through=base.window_end,
        days_with_data=base.days,
        window_days=base.window_days,
        evidence=option.evidence,
    )


def _bounds_result(
    base: FunnelBase,
    option: OptionInput,
    srcs: list[_Src],
    keys: list[str],
    cr: float | None,
    profit_known: bool,
    aov_idx: set[int],
    added: AddedTraffic,
    carriers: list[list[int]],
    added_driver: DriverEffect,
    before_draw: _Draw,
    before: Scenario,
    ppo_be: float | None,
    notes: list[str],
    metrics: list[Driver],
    basis: Basis,
    days: int,
    horizon: Literal["duration", "first_30_days"],
) -> OptionResult:
    """F6 (owner #121): the columns of an Ads option without draws. Every attributed own-product
    order counts (Δ profit = Δ orders × profit per order − Δ spend); likely = the P50 views at
    the option's cost, low / high = the worst / best of ``option.ends`` (and likely), so the
    range is only the spread of the campaign's own history."""
    idx = carriers[list(option.drivers).index(added_driver)]
    lower = added.views.p90 <= 0  # a removal stays a removal

    def at(views: Decimal, cost: Decimal) -> _Draw:
        eff = _neutral(len(srcs), len(option.offers))
        eff.added_idx = idx[0]
        v = float(views)
        if not added.signed:  # F2's net traffic keeps its sign at every end
            v = min(0.0, v) if lower else max(0.0, v)
        eff.added_views = v
        eff.added_share = _clamp01(float(added.extra_share.p50))
        return _scenario(
            srcs, eff, replace(option, fixed_cost=cost), cr, profit_known, aov_idx, added, True
        )

    def key(x: _Draw) -> float:
        if profit_known and before_draw.profit is not None and x.profit is not None:
            return x.profit - before_draw.profit
        return x.gmv - before_draw.gmv

    likely = at(added.views.p50, option.fixed_cost)
    pool = [likely, *(at(e.views, e.cost) for e in option.ends)]
    d10, d90 = min(pool, key=key), max(pool, key=key)
    lines = _offer_lines(likely, option)
    cost_d = _cost_of(lines, option)
    cost = float(cost_d)
    d_profit = (
        None
        if likely.profit is None or before_draw.profit is None
        else likely.profit - before_draw.profit
    )
    # F2: a change that takes traffic away is judged on how big it is, not on its sign
    shrinking = pool if added.signed and added.views.p50 < 0 else None
    flagged = _within_noise(base, option, before_draw, d90, days, shrinking)
    if (d_profit is not None and d_profit < 0) or (likely.profit is not None and likely.profit < 0):
        flagged = tuple(m for m in flagged if m != "profit")
    build_up = (
        ()
        if d_profit is None
        else _build_up(likely, likely.orders - before_draw.orders, d_profit, option)
    )
    return OptionResult(
        kind=option.kind,
        label=option.label,
        days=days,
        horizon=horizon,
        drivers=tuple(metrics),
        estimable=True,
        basis=basis,
        before=before,
        low=_to_scenario(d10, keys),
        likely=_to_scenario(likely, keys),
        high=_to_scenario(d90, keys),
        build_up=build_up,
        cost_total=cost_d,
        offers=lines,
        break_even_orders=_be_orders(cost, ppo_be),
        break_even_aov=_be_aov(
            cost,
            likely.orders_term,
            likely.price_term,
            srcs,
            aov_idx,
            likely.aov_orders,
            cr,
            any(d.metric == "aov" for d in option.drivers),
        ),  # fmt: skip
        notes=tuple(notes),
        ads=option.ads,
        campaign_spend=option.campaign_spend,
        within_noise=flagged,
        margin_basis=base.margin_basis,
        data_through=base.window_end,
        days_with_data=base.days,
        window_days=base.window_days,
    )


def _within_noise(
    base: FunnelBase,
    option: OptionInput,
    before: _Draw,
    d90: _Draw,
    days: int,
    shrinking: list[_Draw] | None = None,
) -> tuple[str, ...]:
    """F5: the shown metrics (gmv, orders, profit) whose effect P90 is below that metric's period
    noise band (F3, the product's own daily history in its F2 window). The scenarios stay."""
    history = dict(base.daily)
    effects: dict[str, float | None] = {
        "gmv": d90.gmv - before.gmv,
        "orders": d90.orders - before.orders,
        "profit": None
        if d90.profit is None or before.profit is None
        else d90.profit - before.profit,
    }
    if shrinking:  # F2: the largest change of any column, as a size
        for m in effects:
            changes = [_change(x, before, m) for x in shrinking]
            effects[m] = (
                None if any(c is None for c in changes) else max(abs(c or 0) for c in changes)
            )
    return tuple(
        m for m, e in effects.items() if within_noise(e, history.get(m), days, option.kind)
    )


def _change(x: _Draw, before: _Draw, metric: str) -> float | None:
    a, b = getattr(x, metric), getattr(before, metric)
    return None if a is None or b is None else a - b


def _break_even_ppo(
    option: OptionInput, added: AddedTraffic | None, before: _Draw, srcs: list[_Src]
) -> float | None:
    if added is not None:
        return None if added.profit_per_order is None else float(added.profit_per_order)
    if option.profit_per_order_after is not None:
        return float(option.profit_per_order_after)
    if before.profit is None or before.orders <= 0:
        return None
    # P99: today's profit per order over the orders of the days with costs (as ``_prepare``)
    po = sum(s.po for s in srcs if s.p is not None)
    p = sum((s.p or 0.0) for s in srcs if s.p is not None)
    if po > 0:
        return ratio_float("profit_per_order", profit=p, orders=po)
    return ratio_float("profit_per_order", profit=before.profit, orders=before.orders)


def _be_orders(cost: float, ppo: float | None) -> Decimal | None:
    if cost <= 0 or ppo is None or ppo <= 0:
        return None
    return _d(cost / ppo)


def _be_aov(
    cost: float,
    orders_term: float,
    price_term: float,
    srcs: list[_Src],
    aov_idx: set[int],
    orders_after: float,
    cr: float | None,
    has_aov: bool,
) -> Decimal | None:
    if not has_aov or not aov_idx or cr is None or cr <= 0 or orders_after <= 0:
        return None
    o0 = sum(srcs[i].o for i in aov_idx)
    g0 = sum(srcs[i].g for i in aov_idx)
    if o0 <= 0:
        return None
    aov_b = g0 / o0
    need = max(0.0, cost - orders_term - price_term)
    return _d(aov_b + need / (orders_after * cr))


def compare(results: list[OptionResult]) -> list[OptionResult]:
    """Sort by per-30-day delta profit, best first; an unknown profit goes last."""
    from juli_backend.services.shopee_builder.engine.wire import per_30d_profit

    def key(r: OptionResult) -> tuple[int, float]:
        v = per_30d_profit(r)
        return (1, 0.0) if v is None else (0, -float(v))

    return sorted(results, key=key)


__all__ = ["compare", "run"]
