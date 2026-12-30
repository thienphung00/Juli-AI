"""Rule 1 (the chain), rule 2 (materiality) and rule 3 (shop cards) for the funnel metrics."""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from . import dips
from .floors import FUNNEL, Floor, baseline_value, floor_of, window_metric
from .inputs import CardKey, EngineInput, ItemSeries, Level, PeriodSums, Signal, Skipped
from .strategies import has_shop_level_strategy, strategies_for
from .values import add, count_noise, metric

_COUNT_FIELD = {"views": "views", "ctr": "views", "ctor": "clicks", "aov": "orders"}
_MIN_FIELD = {"views": "views", "clicks": "clicks", "orders": "orders"}
_RATIO_METRICS = ("ctr", "ctor")


def delta_gmv(gmv: float, current: float, reference: float) -> float | None:
    """ΔGMV = current GMV × (reference ÷ current − 1), the other metrics held (note §4)."""
    if current <= 0:
        return None
    return gmv * (reference / current - 1)


def delta_to_reference(
    series: ItemSeries, name: str, current: float, reference: float
) -> float | None:
    """ΔGMV of moving one metric to ``reference``. A known 0 is real (unknown ≠ 0 both ways):
    at 0 the identity gives the GMV from the item's own baseline ratios; ``None`` if it can't."""
    gmv = series.window.gmv
    if gmv is None:
        return None
    if current > 0:
        return delta_gmv(float(gmv), current, reference)
    aov = baseline_value(series.baseline_windows, "aov")
    if aov is None:
        return None
    if name == "ctor" and series.window.clicks is not None:
        return float(series.window.clicks) * reference * aov
    if name == "ctr" and series.window.views is not None:
        ctor = baseline_value(series.baseline_windows, "ctor")
        return None if ctor is None else float(series.window.views) * reference * ctor * aov
    return None


def _gate(series: ItemSeries, name: str, inp: EngineInput) -> str | None:
    """``None`` when the window has the counts to be judged, else the skip reason."""
    field = _COUNT_FIELD[name]
    value = getattr(series.window, field)
    if value is None:
        return "unknown_input"
    need = getattr(inp.params.min_counts.scaled(inp.window_days), field)
    return None if float(value) >= need else "below_min_counts"


def _is_material(value: float | None, period_gmv: float, inp: EngineInput) -> bool:
    return value is not None and abs(value) >= inp.params.materiality * period_gmv


def _peer_ratio(inp: EngineInput, name: str) -> float | None:
    """(b) reference: the shop's ratio of totals over products with sales (D505)."""
    rows = [
        p.window
        for p in inp.products
        if p.window.orders is not None
        and p.window.orders > 0
        and p.window.views is not None
        and p.window.clicks is not None
    ]
    return metric(add(rows), name) if rows else None


def _prior_strength(inp: EngineInput, name: str, mu: float, exclude: str | None = None) -> float:
    """Beta-binomial method of moments over the shop's products with sales (note §8)."""
    pts = []
    for p in inp.products:
        w = p.window
        if p.item_id == exclude:  # the prior comes from the OTHER products
            continue
        if w.orders is None or w.orders <= 0 or w.views is None or w.clicks is None:
            continue
        rate = window_metric(w, name)
        n = float(w.views if name == "ctr" else w.clicks)
        if rate is not None and n > 0:
            pts.append((rate, n))
    if len(pts) < 2:
        return 1e12
    n_bar = sum(n for _, n in pts) / len(pts)
    centre = sum(r * n for r, n in pts) / sum(n for _, n in pts)  # the other products' own mean
    s2 = sum((r - centre) ** 2 for r, _ in pts) / (len(pts) - 1)
    tau2 = s2 - mu * (1 - mu) / n_bar
    if tau2 <= 0:
        return 1e12
    return max(mu * (1 - mu) / tau2 - 1, 0.0)


def _blend(
    inp: EngineInput, series: ItemSeries, name: str, mu: float
) -> tuple[float, float] | None:
    """Credibility blend of the product's own rate and the shop's: (target, n)."""
    rate = window_metric(series.window, name)
    n = series.window.views if name == "ctr" else series.window.clicks
    if rate is None or n is None or n <= 0:
        return None
    m = _prior_strength(inp, name, mu, series.item_id)
    return (float(n) * rate + m * mu) / (float(n) + m), float(n)


