"""ETL-B1: the pure bottleneck engine (spec G-1217-bottleneck-engine v3 §6.1, §9).

Fixtures are synthetic round numbers: they reproduce the SHAPE of the design note's worked
examples (floor arithmetic, shop card under 50 % explained, the 97 % counter-example, the cost
overlap), never a client figure. The engine takes plain rows and returns signals: no database.
"""

from __future__ import annotations

import ast
import statistics
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from juli_backend.services import bottleneck_engine as be
from juli_backend.services.bottleneck_engine import (
    EngineInput,
    EngineParams,
    ItemSeries,
    PeriodSums,
    profit,
    run_engine,
)
from juli_backend.services.bottleneck_engine.conflicts import attach_strategies
from juli_backend.services.bottleneck_engine.floors import baseline_value, floor_of
from juli_backend.services.bottleneck_engine.inputs import CardKey, Platform, Signal
from juli_backend.services.bottleneck_engine.strategies import all_rows, strategies_for
from tests.support.single_day_dips import worst_days

D = Decimal
END = date(2026, 12, 20)


def ps(views=None, clicks=None, orders=None, aov=None, **extra) -> PeriodSums:
    gmv = None if orders is None or aov is None else D(orders) * D(aov)

    def f(v):
        return None if v is None else D(v)

    return PeriodSums(
        views=f(views),
        clicks=f(clicks),
        orders=f(orders),
        gmv=gmv,
        **{k: f(v) for k, v in extra.items()},
    )


def baseline(views, clicks, orders, aov, *, n=12, wobble=0.0, **extra) -> tuple[PeriodSums, ...]:
    """n rolling windows around the same ratios; ``wobble`` varies the volume window to window."""
    out = []
    for i in range(n):
        k = 1 + wobble * (1 if i % 2 else -1)
        out.append(ps(views * k, clicks * k, orders * k, aov, **extra))
    return tuple(out)


def item(item_id, window: PeriodSums, base: tuple[PeriodSums, ...]) -> ItemSeries:
    return ItemSeries(item_id, window, base)


def run(
    shop: ItemSeries, products=(), days=7, platform: Platform = "shopee", params=None
) -> be.EngineResult:
    return run_engine(
        EngineInput(platform, days, END, shop, tuple(products), params or EngineParams())
    )


FLAT_SHOP = item(
    None, ps(100_000, 20_000, 2_000, 500), baseline(100_000, 20_000, 2_000, 500)
)  # GMV 1,000,000


def metrics(res, kind="funnel_signals"):
    return {(s.key.item_id, s.key.metric, s.path) for s in getattr(res, kind)}


# ---- B1-1 floor ---------------------------------------------------------------------------
def test_floor_is_baseline_minus_1_28_sigma_with_count_noise_for_a_ratio():
    # baseline CTOR 5 % in every window (no spread), 500 clicks this window: noise only
    series = item("p", ps(5_000, 500, 17, 100_000), baseline(5_000, 500, 25, 100_000))
    fl = floor_of(series, "ctor", EngineParams())
    assert fl is not None
    assert fl.baseline == pytest.approx(0.05)
    assert fl.sigma == pytest.approx((0.05 * 0.95 / 500) ** 0.5)  # 0.97 points
    assert fl.bound == pytest.approx(0.0375, abs=1e-4)  # note §3 arithmetic, synthetic


def test_sigma_is_the_larger_of_rolling_spread_and_count_noise_and_views_use_spread_only():
    windows = tuple(ps(v, 500, 25, 100) for v in (4_000, 6_000) * 6)
    series = item("p", ps(3_900, 500, 25, 100), windows)
    fl = floor_of(series, "views", EngineParams())
    spread = statistics.stdev([4_000.0, 6_000.0] * 6)
    assert fl.baseline == pytest.approx(5_000) and fl.sigma == pytest.approx(spread)
    assert fl.bound == pytest.approx(5_000 - 1.28 * spread)
    # a ratio with a huge observed spread takes the spread, not the noise
    noisy = tuple(ps(10_000, 1_000, o, 100) for o in (20, 80) * 6)
    fl = floor_of(item("p", ps(10_000, 1_000, 50, 100), noisy), "ctor", EngineParams())
    assert fl.sigma == pytest.approx(statistics.stdev([0.02, 0.08] * 6))


def test_baseline_is_ratio_of_totals_not_mean_of_ratios():
    windows = (ps(1_000, 100, 10, 100), ps(1_000, 900, 90, 100))  # CTOR 10 % and 10 %
    assert baseline_value(windows, "ctor") == pytest.approx(0.10)
    windows = (ps(1_000, 100, 50, 100), ps(1_000, 900, 90, 100))  # 50 % and 10 %: totals 14 %
    assert baseline_value(windows, "ctor") == pytest.approx(140 / 1000)


def test_cost_has_a_ceiling_above_the_baseline():
    wins = tuple(PeriodSums(net_revenue=D(1000), ads_spend=D(a)) for a in (190, 210) * 6)
    series = ItemSeries("p", PeriodSums(net_revenue=D(1000), ads_spend=D(300)), wins)
    fl = floor_of(series, "ads_ratio", EngineParams(), cost=True)
    assert fl.baseline == pytest.approx(0.20) and fl.bound > fl.baseline
    assert fl.bound == pytest.approx(0.2 + 1.28 * statistics.stdev([0.19, 0.21] * 6))


def test_fewer_than_six_windows_gives_no_floor():
    series = item("p", ps(5_000, 500, 17, 100), baseline(5_000, 500, 25, 100, n=5))
    assert floor_of(series, "ctor", EngineParams()) is None


# ---- B1-2 funnel identity -----------------------------------------------------------------
def test_funnel_identity_and_delta_gmv_from_sums():
    # views x CTR x CTOR = orders; orders x AOV = GMV; ratios come from sums
    w = ps(5_000, 500, 17, 100)
    from juli_backend.services.bottleneck_engine.values import metric

    ctr, ctor, aov = metric(w, "ctr"), metric(w, "ctor"), metric(w, "aov")
    assert 5_000 * ctr * ctor == pytest.approx(17) and 17 * aov == pytest.approx(1_700)
    prod = item("p", ps(5_000, 500, 17, 100_000), baseline(5_000, 500, 25, 100_000))
    res = run(FLAT_SHOP, [prod])
    sig = next(s for s in res.funnel_signals if s.key.metric == "ctor")
    assert sig.delta_gmv == pytest.approx(5_000 * ctr * 0.05 * 100_000 - 17 * 100_000)


