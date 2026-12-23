"""ETL-B1: the pure bottleneck engine (spec G-1217-bottleneck-engine v3 §6.1, §9).

Fixtures are synthetic round numbers: they reproduce the SHAPE of the design note's worked
examples (floor arithmetic, shop card under 50 % explained, the 97 % counter-example, the cost
overlap), never a client figure. The engine takes plain rows and returns signals: no database.
"""

from __future__ import annotations

import ast
import statistics
from datetime import date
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
from juli_backend.services.bottleneck_engine.inputs import CardKey, Signal
from juli_backend.services.bottleneck_engine.strategies import all_rows, strategies_for

D = Decimal
END = date(2026, 12, 20)


def ps(views=None, clicks=None, orders=None, aov=None, **extra) -> PeriodSums:
    gmv = None if orders is None or aov is None else D(orders) * D(aov)
    f = lambda v: None if v is None else D(v)  # noqa: E731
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


def run(shop: ItemSeries, products=(), days=7, platform="shopee", params=None) -> be.EngineResult:
    return run_engine(
        EngineInput(platform, days, END, shop, tuple(products), params or EngineParams())
    )  # type: ignore[arg-type]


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
    assert not [s for s in res.cost_signals if s.key.metric == "ads_roas"]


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
    for idx, want in ((3, {"W": 16, "W*": 5, "R": 5}), (4, {"W": 1, "W*": 15, "R": 10})):
        got = {k: sum(1 for r in rows if r[idx] == k) for k in ("W", "W*", "R")}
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
