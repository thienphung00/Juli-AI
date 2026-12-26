"""Rule 5 (ads signal) and the cost signals of the catalog (design note §6.2).

Ads drift and ROAS under break-even (shop and product), the product margin drop, and ETL-B3's
rows: Shop · Affiliate (commission ratio over its ceiling while affiliate orders don't grow,
D688 3), Product · Affiliate (commission rate >= margin before commission), Shop · Discount
(offers ratio over its ceiling) and Product · Discount's second half (price after discounts under
the floor, D688 2). Every ratio is a registry id (``values.metric``); every Δprofit a ``profit``
function. Unknown input gives ``Skipped``, never a signal.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from . import profit
from .floors import COST_CEILING, Floor, baseline_value, floor_of
from .inputs import CardKey, EngineInput, ItemSeries, Level, Signal, Skipped
from .strategies import strategies_for
from .values import metric, spread

#: D688 (1): Shopee's per-product direct ads GMV counts PLACED orders, as reported; the ROAS
#: signal names that basis (break-even comes from the confirmed margin)
ROAS_BASIS_NOTE = "roas_basis:placed"
KeyFn = Callable[[str], CardKey]
SigFn = Callable[[str, str, float, float, Floor | None, float], Signal]
MaterialFn = Callable[[float | None], bool]

#: rule 3 for cost (design note §9): a shop cost metric -> the product metrics that explain it
EXPLAINED_BY: dict[str, tuple[str, ...]] = {
    "ads_ratio": ("ads_ratio",),
    "affiliate_ratio": ("affiliate_rate",),
    "offers_ratio": ("margin", "price_floor"),
}


def item_cost_signals(
    inp: EngineInput, series: ItemSeries, level: Level, period_gmv: float
) -> tuple[list[Signal], list[Skipped]]:
    out: list[Signal] = []
    skipped: list[Skipped] = []
    w = series.window
    item = series.item_id

    def key(m: str) -> CardKey:
        return CardKey(level, item, m)

    def sig(m: str, path: str, cur: float, ref: float, fl: Floor | None, dp: float) -> Signal:
        notes = (ROAS_BASIS_NOTE,) if m == "ads_roas" else ()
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
            notes=notes,
        )

    def material(dp: float | None) -> bool:
        return dp is not None and dp >= inp.params.materiality * period_gmv

    # drift: ads ratio over its own ceiling, Δprofit back to the BASELINE ratio
    cur = metric(w, COST_CEILING["ads_ratio"])
    fl = floor_of(series, "ads_ratio", inp.params, cost=True)
    if cur is None:
        skipped.append(Skipped(key("ads_ratio"), "unknown_input"))
    elif fl is None:
        skipped.append(Skipped(key("ads_ratio"), "insufficient_history"))
    elif cur > fl.bound and w.net_revenue is not None:
        dp = profit.cost_ratio_drift(cur, fl.baseline, float(w.net_revenue))
        if dp is not None and dp >= inp.params.materiality * period_gmv:
            out.append(sig("ads_ratio", "ads_drift", cur, fl.baseline, fl, dp))
    # primary: direct ROAS under break-even, from the BASELINE margin (needs no history of its own)
    roas = metric(w, "roas_direct")
    be = baseline_value(series.baseline_windows, "roas_break_even")
    margin = baseline_value(series.baseline_windows, "margin_contribution")
    if roas is None or w.ads_spend is None or be is None or margin is None:
        skipped.append(Skipped(key("ads_roas"), "unknown_input"))
    elif roas < be:
        dp = profit.ads_under_break_even(float(w.ads_spend), roas, margin)
        if dp is not None and dp >= inp.params.materiality * period_gmv:
            out.append(sig("ads_roas", "ads_break_even", roas, be, None, dp))
    if level == "shop":
        out += _shop_affiliate(inp, series, key, sig, material, skipped)
        out += _shop_offers(inp, series, key, sig, material, skipped)
    # product margin drop under its own floor (Discount cost, product level)
    if level == "product":
        out += _product_affiliate(series, key, sig, material, skipped)
        out += _product_floor(series, key, sig, material, skipped)
        fm = _margin_floor(series, inp)
        curm = metric(w, "margin_contribution")
        if curm is not None and fm is not None and curm < fm[1] and w.net_revenue_known is not None:
            # the registry margin is contribution ÷ net_revenue_known: its own denominator
            dp = profit.margin_drop(curm, fm[0], float(w.net_revenue_known))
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


def _over_ceiling(
    inp: EngineInput, series: ItemSeries, name: str, key: KeyFn, skipped: list[Skipped]
) -> tuple[float, Floor] | None:
    """(current ratio, its ceiling) when over the ceiling; unknown or thin history -> Skipped."""
    cur = metric(series.window, COST_CEILING[name])
    fl = floor_of(series, name, inp.params, cost=True)
    if cur is None:
        skipped.append(Skipped(key(name), "unknown_input"))
    elif fl is None:
        skipped.append(Skipped(key(name), "insufficient_history"))
    elif cur > fl.bound:
        return cur, fl
    return None


def _shop_affiliate(
    inp: EngineInput,
    series: ItemSeries,
    key: KeyFn,
    sig: SigFn,
    material: MaterialFn,
    skipped: list[Skipped],
) -> list[Signal]:
    """Shop · Affiliate (D688 3): commission ratio over its ceiling AND affiliate orders at or
    below their baseline (the mean of the baseline windows' totals); orders unknown -> Skipped."""
    hit = _over_ceiling(inp, series, "affiliate_ratio", key, skipped)
    if hit is None:
        return []
    cur, fl = hit
    w = series.window
    known = [b.affiliate_orders for b in series.baseline_windows if b.affiliate_orders is not None]
    if w.affiliate_orders is None or not known or w.net_revenue is None:
        skipped.append(Skipped(key("affiliate_ratio"), "unknown_input"))
        return []
    if len(known) < inp.params.min_windows:
        skipped.append(Skipped(key("affiliate_ratio"), "insufficient_history"))
        return []
    if float(w.affiliate_orders) > float(sum(known)) / len(known):
        return []  # affiliate orders grew: the commission buys sales
    dp = profit.cost_ratio_drift(cur, fl.baseline, float(w.net_revenue))
    if dp is None or not material(dp):
        return []
    s = sig("affiliate_ratio", "affiliate_drift", cur, fl.baseline, fl, dp)
    return [replace(s, strategies=strategies_for("affiliate_ratio", inp.platform, shop_only=True))]


def _shop_offers(
    inp: EngineInput,
    series: ItemSeries,
    key: KeyFn,
    sig: SigFn,
    material: MaterialFn,
    skipped: list[Skipped],
) -> list[Signal]:
    """Shop · Discount: promo + voucher + combo cost (registry ``cost_offers_pct``) over its
    ceiling; Δprofit back to the baseline ratio on net revenue."""
    hit = _over_ceiling(inp, series, "offers_ratio", key, skipped)
    if hit is None:
        return []
    if series.window.net_revenue is None:  # as Shop · Affiliate: unknown, never silent
        skipped.append(Skipped(key("offers_ratio"), "unknown_input"))
        return []
    cur, fl = hit
    dp = profit.cost_ratio_drift(cur, fl.baseline, float(series.window.net_revenue))
    if dp is None or not material(dp):
        return []
    s = sig("offers_ratio", "cost_drift", cur, fl.baseline, fl, dp)
    return [replace(s, strategies=strategies_for("offers_ratio", inp.platform, shop_only=True))]


def _product_affiliate(
    series: ItemSeries, key: KeyFn, sig: SigFn, material: MaterialFn, skipped: list[Skipped]
) -> list[Signal]:
    """Product · Affiliate: the commission rate (registry ``channel_cost_pct_affiliate``, on the
    affiliate share of net revenue) at or above the margin before commission
    (``margin_contribution``: contribution is before ads and commission). Worth the affiliate
    channel's loss."""
    w = series.window
    if w.affiliate_gmv is not None and w.affiliate_gmv == 0:
        return []  # no affiliate sale in the window: nothing to judge
    rate = metric(w, "channel_cost_pct_affiliate")
    margin = metric(w, "margin_contribution")
    loss = metric(w, "channel_profit_affiliate")
    if rate is None or margin is None or loss is None:
        skipped.append(Skipped(key("affiliate_rate"), "unknown_input"))
        return []
    if rate < margin:
        return []
    dp = profit.channel_loss(loss)
    if dp is None or not material(dp):
        return []
    return [sig("affiliate_rate", "affiliate_loss", rate, margin, None, dp)]


def _product_floor(
    series: ItemSeries, key: KeyFn, sig: SigFn, material: MaterialFn, skipped: list[Skipped]
) -> list[Signal]:
    """Product · Discount, second half (D688 2): a SKU sells under its floor price. Worth
    Σ (floor − price after discounts) × that SKU's units in the window; a SKU under its floor
    with units unknown -> Skipped (never GMV-scaled)."""
    skus = series.sku_prices
    if not skus:
        skipped.append(Skipped(key("price_floor"), "unknown_input"))
        return []
    under = [s for s in skus if s.price < s.floor]
    if not under:
        return []
    if any(s.units is None for s in under):
        skipped.append(Skipped(key("price_floor"), "unknown_input"))
        return []
    dp = profit.floor_shortfall(
        [(float(s.floor), float(s.price), float(s.units or 0)) for s in under]
    )
    gap = min(float(s.price - s.floor) for s in skus)
    if dp is None or not material(dp):
        return []
    return [sig("price_floor", "below_floor", gap, 0.0, None, dp)]


def _margin_floor(series: ItemSeries, inp: EngineInput) -> tuple[float, float] | None:
    """(baseline margin, its floor) from the product's own windows that state the margin."""
    vals = [
        v for w in series.baseline_windows if (v := metric(w, "margin_contribution")) is not None
    ]
    base = baseline_value(series.baseline_windows, "margin_contribution")
    if len(vals) < inp.params.min_windows or base is None:
        return None
    return base, base - inp.params.z * spread(vals)


def shop_cost_cards(
    inp: EngineInput, shop_sigs: list[Signal], product_sigs: list[Signal]
) -> list[Signal]:
    """Rule 3 for cost: a Shop cost card is shown only for the part the product cards on the
    metrics that explain it (``EXPLAINED_BY``) don't explain."""
    out: list[Signal] = []
    for s in shop_sigs:
        by = EXPLAINED_BY.get(s.key.metric)
        if by is None or s.delta_profit is None:
            out.append(s)
            continue
        explained = [p.delta_profit or 0.0 for p in product_sigs if p.key.metric in by]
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


#: the B1 name (rule 3 was Ads only); the same function
shop_ads_card = shop_cost_cards