# ---- B1-3 chain ---------------------------------------------------------------------------
def prod(item_id, w, base):
    return item(item_id, w, base)


BASE_P = baseline(1_000, 200, 40, 1_000)  # CTR 20 %, CTOR 20 %, AOV 1,000


def test_critical_beats_everything_and_is_a_signal():
    p = prod("a", ps(1_000, 200, 20, 1_000), BASE_P)  # CTOR 20 % -> 10 %
    res = run(FLAT_SHOP, [p])
    assert metrics(res) == {("a", "ctor", "critical")}


def test_a_is_the_biggest_material_drop_inside_the_floor():
    # CTOR 18 % vs 20 %: above the floor (0.164), below baseline: path (a)
    p = prod("a", ps(1_000, 200, 36, 100_000), baseline(1_000, 200, 40, 100_000))
    res = run(FLAT_SHOP, [p])
    assert metrics(res) == {("a", "ctor", "a")}


def test_b_fallback_is_the_gap_to_the_shop_ratio_of_totals_over_products_with_sales():
    own = baseline(1_000, 200, 40, 100_000)
    on_baseline = prod("flat", ps(1_000, 200, 40, 100_000), own)  # no drop vs itself
    low = prod("low", ps(1_000, 200, 40, 100_000), baseline(1_000, 200, 40, 100_000))
    strong = prod("strong", ps(1_000, 400, 120, 100_000), baseline(1_000, 400, 120, 100_000))
    nosale = prod("nosale", ps(1_000, 900, 0, 100_000), baseline(1_000, 900, 0, 100_000))
    res = run(FLAT_SHOP, [on_baseline, low, strong, nosale])
    got = {(i, m, p) for i, m, p in metrics(res)}
    # peer CTR = 800 clicks / 3000 views over the products with sales (nosale excluded)
    assert ("flat", "ctr", "b") in got and ("low", "ctr", "b") in got
    assert not any(i == "nosale" for i, _, _ in got) and not any(i == "strong" for i, _, _ in got)
    ctor = next(s for s in res.funnel_signals if s.key.item_id == "low" and s.key.metric == "ctr")
    assert ctor.reference == pytest.approx(800 / 3_000)


def test_thin_product_uses_the_blend_and_only_outside_the_noise_band():
    shop_products = [
        prod("s1", ps(10_000, 2_000, 400, 100_000), baseline(10_000, 2_000, 400, 100_000)),
        prod("s2", ps(10_000, 2_000, 400, 100_000), baseline(10_000, 2_000, 400, 100_000)),
        prod("s3", ps(10_000, 2_000, 400, 100_000), baseline(10_000, 2_000, 400, 100_000)),
    ]
    far = prod("thin", ps(2_000, 400, 20, 100_000), baseline(2_000, 400, 20, 100_000, n=3))
    near = prod("thin2", ps(2_000, 400, 77, 100_000), baseline(2_000, 400, 77, 100_000, n=3))
    res = run(FLAT_SHOP, shop_products + [far, near])
    paths = {(s.key.item_id, s.key.metric): s for s in res.funnel_signals}
    assert (
        paths[("thin", "ctor")].path == "thin_b" and "uses_blend" in paths[("thin", "ctor")].notes
    )
    assert ("thin2", "ctor") not in paths  # inside the noise band of the blended target
    assert any(k.key.item_id == "thin" and k.reason == "insufficient_history" for k in res.skipped)


def test_blend_sits_between_the_product_rate_and_the_shop_rate():
    from juli_backend.services.bottleneck_engine import chain

    shop_products = [
        prod(f"s{i}", ps(10_000, 2_000, o, 100_000), baseline(10_000, 2_000, o, 100_000))
        for i, o in enumerate((300, 500, 400, 600))
    ]
    thin = prod("thin", ps(2_000, 400, 20, 100_000), baseline(2_000, 400, 20, 100_000, n=3))
    inp = EngineInput("shopee", 7, END, FLAT_SHOP, tuple(shop_products + [thin]))
    peer = chain._peer_ratio(inp, "ctor")
    target, n = chain._blend(inp, thin, "ctor", peer)
    assert n == 400 and 20 / 400 < target < peer
    # a shop whose products all look alike gives the product no room of its own: the shop value
    same = [
        prod(f"s{i}", ps(10_000, 2_000, 400, 100_000), baseline(10_000, 2_000, 400, 100_000))
        for i in range(3)
    ]
    inp = EngineInput("shopee", 7, END, FLAT_SHOP, tuple(same + [thin]))
    target, _ = chain._blend(inp, thin, "ctor", chain._peer_ratio(inp, "ctor"))
    assert target == pytest.approx(chain._peer_ratio(inp, "ctor"), abs=1e-6)


# ---- B1-4 materiality ---------------------------------------------------------------------
@pytest.mark.parametrize(
    ("shop_gmv", "shown"), [(2_002_000, False), (2_000_000, True), (1_998_000, True)]
)
def test_materiality_is_one_percent_of_the_period_gmv(shop_gmv, shown):
    # the critical CTOR is worth 20,000 (gmv 20,000 x (0.2 / 0.1 - 1))
    aov = shop_gmv // 2_000
    shop = item(None, ps(100_000, 20_000, 2_000, aov), baseline(100_000, 20_000, 2_000, aov))
    p = prod("a", ps(1_000, 200, 20, 1_000), BASE_P)
    res = run(shop, [p])
    assert bool(res.funnel_signals) is shown


# ---- S2 one-day blip (design note §11f) -------------------------------------------------------
# §11f S2: "One-day blip (noise) | D0 metric under its floor for one day only, but the 7-day
# window stays above it | no card". §11e filter 2: "a 7-day window already smooths each day".
#: six ordinary days (CTOR 20 %) and one day at 15 %: that day alone is under its own floor
BLIP_DAYS = [(1_000, 200, 40)] * 6 + [(1_000, 200, 30)]


