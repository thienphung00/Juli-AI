"""Rule 5 (ads signal) and the cost signals the owner's dry run defines (ceiling, margin drop)."""

from __future__ import annotations

from dataclasses import replace

from . import profit
from .floors import COST_RATIO, floor_of
from .inputs import CardKey, EngineInput, ItemSeries, Signal, Skipped
from .values import add, metric


def _base(series: ItemSeries) -> object:
    return add(series.baseline_windows) if series.baseline_windows else None


def item_cost_signals(
    inp: EngineInput, series: ItemSeries, level: str, period_gmv: float
) -> tuple[list[Signal], list[Skipped]]:
    out: list[Signal] = []
    skipped: list[Skipped] = []
    w = series.window
    level_ = level
    item = series.item_id

    def key(m: str) -> CardKey:
        return CardKey(level_, item, m)  # type: ignore[arg-type]

    def sig(m: str, path: str, cur: float, ref: float, fl, dp: float) -> Signal:
        return Signal(
            key=key(m),
            path=path,
            kind="cost",
            current=cur,
            reference=ref,
            bound=fl.bound if fl else None,
            sigma=fl.sigma if fl else None,
            drop_pct=(cur - ref) / ref if ref else 0.0,
            delta_gmv=None,
            delta_profit=dp,
            share_of_period_gmv=dp / period_gmv if period_gmv else None,
            rank_value=dp,
        )

    # drift: ads ratio over its own ceiling, Δprofit back to the BASELINE ratio
    cur = metric(w, COST_RATIO["ads_ratio"])
    fl = floor_of(series, "ads_ratio", inp.params, cost=True)
    if cur is None:
        skipped.append(Skipped(key("ads_ratio"), "unknown_input"))
    elif fl is None:
        skipped.append(Skipped(key("ads_ratio"), "insufficient_history"))
    elif cur > fl.bound and w.net_revenue is not None:
        dp = profit.cost_ratio_drift(cur, fl.baseline, float(w.net_revenue))
        if dp is not None and dp >= inp.params.materiality * period_gmv:
            out.append(sig("ads_ratio", "ads_drift", cur, fl.baseline, fl, dp))
    # primary: direct ROAS under break-even (needs no history of its own beyond the margin)
    base = _base(series)
    roas = metric(w, "roas_direct")
    if base is None or roas is None or w.ads_spend is None:
        skipped.append(Skipped(key("ads_roas"), "unknown_input"))
    else:
        be = metric(base, "roas_break_even")  # type: ignore[arg-type]
        margin = metric(base, "margin_contribution")  # type: ignore[arg-type]
        if be is None or margin is None:
            skipped.append(Skipped(key("ads_roas"), "unknown_input"))
        elif roas < be:
            dp = profit.ads_under_break_even(float(w.ads_spend), roas, margin)
            if dp is not None and dp >= inp.params.materiality * period_gmv:
                out.append(sig("ads_roas", "ads_break_even", roas, be, None, dp))
    # product margin drop under its own floor (Discount cost, product level)
    if level == "product":
        fm = _margin_floor(series, inp)
        curm = metric(w, "margin_contribution")
        if curm is not None and fm is not None and curm < fm[1] and w.net_revenue is not None:
            dp = profit.margin_drop(curm, fm[0], float(w.net_revenue))
            if dp is not None and dp >= inp.params.materiality * period_gmv:
                out.append(sig("margin", "cost_drift", curm, fm[0], None, dp))
        rank = profit.product_rank_value(
            next((s.delta_profit for s in out if s.key.metric == "margin"), None),
            next((s.delta_profit for s in out if s.key.metric == "ads_ratio"), None),
        )
        if rank is not None:
            out = [
                replace(s, rank_value=rank) if s.key.metric in ("margin", "ads_ratio") else s
                for s in out
            ]
    return out, skipped


def _margin_floor(series: ItemSeries, inp: EngineInput) -> tuple[float, float] | None:
    from .floors import window_metric  # noqa: PLC0415
    from .values import count_noise, spread  # noqa: PLC0415

    vals = [
        v for w in series.baseline_windows if (v := metric(w, "margin_contribution")) is not None
    ]
    if len(vals) < inp.params.min_windows:
        return None
    base = metric(add(series.baseline_windows), "margin_contribution")
    if base is None:
        return None
    sigma = spread(vals)
    _ = (window_metric, count_noise)
    return base, base - inp.params.z * sigma


def shop_ads_card(
    inp: EngineInput, shop_sigs: list[Signal], product_sigs: list[Signal]
) -> list[Signal]:
    """Rule 3 for Shop Ads cost: shown only for the part the product ads cards don't explain."""
    out: list[Signal] = []
    for s in shop_sigs:
        if s.key.metric != "ads_ratio" or s.delta_profit is None:
            out.append(s)
            continue
        explained = [p.delta_profit or 0.0 for p in product_sigs if p.key.metric == "ads_ratio"]
        share = sum(explained) / s.delta_profit if s.delta_profit else 0.0
        if share >= inp.params.shop_explained_cut:
            continue
        if not explained:
            out.append(s)
            continue
        rest = profit.shop_unexplained(s.delta_profit, explained)
        out.append(
            replace(s, delta_profit=rest, rank_value=rest, explained_share=share, path="shop_card")
        )
    return out
