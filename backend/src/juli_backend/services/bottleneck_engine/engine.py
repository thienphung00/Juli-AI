"""``run_engine``: the pure entry point (rules 1-5, 7). No I/O, no clock, no database."""

from __future__ import annotations

from dataclasses import replace

from .chain import product_signals, shop_signals
from .conflicts import attach_strategies
from .cost import item_cost_signals, shop_ads_card
from .inputs import EngineInput, EngineResult, Signal, Skipped
from .values import add, profit_per_gmv


def _tie_key(s: Signal) -> float:
    return s.delta_gmv if s.delta_gmv is not None else s.rank_value


def _rank(signals: list[Signal], share: float, converted: bool) -> list[Signal]:
    """By ΔGMV (a cost signal by its converted value); two cost signals within ``share``
    of each other's Δprofit go in ΔGMV order (note §5, ``SIMILAR_VALUE_SHARE``)."""
    ordered = sorted(signals, key=lambda s: -s.rank_value)
    if not converted:  # profit unknown: funnel first, then cost by Δprofit
        ordered = [s for s in ordered if s.kind == "funnel"] + [
            s for s in sorted(signals, key=lambda s: -(s.delta_profit or 0)) if s.kind == "cost"
        ]
    for i in range(len(ordered) - 1):
        a, b = ordered[i], ordered[i + 1]
        if a.kind == b.kind == "cost" and (b.delta_profit or 0) >= (a.delta_profit or 0) * (
            1 - share
        ):
            if _tie_key(b) > _tie_key(a):
                ordered[i], ordered[i + 1] = b, a
    return ordered


def run_engine(inp: EngineInput) -> EngineResult:
    skipped: list[Skipped] = []
    period_gmv_raw = inp.shop.window.gmv
    if period_gmv_raw is None or period_gmv_raw <= 0:
        from .inputs import CardKey  # noqa: PLC0415

        return EngineResult((), (Skipped(CardKey("shop", None, "gmv"), "unknown_input"),))
    period_gmv = float(period_gmv_raw)
    product_f: list[Signal] = []
    product_c: list[Signal] = []
    for p in inp.products:
        sigs, sk = product_signals(inp, p, period_gmv)
        product_f += sigs
        skipped += sk
        csigs, csk = item_cost_signals(inp, p, "product", period_gmv)
        product_c += csigs
        skipped += csk
    shop_f, sk = shop_signals(inp, product_f, period_gmv)
    skipped += sk
    shop_c, csk = item_cost_signals(inp, inp.shop, "shop", period_gmv)
    skipped += csk
    shop_c = shop_ads_card(inp, shop_c, product_c)
    funnel = attach_strategies(inp, product_f + shop_f)
    cost = attach_strategies(inp, product_c + shop_c)
    ppg = profit_per_gmv(add(inp.shop.baseline_windows)) if inp.shop.baseline_windows else None
    cost = [s for s in cost if (s.delta_profit or 0) > 0]
    if ppg is not None:
        cost = [replace(s, rank_value=(s.delta_profit or 0) / ppg) for s in cost]
    ranked = _rank(funnel + cost, inp.params.similar_value_share, ppg is not None)
    return EngineResult(tuple(ranked), tuple(skipped))