def _blip_window(aov: int) -> PeriodSums:
    return ps(*(sum(d[i] for d in BLIP_DAYS) for i in range(3)), aov)


def test_s2_a_one_day_blip_under_the_floor_leaves_the_window_above_it_and_gives_no_card():
    day = prod("a", ps(*BLIP_DAYS[-1], 500), baseline(*BLIP_DAYS[0], 500))
    day_floor = floor_of(day, "ctor", EngineParams())
    assert day_floor is not None and 30 / 200 < day_floor.bound  # the day IS under its floor
    p = prod("a", _blip_window(500), baseline(7_000, 1_400, 280, 500))
    window_floor = floor_of(p, "ctor", EngineParams())
    assert window_floor is not None and 270 / 1_400 > window_floor.bound  # the window is not
    res = run(FLAT_SHOP, [p])
    assert [s for s in res.signals if s.key.item_id == "a"] == []


def test_s2_a_material_one_day_blip_gives_no_card_either():
    shop = item(None, ps(100_000, 20_000, 1_000, 10_000), baseline(100_000, 20_000, 1_000, 10_000))
    # ETL-B5 t5 (D846): the window's gap to its baseline is >= 1 % of the period GMV, so (a)
    # judges it; its per-day sums show the gap is the one bad day, which (a) leaves out
    p = replace(
        prod("a", _blip_window(20_000), baseline(7_000, 1_400, 280, 20_000)),
        worst_days=worst_days(
            replace(ps(*d, 20_000), end_day=END - timedelta(days=len(BLIP_DAYS) - 1 - i))
            for i, d in enumerate(BLIP_DAYS)
        ),
    )
    res = run(shop, [p])
    assert [s for s in res.signals if s.key.item_id == "a" and s.path == "critical"] == []
    assert [s for s in res.signals if s.key.item_id == "a"] == []
    assert res.a_leave_one_out_unavailable == 0  # the per-day check ran (not edge 5)


# ---- B1-5 shop cards ----------------------------------------------------------------------
def shop_critical_ctor() -> ItemSeries:
    # shop CTOR 10 % -> 5 %: dGMV = 10,000,000 x (0.1 / 0.05 - 1) = 10,000,000
    return item(
        None,
        ps(100_000, 20_000, 1_000, 10_000),
        baseline(100_000, 20_000, 2_000, 10_000, wobble=0.02),
    )


def test_shop_card_for_the_unexplained_part_with_shop_strategies_only():
    # one product explains 30 % (shape of the note's 46 % example)
    p = prod("a", ps(50_000, 5_000, 200, 10_000), baseline(50_000, 5_000, 500, 10_000))
    res = run(shop_critical_ctor(), [p])
    shop = next(s for s in res.funnel_signals if s.key.level == "shop")
    product = next(s for s in res.funnel_signals if s.key.level == "product")
    assert shop.key.metric == "ctor" and shop.path == "shop_card"
    assert shop.explained_share == pytest.approx(product.delta_gmv / 10_000_000)
    assert shop.explained_share < 0.5
    assert shop.delta_gmv == pytest.approx(10_000_000 - product.delta_gmv)
    assert shop.strategies and all(s.level == "S" for s in shop.strategies)


def test_no_shop_card_when_products_explain_at_least_half_the_drop():
    # two products worth 97 % of the shop drop (shape of the note's 97 % counter-example)
    a = prod("a", ps(50_000, 8_000, 320, 10_104), baseline(50_000, 8_000, 800, 10_104))
    b = prod("b", ps(50_000, 8_000, 320, 10_104), baseline(50_000, 8_000, 800, 10_104))
    res = run(shop_critical_ctor(), [a, b])
    assert {s.key.level for s in res.funnel_signals} == {"product"}
    explained = sum(s.delta_gmv for s in res.funnel_signals) / 10_000_000
    assert explained == pytest.approx(0.97, abs=0.01)


def test_ctr_has_no_shop_card_it_goes_to_the_lowest_ctr_product():
    shop = item(
        None, ps(100_000, 8_500, 850, 10_000), baseline(100_000, 20_000, 2_000, 10_000, wobble=0.02)
    )
    p1 = prod("p1", ps(5_000, 600, 60, 10_000), baseline(5_000, 600, 60, 10_000))  # 12 %
    # p2: 5 % CTR and a critical CTOR (so its own chain stops at the CTOR signal)
    p2 = prod("p2", ps(5_000, 250, 20, 10_000), baseline(5_000, 250, 50, 10_000))
    p3 = prod("p3", ps(100, 2, 1, 10_000), baseline(100, 2, 1, 10_000))  # under the minimum views
    res = run(shop, [p1, p2, p3])
    ctr = [s for s in res.funnel_signals if s.key.metric == "ctr"]
    assert [(s.key.level, s.key.item_id, s.path) for s in ctr] == [
        ("product", "p2", "shop_redirect")
    ]


# ---- B1-6 rule 4 --------------------------------------------------------------------------
def _sig(metric: str, item_id="p") -> Signal:
    return Signal(
        CardKey("product", item_id, metric),
        "critical",
        "funnel",
        1.0,
        2.0,
        None,
        None,
        0.5,
        1.0,
        None,
        None,
        None,
    )


