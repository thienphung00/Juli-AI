"""``run_engine``: the pure entry point (rules 1-5, 7). No I/O, no clock, no database."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

from .chain import product_signals, reaches_a, shop_signals
from .conflicts import attach_strategies
from .cost import item_cost_signals, shop_cost_cards
from .inputs import CardKey, EngineInput, EngineResult, ItemSeries, Signal, Skipped
from .values import add, profit_per_gmv

#: ETL-B4: stamps every stored ``bottleneck_signals`` row. Bump it when a rule, a constant or what a
#: Signal carries changes: the deploy backfill (``jobs/bottleneck_signals``) then rewrites the
#: stored end days of the older version, with no manual step.
ENGINE_VERSION = "b4.2"  # b4.2: ETL-B5 t5, (a) leaves out the worst day (D846)


def _tie_key(s: Signal) -> float:
    return s.delta_gmv if s.delta_gmv is not None else s.rank_value


def _rank(signals: list[Signal], share: float, converted: bool) -> list[Signal]:
    """By ΔGMV (a cost signal by its converted value); two cost signals within ``share``
    of each other's Δprofit go in ΔGMV order (note §5, ``SIMILAR_VALUE_SHARE``)."""
    ordered = sorted(signals, key=lambda s: -s.rank_value)
    if not converted:  # profit unknown: funnel first, then cost by Δprofit
        ordered = [s for s in ordered if s.kind == "funnel"] + [
            s for s in sorted(signals, key=lambda s: -s.rank_value) if s.kind == "cost"
        ]
    for i in range(len(ordered) - 1):
        a, b = ordered[i], ordered[i + 1]
        if a.kind == b.kind == "cost" and b.rank_value >= a.rank_value * (1 - share):
            if _tie_key(b) > _tie_key(a):
                ordered[i], ordered[i + 1] = b, a
    return ordered


def _overlaps(inp: EngineInput, series: ItemSeries) -> bool:
    """A baseline window ending inside the current window (needs ``PeriodSums.end_day``)."""
    start = inp.end_day - timedelta(days=inp.window_days - 1)
    return any(w.end_day is not None and w.end_day >= start for w in series.baseline_windows)


def _period_gmv(inp: EngineInput) -> float | None:
    gmv = inp.shop.window.gmv
    return None if gmv is None or gmv <= 0 else float(gmv)


def a_candidate_items(inp: EngineInput) -> tuple[str, ...]:
    """ETL-B5 t5 (D846): the products whose rule 1 reaches (a) on this input (no critical
    signal, at least one (a) candidate), in input order. The caller reads the worst days of
    these products only (``ItemSeries.worst_days``), and none when this is empty (egress, S1)."""
    period_gmv = _period_gmv(inp)
    if period_gmv is None or _overlaps(inp, inp.shop):
        return ()
    return tuple(
        p.item_id
        for p in inp.products
        if p.item_id is not None and not _overlaps(inp, p) and reaches_a(inp, p, period_gmv)
    )


def run_engine(inp: EngineInput) -> EngineResult:
    skipped: list[Skipped] = []
    if _overlaps(inp, inp.shop):
        return EngineResult(
            (), (Skipped(CardKey("shop", None, "baseline"), "baseline_overlaps_window"),)
        )
    kept = []
    for p in inp.products:
        if _overlaps(inp, p):
            skipped.append(
                Skipped(CardKey("product", p.item_id, "baseline"), "baseline_overlaps_window")
            )
        else:
            kept.append(p)
    inp = replace(inp, products=tuple(kept))
    period_gmv = _period_gmv(inp)
    if period_gmv is None:
        return EngineResult((), (Skipped(CardKey("shop", None, "gmv"), "unknown_input"),))
    unavailable = 0
    product_f: list[Signal] = []
    product_c: list[Signal] = []
    for p in inp.products:
        sigs, sk, missing_days = product_signals(inp, p, period_gmv)
        product_f += sigs
        skipped += sk
        unavailable += missing_days
        csigs, csk = item_cost_signals(inp, p, "product", period_gmv)
        product_c += csigs
        skipped += csk
    shop_f, sk = shop_signals(inp, product_f, period_gmv)
    skipped += sk
    shop_c, csk = item_cost_signals(inp, inp.shop, "shop", period_gmv)
    skipped += csk
    shop_c = shop_cost_cards(inp, shop_c, product_c)
    # rule 4 sees every open signal of a product, funnel and cost together
    every = attach_strategies(inp, product_f + shop_f + product_c + shop_c)
    funnel = [s for s in every if s.kind == "funnel"]
    cost = [s for s in every if s.kind == "cost"]
    known = [w for w in inp.shop.baseline_windows if w.profit is not None and w.gmv is not None]
    ppg = profit_per_gmv(add(known)) if known else None
    cost = [s for s in cost if (s.delta_profit or 0) > 0]
    if ppg is not None:
        cost = [replace(s, rank_value=s.rank_value / ppg) for s in cost]
    ranked = _rank(funnel + cost, inp.params.similar_value_share, ppg is not None)
    return EngineResult(tuple(ranked), tuple(skipped), unavailable)