def _signal(
    inp: EngineInput,
    level: Level,
    series: ItemSeries,
    name: str,
    path: str,
    ref: float,
    fl: Floor | None,
    dgmv: float,
    period_gmv: float,
    notes: tuple[str, ...] = (),
) -> Signal:
    cur = window_metric(series.window, FUNNEL[name][0])
    assert cur is not None  # callers judge only a known current value
    return Signal(
        key=CardKey(level, series.item_id, name),
        path=path,
        kind="funnel",
        current=cur,
        reference=ref,
        bound=fl.bound if fl else None,
        sigma=fl.sigma if fl else None,
        drop_pct=(ref - cur) / ref if ref else 0.0,
        delta_gmv=dgmv,
        delta_profit=None,  # funnel signals carry ΔGMV only (owner, Q227 answer)
        share_of_period_gmv=dgmv / period_gmv if period_gmv else None,
        notes=notes,
        rank_value=dgmv,
    )


@dataclass
class _Rule1:
    """One product's rule 1 up to the choice: critical signals, (a) candidates, (b) context."""

    critical: list[Signal] = field(default_factory=list)
    a_cands: list[Signal] = field(default_factory=list)
    b_ctx: list[tuple[str, float, Floor | None]] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)


def _rule1(inp: EngineInput, series: ItemSeries, period_gmv: float) -> _Rule1:
    params = inp.params
    out = _Rule1()
    critical, a_cands, b_ctx, skipped = out.critical, out.a_cands, out.b_ctx, out.skipped
    for name, (mid, _) in FUNNEL.items():
        key = CardKey("product", series.item_id, name)
        reason = _gate(series, name, inp)
        if reason:
            skipped.append(Skipped(key, reason))
            continue
        cur = window_metric(series.window, mid)
        if cur is None:
            skipped.append(Skipped(key, "unknown_input"))
            continue
        fl = floor_of(series, name, params)
        if fl is None:
            if name in _RATIO_METRICS:
                b_ctx.append((name, cur, None))
            else:
                skipped.append(Skipped(key, "insufficient_history"))
            continue
        d = delta_to_reference(series, name, cur, fl.baseline)
        if d is None and cur < fl.baseline:
            skipped.append(Skipped(key, "not_evaluable"))
        elif d is not None and cur < fl.bound:
            if _is_material(d, period_gmv, inp):
                critical.append(
                    _signal(
                        inp, "product", series, name, "critical", fl.baseline, fl, d, period_gmv
                    )
                )
        elif d is not None and cur < fl.baseline and _is_material(d, period_gmv, inp):
            a_cands.append(
                _signal(inp, "product", series, name, "a", fl.baseline, fl, d, period_gmv)
            )
        if name in _RATIO_METRICS:
            b_ctx.append((name, cur, fl))
    return out


def reaches_a(inp: EngineInput, series: ItemSeries, period_gmv: float) -> bool:
    """Rule 1 of this product would pick from (a) candidates: no critical signal, at least one
    (a) candidate. The caller reads per-day sums only for these products (egress, S1)."""
    if series.window.gmv is None:
        return False
    r = _rule1(inp, series, period_gmv)
    return not r.critical and bool(r.a_cands)


def _one_day_dip(
    inp: EngineInput, series: ItemSeries, sig: Signal, period_gmv: float
) -> bool | None:
    """D846: the (a) gap does not survive leaving out the window's worst day (``True``: drop
    the candidate). ``None``: per-day sums unavailable (edge 5); fewer than 3 days: ``False``
    (edge 2, the check does not apply)."""
    loo = dips.leave_one_out(series, sig.key.metric)
    if loo.status == "unavailable":
        return None
    if loo.status == "too_few_days" or loo.value is None:
        return False
    if loo.value >= sig.reference:
        return True
    d = delta_to_reference(series, sig.key.metric, loo.value, sig.reference)
    return not _is_material(d, period_gmv, inp)