@pytest.mark.parametrize(
    ("tag", "other_metric", "signal_metric", "name"),
    [
        ("margin_down", "ads_ratio", "ctor", "Product discount"),
        ("cost_up", "margin", "ctor", "Gift with purchase"),
        ("views_down", "views", "ctr", "Title / keywords"),
        ("ctor_down", "ctor", "aov", "Multi-pack variations"),
        ("ctr_down", "ctr", "ctr", None),  # only another signal counts: none here
        ("roas_down", "ads_roas", "views", "Raise the budget of a paying campaign"),
        ("ad_orders_down", "ads_roas", "ads_ratio", "Remove a product from a campaign"),
    ],
)
def test_a_strategy_that_worsens_another_open_signal_on_the_product_is_hidden_with_the_reason(
    tag, other_metric, signal_metric, name
):
    inp = EngineInput("shopee", 7, END, FLAT_SHOP)
    sigs = attach_strategies(inp, [_sig(signal_metric), _sig(other_metric)])
    mine = sigs[0]
    if name is None:
        assert not mine.hidden_strategies
        return
    hidden = {h.strategy.name: h.reason for h in mine.hidden_strategies}
    assert name in hidden and other_metric in hidden[name]
    assert name not in {s.name for s in mine.strategies}
    assert all(tag in h.strategy.trade_off or h.strategy.trade_off for h in mine.hidden_strategies)


def test_a_strategy_stays_when_no_other_signal_conflicts_and_other_products_do_not_count():
    inp = EngineInput("shopee", 7, END, FLAT_SHOP)
    sigs = attach_strategies(inp, [_sig("ctor", "a"), _sig("ads_ratio", "b")])
    assert "Product discount" in {s.name for s in sigs[0].strategies}
    assert not sigs[0].hidden_strategies


# ---- B1-7 ads signal ----------------------------------------------------------------------
def ads_base(**kw):
    return tuple(
        PeriodSums(
            net_revenue=D(1000),
            net_revenue_known=D(1000),
            contribution=D(250),
            ads_spend=D(a),
            ads_gmv_direct=D(600),
            profit=D(150),
            **kw,
        )
        for a in (95, 105) * 6
    )


def ads_shop(ads_gmv, spend=100):
    w = PeriodSums(
        views=D(100_000),
        clicks=D(20_000),
        orders=D(2_000),
        gmv=D(1_000),
        net_revenue=D(1000),
        net_revenue_known=D(1000),
        contribution=D(250),
        ads_spend=D(spend),
        ads_gmv_direct=D(ads_gmv),
    )
    return ItemSeries(None, w, ads_base())


def test_ads_roas_under_break_even_is_a_cost_signal_worth_spend_times_one_minus_roas_x_margin():
    res = run(ads_shop(300))  # ROAS 3, margin before ads 25 % -> break-even ROAS 4
    sig = next(s for s in res.cost_signals if s.key.metric == "ads_roas")
    assert (
        sig.path == "ads_break_even"
        and sig.current == pytest.approx(3)
        and sig.reference == pytest.approx(4)
    )
    assert sig.delta_profit == pytest.approx(100 * (1 - 3 * 0.25))
    assert not [s for s in res.cost_signals if s.key.metric == "ads_roas" and s.current >= 4]


def test_ads_roas_above_break_even_gives_no_roas_signal():
    res = run(ads_shop(500))
    assert [s for s in res.cost_signals if s.key.metric == "ads_roas"] == []


def test_ads_ratio_drift_over_its_ceiling_is_worth_the_gap_to_the_baseline_not_the_ceiling():
    res = run(ads_shop(500, spend=300))  # ratio 30 % vs baseline 10 %
    sig = next(s for s in res.cost_signals if s.key.metric == "ads_ratio")
    assert sig.path == "ads_drift" and sig.reference == pytest.approx(0.10)
    assert sig.delta_profit == pytest.approx((0.30 - 0.10) * 1000)
    assert sig.bound > sig.reference and sig.delta_profit > (0.30 - sig.bound) * 1000


# ---- Δprofit formulas (grill dry run) -----------------------------------------------------
def test_delta_profit_formulas_one_place():
    assert profit.cost_ratio_drift(0.30, 0.20, 500) == pytest.approx(50)
    assert profit.cost_ratio_drift(0.10, 0.20, 500) is None
    assert profit.margin_drop(0.15, 0.25, 400) == pytest.approx(40)
    assert profit.ads_under_break_even(100, 3, 0.25) == pytest.approx(25)
    assert profit.ads_under_break_even(100, 5, 0.25) is None
    assert profit.shop_unexplained(100, [30, 20]) == 50
    assert profit.product_rank_value(40, 55) == 55 and profit.product_rank_value(None, None) is None


def cost_series(item_id, ratio, nr=200):
    base = tuple(PeriodSums(net_revenue=D(nr), ads_spend=D(nr * r)) for r in (0.19, 0.21) * 6)
    return ItemSeries(
        item_id,
        PeriodSums(
            views=D(1000),
            clicks=D(100),
            orders=D(10),
            gmv=D(nr),
            net_revenue=D(nr),
            ads_spend=D(nr * ratio),
        ),
        base,
    )


def shop_cost(ratio, nr=1000):
    base = tuple(PeriodSums(net_revenue=D(nr), ads_spend=D(nr * r)) for r in (0.19, 0.21) * 6)
    return ItemSeries(
        None,
        PeriodSums(
            views=D(100_000),
            clicks=D(20_000),
            orders=D(2_000),
            gmv=D(1_000),
            net_revenue=D(nr),
            ads_spend=D(nr * ratio),
        ),
        base,
    )


def test_shop_ads_card_hidden_when_product_ads_cards_explain_over_half():
    # shop 30 % vs 20 % of 1,000 = 100; two products worth 30 each = 60 % (the 59 % overlap)
    res = run(shop_cost(0.30), [cost_series("a", 0.35), cost_series("b", 0.35)])
    assert {s.key.level for s in res.cost_signals if s.key.metric == "ads_ratio"} == {"product"}


def test_shop_ads_card_is_the_unexplained_part_when_products_explain_less_than_half():
    res = run(shop_cost(0.30), [cost_series("a", 0.35)])
    shop = next(
        s for s in res.cost_signals if s.key.level == "shop" and s.key.metric == "ads_ratio"
    )
    product = next(
        s for s in res.cost_signals if s.key.level == "product" and s.key.metric == "ads_ratio"
    )
    assert shop.delta_profit == pytest.approx(100 - product.delta_profit)
    assert shop.explained_share == pytest.approx(product.delta_profit / 100)


# ---- B1-8 unknown is not zero -------------------------------------------------------------
def test_unknown_inputs_give_no_signal_never_a_zero_based_one():
    # TikTok Shop-tab style: orders unknown -> no CTOR / AOV signal, no error
    p = prod("a", ps(1_000, 200, None, 100), baseline(1_000, 200, 40, 100))
    res = run(FLAT_SHOP, [p], platform="tiktok")
    assert not [s for s in res.funnel_signals if s.key.metric in ("ctor", "aov")]
    assert any(k.key.metric == "ctor" and k.reason == "unknown_input" for k in res.skipped)
    # ads absent (TikTok): no ads signal at all, listed as unknown
    res = run(FLAT_SHOP, platform="tiktok")
    assert not res.cost_signals and any(k.key.metric == "ads_roas" for k in res.skipped)
    # unknown shop GMV: nothing is judged
    empty = run(item(None, PeriodSums(), ()))
    assert empty.funnel_signals == () and empty.cost_signals == ()


def test_a_week_under_the_minimum_counts_is_not_judged():
    p = prod("a", ps(300, 100, 3, 100), baseline(1_000, 200, 40, 100))
    res = run(FLAT_SHOP, [p])
    assert not res.funnel_signals and {
        k.reason
        for k in res.skipped
        if k.key.item_id == "a" and k.key.metric in ("views", "ctr", "ctor", "aov")
    } == {"below_min_counts"}


# ---- B1-9 ranking and strategies ----------------------------------------------------------
def test_funnel_signals_are_ranked_by_delta_gmv_and_carry_strategies():
    big = prod("big", ps(1_000, 200, 20, 10_000), baseline(1_000, 200, 40, 10_000))
    small = prod("small", ps(1_000, 200, 20, 2_000), baseline(1_000, 200, 40, 2_000))
    res = run(FLAT_SHOP, [small, big])
    assert [s.key.item_id for s in res.funnel_signals] == ["big", "small"]
    assert res.funnel_signals[0].delta_gmv > res.funnel_signals[1].delta_gmv
    assert res.funnel_signals[0].delta_profit is None  # funnel carries ΔGMV only
    assert all(s.strategies for s in res.funnel_signals)


def test_one_strategy_list_per_platform_with_write_status_and_trade_offs():
    shopee = {s.name: s for s in strategies_for("ctor", "shopee")}
    tiktok = {s.name: s for s in strategies_for("ctor", "tiktok")}
    assert shopee["Product discount"].write == "W" and tiktok["Product discount"].write == "W*"
    assert tiktok["Vouchers (min spend / thank-you / follower)"].write == "W*"
    assert (
        tiktok["Gift with purchase"].write == "R"
        and "margin_down" in shopee["Product discount"].trade_off
    )


def test_catalog_counts_match_platform_matrix_v3():
    rows = all_rows()
    assert len(rows) == 26
    for attr, want in (
        ("shopee", {"W": 16, "W*": 5, "R": 5}),
        ("tiktok", {"W": 1, "W*": 15, "R": 10}),
    ):
        got = {k: sum(1 for r in rows if getattr(r, attr) == k) for k in ("W", "W*", "R")}
        assert got == want


def _cost(item_id, dprofit, dgmv=None, rank=None) -> Signal:
    from dataclasses import replace

    return replace(
        _sig("ads_ratio", item_id),
        kind="cost",
        delta_profit=dprofit,
        rank_value=dprofit if rank is None else rank,
        delta_gmv=dgmv,
    )


def test_cost_signal_enters_the_one_list_as_delta_profit_over_profit_per_gmv():
    # baseline: profit 150 on GMV 1,000 per window -> 0.15 profit per GMV; ads Δprofit 25 -> 166.67
    shop = ads_shop(300)
    base = tuple(
        PeriodSums(**{**w.__dict__, "gmv": D(1000), "profit": D(150)})
        for w in shop.baseline_windows
    )
    res = run(ItemSeries(None, shop.window, base))
    sig = next(s for s in res.signals if s.key.metric == "ads_roas")
    assert sig.delta_profit == pytest.approx(25) and sig.rank_value == pytest.approx(25 / 0.15)
    funnel = _sig("ctor", "x")
    from dataclasses import replace

    from juli_backend.services.bottleneck_engine.engine import _rank

    big = replace(funnel, rank_value=500.0)
    small = replace(funnel, rank_value=100.0)
    assert [s.rank_value for s in _rank([small, sig, big], 0.10, True)][0] == 500.0
    assert _rank([small, sig, big], 0.10, True)[1] is sig  # 166.67 sits between 500 and 100


def test_cost_signals_follow_the_funnel_signals_when_the_shop_profit_is_unknown():
    from dataclasses import replace

    from juli_backend.services.bottleneck_engine.engine import _rank

    shop = ads_shop(300)  # baseline windows carry no GMV, so no profit per GMV
    res = run(shop)
    assert [s for s in res.signals if s.kind == "cost"]  # still reported, never refused
    f_small = replace(_sig("ctor", "f"), rank_value=1.0)
    huge_cost = _cost("c", 10_000.0)
    ranked = _rank([huge_cost, f_small], 0.10, False)
    assert [s.kind for s in ranked] == ["funnel", "cost"]


def test_two_cost_items_within_ten_percent_go_in_delta_gmv_order():
    from juli_backend.services.bottleneck_engine.engine import _rank

    a = _cost("a", 100.0, dgmv=1.0)
    b = _cost("b", 95.0, dgmv=9.0)
    c = _cost("c", 50.0, dgmv=99.0)
    assert [s.key.item_id for s in _rank([c, a, b], 0.10, True)] == ["b", "a", "c"]
    far = _cost("far", 80.0, dgmv=999.0)  # 20 % apart: Δprofit order stays
    assert [s.key.item_id for s in _rank([a, far], 0.10, True)] == ["a", "far"]


# ---- B1-10 pure ---------------------------------------------------------------------------
PKG = Path(be.__file__).parent
ALLOWED = ("juli_backend.core", "juli_backend.services.metrics")