def product_signals(
    inp: EngineInput, series: ItemSeries, period_gmv: float
) -> tuple[list[Signal], list[Skipped], int]:
    """Rule 1 for one product: critical, else (a) if material and not a single-day dip (D846),
    else (b). The third value counts (a) candidates whose single-day check was unavailable."""
    params = inp.params
    if series.window.gmv is None:
        skipped = [Skipped(CardKey("product", series.item_id, n), "unknown_input") for n in FUNNEL]
        return [], skipped, 0
    r = _rule1(inp, series, period_gmv)
    critical, b_ctx, skipped = r.critical, r.b_ctx, r.skipped
    if critical:
        return critical, skipped, 0
    a_cands: list[Signal] = []
    unavailable = 0
    for sig in r.a_cands:
        dip = _one_day_dip(inp, series, sig, period_gmv)
        unavailable += dip is None
        if not dip:
            a_cands.append(sig)
    if a_cands:
        return [max(a_cands, key=lambda s: s.rank_value)], skipped, unavailable
    b_cands: list[Signal] = []
    for name, cur, fl in b_ctx:
        ref = _peer_ratio(inp, name)
        if ref is None:
            skipped.append(Skipped(CardKey("product", series.item_id, name), "no_reference"))
            continue
        if cur >= ref:
            continue
        notes: tuple[str, ...] = ()
        path = "b"
        if fl is None:  # thin: the credibility blend, only outside the noise band
            blend = _blend(inp, series, name, ref)
            if blend is None:
                skipped.append(Skipped(CardKey("product", series.item_id, name), "not_evaluable"))
                continue
            ref, n = blend
            if cur >= ref - params.z * count_noise(ref, n):
                continue
            path, notes = "thin_b", ("uses_blend",)
        d = delta_to_reference(series, name, cur, ref)
        if d is None:
            skipped.append(Skipped(CardKey("product", series.item_id, name), "not_evaluable"))
        elif _is_material(d, period_gmv, inp):
            b_cands.append(
                _signal(inp, "product", series, name, path, ref, fl, d, period_gmv, notes)
            )
    return ([max(b_cands, key=lambda s: s.rank_value)] if b_cands else []), skipped, unavailable


def shop_signals(
    inp: EngineInput, product_sigs: list[Signal], period_gmv: float
) -> tuple[list[Signal], list[Skipped]]:
    """Rule 3: a shop card only for the part the product cards on the same metric don't explain."""
    params = inp.params
    shop = inp.shop
    out: list[Signal] = []
    skipped: list[Skipped] = []
    if shop.window.gmv is None:
        return [], [Skipped(CardKey("shop", None, "gmv"), "unknown_input")]
    for name, (mid, _) in FUNNEL.items():
        key = CardKey("shop", None, name)
        reason = _gate(shop, name, inp)
        if reason:
            skipped.append(Skipped(key, reason))
            continue
        cur = window_metric(shop.window, mid)
        fl = floor_of(shop, name, params)
        if cur is None:
            skipped.append(Skipped(key, "unknown_input"))
            continue
        if fl is None:
            skipped.append(Skipped(key, "insufficient_history"))
            continue
        d = delta_to_reference(shop, name, cur, fl.baseline)
        if cur >= fl.bound:
            continue
        if d is None:
            skipped.append(Skipped(key, "not_evaluable"))
            continue
        if not _is_material(d, period_gmv, inp):
            continue
        explained = sum(s.delta_gmv or 0.0 for s in product_sigs if s.key.metric == name)
        share = explained / d if d else 0.0
        if share >= params.shop_explained_cut:
            continue
        if has_shop_level_strategy(name):
            sig = _signal(
                inp, "shop", shop, name, "shop_card", fl.baseline, fl, d - explained, period_gmv
            )
            out.append(
                replace(
                    sig,
                    explained_share=share,
                    strategies=strategies_for(name, inp.platform, shop_only=True),
                )
            )
        elif name == "ctr":
            red = _lowest_ctr_product(inp, product_sigs, cur, period_gmv)
            if red is not None:
                out.append(red)
    return out, skipped


def _lowest_ctr_product(
    inp: EngineInput, product_sigs: list[Signal], shop_ctr: float, period_gmv: float
) -> Signal | None:
    """CTR has no shop-level strategy: the card goes to the lowest-CTR product (rule 3, note §9)."""
    params = inp.params
    taken = {s.key.item_id for s in product_sigs if s.key.metric == "ctr"}
    best: tuple[float, ItemSeries, float] | None = None
    for p in inp.products:
        if p.item_id in taken or _gate(p, "ctr", inp):
            continue
        cur = window_metric(p.window, "ctr")
        if cur is None or p.window.gmv is None:
            continue
        if cur >= shop_ctr - params.z * count_noise(shop_ctr, float(p.window.views or 0)):
            continue
        d = delta_to_reference(p, "ctr", cur, shop_ctr)
        if d is None or not _is_material(d, period_gmv, inp):
            continue
        if best is None or cur < best[0]:
            best = (cur, p, d)
    if best is None:
        return None
    return _signal(
        inp, "product", best[1], "ctr", "shop_redirect", shop_ctr, None, best[2], period_gmv
    )


__all__ = ["PeriodSums", "delta_gmv", "product_signals", "reaches_a", "shop_signals"]