def test_package_imports_nothing_below_l3_and_no_io():
    for path in PKG.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module or ""]
            for n in names:
                top = n.split(".")[0]
                assert top in {
                    "__future__",
                    "ast",
                    "collections",
                    "dataclasses",
                    "datetime",
                    "decimal",
                    "math",
                    "statistics",
                    "typing",
                    "juli_backend",
                }, (path.name, n)
                if top == "juli_backend":
                    assert n.startswith(ALLOWED), (path.name, n)
        text = path.read_text()
        assert (
            "sqlalchemy" not in text
            and "datetime.now" not in text
            and "session" not in text.lower()
            or path.name == "MODULE.md"
        )


def test_ratios_are_computed_only_through_the_registry_in_values_py():
    for path in PKG.glob("*.py"):
        if path.name == "values.py":
            continue
        assert "window_value" not in path.read_text(), path.name


# ======================= fix round 1 (verify.md F1-F10, M1): through run_engine ===============
def full_product(
    item_id,
    *,
    orders=40,
    ads_ratio=0.20,
    contribution_rate=0.30,
    nr=200_000,
    nr_known=None,
    base_end_days=None,
) -> ItemSeries:
    """A product with funnel, ads and margin figures; baseline CTOR 20 %, ads 20 %, margin 30 %."""
    nr_known = nr if nr_known is None else nr_known
    base = tuple(
        PeriodSums(
            views=D(1_000),
            clicks=D(200),
            orders=D(40),
            gmv=D(40_000),
            net_revenue=D(nr),
            net_revenue_known=D(nr_known),
            ads_spend=D(nr * r),
            contribution=D(nr_known * m),
        )
        for r, m in ((0.19, 0.29), (0.21, 0.31)) * 6
    )
    win = PeriodSums(
        views=D(1_000),
        clicks=D(200),
        orders=D(orders),
        gmv=D(orders * 1_000),
        net_revenue=D(nr),
        net_revenue_known=D(nr_known),
        ads_spend=D(nr * ads_ratio),
        contribution=D(nr_known * contribution_rate),
    )
    return ItemSeries(item_id, win, base)


def test_f1_rule_4_hides_a_funnel_strategy_that_worsens_a_cost_signal_on_the_same_product():
    p = full_product("a", orders=20, ads_ratio=0.35)  # critical CTOR and an ads-ratio drift
    res = run(FLAT_SHOP, [p])
    ctor = next(s for s in res.signals if s.key.metric == "ctor")
    assert any(s.key.metric == "ads_ratio" for s in res.signals)
    hidden = {h.strategy.name: h.reason for h in ctor.hidden_strategies}
    assert "Product discount" in hidden and "ads_ratio" in hidden["Product discount"]
    assert "Product discount" not in {s.name for s in ctor.strategies}
    assert "First line of the description" in {s.name for s in ctor.strategies}
    ads = next(s for s in res.signals if s.key.metric == "ads_ratio")
    assert any("ctor" in h.reason for h in ads.hidden_strategies) or ads.strategies


def test_f3_a_product_cost_signal_carries_the_larger_of_margin_and_ads_ratio_delta_profit():
    # ads 35 % vs 20 % of 200,000 = 30,000; margin 30 % -> 15 % of known 100,000 = 15,000
    p = full_product("a", ads_ratio=0.35, contribution_rate=0.15, nr=200_000, nr_known=100_000)
    res = run(FLAT_SHOP, [p])  # shop profit unknown: no conversion
    margin = next(s for s in res.signals if s.key.metric == "margin")
    ads = next(s for s in res.signals if s.key.metric == "ads_ratio")
    assert margin.delta_profit == pytest.approx(15_000)  # F10: base is net_revenue_known
    assert ads.delta_profit == pytest.approx(30_000)
    assert margin.rank_value == pytest.approx(30_000) and ads.rank_value == pytest.approx(30_000)


def test_f3_with_profit_known_both_enter_the_list_at_the_larger_delta_profit_over_profit_per_gmv():
    p = full_product("a", ads_ratio=0.35, contribution_rate=0.15, nr=200_000, nr_known=100_000)
    base = tuple(
        PeriodSums(**{**w.__dict__, "gmv": D(1_000_000), "profit": D(150_000)})
        for w in FLAT_SHOP.baseline_windows
    )
    res = run(ItemSeries(None, FLAT_SHOP.window, base), [p])
    costs = [s for s in res.signals if s.kind == "cost"]
    assert {s.key.metric for s in costs} == {"margin", "ads_ratio"}
    assert all(s.rank_value == pytest.approx(30_000 / 0.15) for s in costs)


def test_f3_without_shop_profit_cost_signals_follow_funnel_ordered_by_delta_profit():
    big = full_product("big", ads_ratio=0.35)
    small = full_product("small", ads_ratio=0.30)
    f = prod("f", ps(1_000, 200, 20, 1_000), BASE_P)  # a funnel signal
    res = run(FLAT_SHOP, [small, big, f])
    kinds = [s.kind for s in res.signals]
    assert kinds == sorted(kinds, key=lambda k: k == "cost")  # funnel first
    cost_items = [s.key.item_id for s in res.signals if s.kind == "cost"]
    assert cost_items == ["big", "small"]


def test_f4_cost_signals_carry_no_invented_delta_gmv_so_ties_keep_the_delta_profit_order():
    a = full_product("a", ads_ratio=0.35)  # 30,000
    b = full_product("b", ads_ratio=0.345)  # 29,000: within 10 %
    res = run(FLAT_SHOP, [b, a])
    cost = [s for s in res.signals if s.kind == "cost"]
    assert all(s.delta_gmv is None for s in cost)
    assert [s.key.item_id for s in cost] == ["a", "b"]


def test_f5_ctr_redirect_goes_to_the_lowest_ctr_product():
    shop = item(
        None, ps(100_000, 8_500, 850, 10_000), baseline(100_000, 20_000, 2_000, 10_000, wobble=0.02)
    )
    p2 = prod("p2", ps(5_000, 250, 20, 10_000), baseline(5_000, 250, 50, 10_000))  # CTR 5 %
    p4 = prod("p4", ps(5_000, 150, 20, 10_000), baseline(5_000, 150, 30, 10_000))  # CTR 3 %
    res = run(shop, [p2, p4])
    ctr = [(s.key.item_id, s.path) for s in res.signals if s.key.metric == "ctr"]
    assert ctr == [("p4", "shop_redirect")]


def test_f5_ctr_redirect_ignores_a_product_inside_the_shop_ctr_noise_band():
    shop = item(
        None, ps(100_000, 8_500, 850, 10_000), baseline(100_000, 20_000, 2_000, 10_000, wobble=0.02)
    )
    near = prod(
        "near", ps(5_000, 415, 20, 10_000), baseline(5_000, 415, 83, 10_000)
    )  # 8.3 % vs 8.5 %
    res = run(shop, [near])
    assert [s for s in res.signals if s.key.metric == "ctr"] == []


def thin_shop_products():
    return [
        prod(f"s{i}", ps(10_000, 2_000, 400, 100_000), baseline(10_000, 2_000, 400, 100_000))
        for i in range(3)
    ]


def test_f5_thin_product_below_the_peer_but_inside_the_noise_band_gets_no_card():
    inside = prod("in", ps(2_000, 400, 74, 100_000), baseline(2_000, 400, 74, 100_000, n=3))
    far = prod("far", ps(2_000, 400, 20, 100_000), baseline(2_000, 400, 20, 100_000, n=3))
    res = run(FLAT_SHOP, thin_shop_products() + [inside, far])
    got = {s.key.item_id: s.path for s in res.signals if s.key.metric == "ctor"}
    assert got.get("far") == "thin_b" and "in" not in got


def test_f5_a_small_drop_inside_the_floor_is_not_an_a_signal_below_one_percent():
    # CTOR 19.8 % vs 20 %: worth about 1 % of 40,000, far under 1 % of the shop's GMV
    p = prod("a", ps(1_000, 200, 39.6, 1_000), BASE_P)
    res = run(FLAT_SHOP, [p])
    assert list(res.signals) == []


def test_f5_shop_card_boundary_exactly_half_explained_shows_no_shop_card():
    shop = item(None, ps(100_000, 20_000, 1_000, 10_000), baseline(100_000, 20_000, 2_000, 10_000))
    a = prod("a", ps(50_000, 10_000, 500, 10_000), baseline(50_000, 10_000, 1_000, 10_000))
    res = run(shop, [a])
    assert {s.key.level for s in res.signals} == {"product"}
    assert next(s for s in res.signals).delta_gmv == pytest.approx(5_000_000)


def test_f5_ads_materiality_a_cost_drift_under_one_percent_of_gmv_gives_no_signal():
    res = run(ads_shop(500, spend=108))  # (10.8 % - 10 %) x 1,000 = 8 < 10
    assert [s for s in res.signals if s.key.metric == "ads_ratio"] == []


def test_f5_break_even_uses_the_baseline_margin_not_the_window_margin():
    shop = ads_shop(300)
    w = PeriodSums(**{**shop.window.__dict__, "contribution": D(400)})  # window margin 40 %
    res = run(ItemSeries(None, w, shop.baseline_windows))
    sig = next(s for s in res.signals if s.key.metric == "ads_roas")
    assert sig.reference == pytest.approx(4)  # baseline margin 25 %


def test_f6_one_unknown_baseline_window_does_not_make_a_product_thin():
    base = list(BASE_P)
    base[3] = ps(1_000, None, None, None)
    p = prod("a", ps(1_000, 200, 20, 1_000), tuple(base))
    res = run(FLAT_SHOP, [p])
    assert {(s.key.metric, s.path) for s in res.signals} == {("ctor", "critical")}


def test_f7_every_product_card_on_the_metric_counts_as_explained_note_9():
    # note §9: explained = the sum of ΔGMV of the product cards on the same metric, (b) included
    shop = shop_critical_ctor()  # shop dGMV 10,000,000
    a = prod("a", ps(50_000, 10_000, 500, 12_000), baseline(50_000, 10_000, 500, 12_000))
    b = prod("b", ps(50_000, 10_000, 1_500, 10_000), baseline(50_000, 10_000, 1_500, 10_000))
    res = run(shop, [a, b])
    card = next(s for s in res.signals if s.key.item_id == "a" and s.key.metric == "ctor")
    assert card.path == "b" and card.delta_gmv == pytest.approx(6_000_000)
    assert not [s for s in res.signals if s.key.level == "shop"]


def test_f8_ctor_falling_to_zero_is_a_critical_signal_not_a_silent_drop():
    p = prod("a", ps(1_000, 200, 0, 1_000), BASE_P)  # 200 clicks, 0 orders
    res = run(FLAT_SHOP, [p])
    sig = next(s for s in res.signals if s.key.metric == "ctor")
    assert sig.path == "critical" and sig.current == 0
    assert sig.delta_gmv == pytest.approx(200 * 0.2 * 1_000)


def test_f8_a_metric_that_cannot_be_evaluated_is_skipped_with_a_reason():
    p = prod("a", ps(1_000, 200, 0, 1_000), baseline(1_000, 200, 40, 1_000, n=3))  # thin, 0 orders
    res = run(FLAT_SHOP, [p])
    # no product with sales to compare with: the exact reason is pinned
    # kills: no_reference made silent / reason string changed
    reasons = {k.reason for k in res.skipped if k.key.item_id == "a" and k.key.metric == "ctor"}
    assert reasons == {"no_reference"}


def test_f9_a_baseline_that_overlaps_the_window_is_skipped():
    def dated(offset):
        return tuple(
            PeriodSums(**{**w.__dict__, "end_day": END - timedelta(days=offset + 7 * (11 - i))})
            for i, w in enumerate(BASE_P)
        )

    ok = prod("ok", ps(1_000, 200, 20, 1_000), dated(7))  # last window ends 7 days before END
    bad = prod(
        "bad", ps(1_000, 200, 20, 1_000), dated(3)
    )  # last window ends 3 days before: overlap
    res = run(FLAT_SHOP, [ok, bad])
    assert [s.key.item_id for s in res.signals] == ["ok"]
    assert any(
        k.key.item_id == "bad" and k.reason == "baseline_overlaps_window" for k in res.skipped
    )


# ======================= fix round 2 (re-verify C1-C5) =======================================
def skipped_reasons(res, item_id, metric):
    return {k.reason for k in res.skipped if k.key.item_id == item_id and k.key.metric == metric}


def test_c1_product_chain_not_evaluable_when_zero_ctor_has_no_baseline_aov():
    # kills: chain.py product critical/(a) branch `not_evaluable` made silent (N3)
    base = tuple(PeriodSums(views=D(1_000), clicks=D(200), orders=D(40)) for _ in range(12))
    p = ItemSeries("a", ps(1_000, 200, 0, 1_000), base)  # baseline GMV unknown: no AOV
    res = run(FLAT_SHOP, [p])
    assert "not_evaluable" in skipped_reasons(res, "a", "ctor")
    assert [s for s in res.signals if s.key.item_id == "a"] == []


def test_c1_thin_b_path_not_evaluable_when_zero_ctor_has_no_baseline_aov():
    # kills: chain.py (b) / thin path `not_evaluable` made silent (N11)
    thin_base = tuple(PeriodSums(views=D(2_000), clicks=D(400), orders=D(20)) for _ in range(3))
    thin = ItemSeries("thin", ps(2_000, 400, 0, 1_000), thin_base)
    res = run(FLAT_SHOP, thin_shop_products() + [thin])
    assert skipped_reasons(res, "thin", "ctor") == {"not_evaluable"}
    assert not [s for s in res.signals if s.key.item_id == "thin"]


def test_c1_shop_not_evaluable_when_zero_ctor_has_no_baseline_aov():
    # kills: chain.py shop_signals `not_evaluable` made silent (N12)
    # a shop whose GMV is known (other sources) while its CTOR is 0 and its baseline has no GMV
    base = tuple(PeriodSums(views=D(100_000), clicks=D(20_000), orders=D(2_000)) for _ in range(12))
    window = PeriodSums(views=D(100_000), clicks=D(20_000), orders=D(0), gmv=D(1_000_000))
    res = run(ItemSeries(None, window, base))
    shop = {k.reason for k in res.skipped if k.key.level == "shop" and k.key.metric == "ctor"}
    assert shop == {"not_evaluable"} and not res.signals


def test_c1_thin_blend_not_evaluable_branch_is_unreachable_from_run_engine():
    # `_blend` returns None only when the rate or n is unknown or n <= 0; run_engine gates every
    # metric on its count (views for CTR, clicks for CTOR) and on a known value before it gets
    # there, so that fourth `not_evaluable` site cannot be reached from the public entry point.
    # This pins the gate that makes it so: zero clicks is below the minimum, never evaluated.
    thin = ItemSeries("t", ps(2_000, 0, 0, 1_000), (ps(2_000, 400, 20, 1_000),) * 3)
    res = run(FLAT_SHOP, thin_shop_products() + [thin])
    assert skipped_reasons(res, "t", "ctor") == {"below_min_counts"}


def shop_with_ctr_gap():
    return item(
        None, ps(100_000, 8_500, 850, 10_000), baseline(100_000, 20_000, 2_000, 10_000, wobble=0.02)
    )


def test_c3_ctr_redirect_noise_band_alone_rejects_a_material_product():
    # kills: _lowest_ctr_product noise band removed (M6). The product is MATERIAL (its CTR gap
    # is worth about 120,000 > 1 % of 8.5 M) and only the band keeps it from a CTR card.
    near = prod("near", ps(5_000, 415, 50, 100_000), baseline(5_000, 415, 83, 100_000))
    res = run(shop_with_ctr_gap(), [near])
    assert [s.key.metric for s in res.signals if s.key.item_id == "near"] == ["ctor"]
    from juli_backend.services.bottleneck_engine.chain import delta_gmv

    gap = delta_gmv(float(near.window.gmv), 415 / 5_000, 0.085)
    assert gap is not None and gap >= 0.01 * 8_500_000  # material
    assert 0.085 - 415 / 5_000 < 1.28 * (0.085 * 0.915 / 5_000) ** 0.5  # but inside the band


@pytest.mark.parametrize(("period_gmv", "shown"), [(2_600, False), (2_400, True)])
def test_c4_break_even_roas_signal_needs_one_percent_of_the_period_gmv(period_gmv, shown):
    # kills: ads_roas materiality removed (M18b). Δprofit = 100 x (1 - 3 x 0.25) = 25.
    shop = ads_shop(300)
    w = PeriodSums(**{**shop.window.__dict__, "gmv": D(period_gmv)})
    res = run(ItemSeries(None, w, shop.baseline_windows))
    assert bool([s for s in res.signals if s.key.metric == "ads_roas"]) is shown


@pytest.mark.parametrize(("period_gmv", "shown"), [(1_510_000, False), (1_490_000, True)])
def test_c4_margin_drop_signal_needs_one_percent_of_the_period_gmv(period_gmv, shown):
    # kills: margin-drop materiality removed (M18c). Δprofit = (30 % - 15 %) x 100,000 = 15,000.
    aov = period_gmv // 2_000
    shop = item(None, ps(100_000, 20_000, 2_000, aov), baseline(100_000, 20_000, 2_000, aov))
    p = full_product("a", contribution_rate=0.15, nr=200_000, nr_known=100_000)
    res = run(shop, [p])
    assert bool([s for s in res.signals if s.key.metric == "margin"]) is shown


@pytest.mark.parametrize(("offset", "overlaps"), [(7, False), (6, True)])
def test_c5_baseline_boundary_day_before_the_window_is_allowed_its_first_day_is_not(
    offset, overlaps
):
    # kills: overlap `>=` -> `>` (N7). Window = END-6 .. END; END-7 is the day before it.
    base = tuple(
        PeriodSums(**{**w.__dict__, "end_day": END - timedelta(days=offset + 7 * (11 - i))})
        for i, w in enumerate(BASE_P)
    )
    p = prod("a", ps(1_000, 200, 20, 1_000), base)
    res = run(FLAT_SHOP, [p])
    assert (skipped_reasons(res, "a", "baseline") == {"baseline_overlaps_window"}) is overlaps
    assert bool(res.signals) is not overlaps
