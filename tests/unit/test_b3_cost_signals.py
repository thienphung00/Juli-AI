"""ETL-B3: the four cost catalog rows and the ROAS basis (design note §6.2, D688).

- B3-4 Shop · Affiliate: commission ratio over its ceiling AND affiliate orders at or below their
  baseline; orders above baseline give no signal; orders unknown give ``Skipped``;
- B3-5 Product · Affiliate: commission rate >= margin before commission;
- B3-6 Shop · Discount: offers ratio over its ceiling;
- B3-7 Product · Discount: price after discounts under the floor, valued by each SKU's units;
- B3-8 Δprofit, rule 2 (1 % of period GMV), rule 3 for the shop rows, the placed ROAS basis.
Ratios are the registry ``cost_*_pct`` (a share of net revenue, as the ads ratio). Synthetic
figures only.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from juli_backend.services.bottleneck_engine import (
    EngineInput,
    EngineParams,
    ItemSeries,
    PeriodSums,
    adapters,
    profit,
    run_engine,
)
from juli_backend.services.bottleneck_engine.inputs import SkuPrice
from juli_backend.services.bottleneck_engine.strategies import strategies_for

D = Decimal
END = date(2026, 12, 20)


def run(shop: ItemSeries, products=(), platform="shopee", days=7):
    return run_engine(EngineInput(platform, days, END, shop, tuple(products), EngineParams()))


def _signal(res, level, metric):
    return next(
        (s for s in res.cost_signals if s.key.level == level and s.key.metric == metric), None
    )


def _skipped(res, metric, item_id=None):
    return {k.reason for k in res.skipped if k.key.metric == metric and k.key.item_id == item_id}


# ---- shop series: commission and offers ratios over net revenue ---------------------------
def shop(
    *,
    commission=0.05,
    offers=0.10,
    aff_orders=100,
    base_aff_orders=100,
    nr=1_000_000,
    gmv=1_000_000,
    profit_=200_000,
) -> ItemSeries:
    base = tuple(
        PeriodSums(
            orders=D(1_000),
            gmv=D(gmv),
            net_revenue=D(nr),
            net_revenue_known=D(nr),
            affiliate_commission=D(nr * c),
            offers_cost=D(nr * o),
            affiliate_orders=None if base_aff_orders is None else D(base_aff_orders),
            profit=D(profit_),
        )
        for c, o in ((0.045, 0.095), (0.055, 0.105)) * 6
    )
    win = PeriodSums(
        views=D(100_000),
        clicks=D(20_000),
        orders=D(1_000),
        gmv=D(gmv),
        net_revenue=D(nr),
        net_revenue_known=D(nr),
        affiliate_commission=D(nr * commission),
        offers_cost=D(nr * offers),
        affiliate_orders=None if aff_orders is None else D(aff_orders),
        profit=D(profit_),
    )
    return ItemSeries(None, win, base)


# ---- B3-4 Shop · Affiliate ------------------------------------------------------------------
def test_shop_affiliate_fires_when_commission_is_over_its_ceiling_and_orders_do_not_grow():
    res = run(shop(commission=0.09, aff_orders=95))
    s = _signal(res, "shop", "affiliate_ratio")
    assert s is not None and s.kind == "cost" and s.path == "affiliate_drift"
    # Δprofit back to the BASELINE ratio (5 %), on net revenue: (9 % - 5 %) x 1,000,000
    assert s.delta_profit == pytest.approx(40_000)
    assert s.bound is not None and s.current > s.bound
    assert [st.name for st in s.strategies] == [
        st.name for st in strategies_for("affiliate_ratio", "shopee", shop_only=True)
    ]


def test_shop_affiliate_orders_above_their_baseline_give_no_signal():
    res = run(shop(commission=0.09, aff_orders=130))
    assert _signal(res, "shop", "affiliate_ratio") is None
    assert _skipped(res, "affiliate_ratio") == set()


def test_shop_affiliate_orders_unknown_is_skipped_as_unknown_never_a_signal():
    res = run(shop(commission=0.09, aff_orders=None))
    assert _signal(res, "shop", "affiliate_ratio") is None
    assert _skipped(res, "affiliate_ratio") == {"unknown_input"}
    res = run(shop(commission=0.09, base_aff_orders=None))
    assert _signal(res, "shop", "affiliate_ratio") is None
    assert _skipped(res, "affiliate_ratio") == {"unknown_input"}


def test_shop_affiliate_under_its_ceiling_gives_no_signal():
    res = run(shop(commission=0.055, aff_orders=50))
    assert _signal(res, "shop", "affiliate_ratio") is None


def test_shop_affiliate_commission_unknown_is_skipped():
    s = shop()
    s = replace(s, window=replace(s.window, affiliate_commission=None))
    assert _skipped(run(s), "affiliate_ratio") == {"unknown_input"}


# ---- B3-6 Shop · Discount -------------------------------------------------------------------
def test_shop_discount_fires_when_offers_are_over_their_ceiling():
    res = run(shop(offers=0.16))
    s = _signal(res, "shop", "offers_ratio")
    assert s is not None and s.path == "cost_drift"
    assert s.delta_profit == pytest.approx(60_000)  # (16 % - 10 %) x 1,000,000
    assert {st.level for st in s.strategies} == {"S"}  # a shop card carries S rows only
    assert "Smaller / end a voucher" in {st.name for st in s.strategies}


def test_shop_discount_under_its_ceiling_or_unknown_gives_no_signal():
    assert _signal(run(shop(offers=0.104)), "shop", "offers_ratio") is None
    s = shop()
    s = replace(s, window=replace(s.window, offers_cost=None))
    res = run(s)
    assert _signal(res, "shop", "offers_ratio") is None
    assert _skipped(res, "offers_ratio") == {"unknown_input"}


def test_shop_discount_with_net_revenue_unknown_is_skipped_as_unknown():
    s = shop(offers=0.16)
    s = replace(s, window=replace(s.window, net_revenue=None, offers_cost=D(160_000)))
    res = run(s)
    assert _signal(res, "shop", "offers_ratio") is None
    assert _skipped(res, "offers_ratio") == {"unknown_input"}


def test_a_below_floor_signal_hides_cost_adding_strategies_on_its_product():
    from juli_backend.services.bottleneck_engine.conflicts import attach_strategies
    from juli_backend.services.bottleneck_engine.inputs import CardKey, Signal

    def sig(metric):
        return Signal(CardKey("product", "a", metric), "x", "cost", 0, 0, None, None, 0, None, 1, 0)

    inp = EngineInput("shopee", 7, END, shop(), (), EngineParams())
    out = attach_strategies(inp, [sig("ctor"), sig("price_floor")])
    ctor = next(s for s in out if s.key.metric == "ctor")
    hidden = {h.strategy.name: h.reason for h in ctor.hidden_strategies}
    assert "Gift with purchase" in hidden and "price_floor" in hidden["Gift with purchase"]
    assert "Product discount" in hidden  # margin_down, already hidden before D697


def test_a_thin_history_is_skipped_as_insufficient_history():
    s = shop(offers=0.30)
    s = replace(s, baseline_windows=s.baseline_windows[:3])
    assert _skipped(run(s), "offers_ratio") == {"insufficient_history"}


# ---- product series ------------------------------------------------------------------------
def product(
    item_id="a",
    *,
    nr=100_000,
    gmv=100_000,
    margin=0.20,
    aff_gmv=50_000,
    commission=20_000,
    sku_prices=None,
) -> ItemSeries:
    win = PeriodSums(
        views=D(1_000),
        clicks=D(200),
        orders=D(40),
        gmv=D(gmv),
        net_revenue=D(nr),
        net_revenue_known=D(nr),
        contribution=D(nr * margin),
        affiliate_gmv=None if aff_gmv is None else D(aff_gmv),
        affiliate_commission=None if commission is None else D(commission),
    )
    return ItemSeries(item_id, win, (), sku_prices=sku_prices)


# ---- B3-5 Product · Affiliate ---------------------------------------------------------------
def test_product_affiliate_fires_when_the_commission_rate_reaches_the_margin():
    # affiliate net revenue = 100,000 x 50,000 / 100,000 = 50,000; rate 20,000 / 50,000 = 40 %
    res = run(shop(), [product()])
    s = _signal(res, "product", "affiliate_rate")
    assert s is not None and s.path == "affiliate_loss"
    assert s.current == pytest.approx(0.40) and s.reference == pytest.approx(0.20)
    # the affiliate channel's loss: commission - affiliate net revenue x margin
    assert s.delta_profit == pytest.approx(20_000 - 50_000 * 0.20)
    assert "Lower the commission (shop or product)" in {st.name for st in s.strategies}


def test_product_affiliate_rate_under_the_margin_gives_no_signal():
    res = run(shop(), [product(commission=5_000)])  # 10 % < 20 %
    assert _signal(res, "product", "affiliate_rate") is None


def test_product_affiliate_unknown_parts_are_skipped_and_no_affiliate_sale_is_silent():
    res = run(shop(), [product(aff_gmv=None)])
    assert _skipped(res, "affiliate_rate", "a") == {"unknown_input"}
    res = run(shop(), [product(commission=None)])
    assert _skipped(res, "affiliate_rate", "a") == {"unknown_input"}
    res = run(shop(), [product(aff_gmv=0, commission=0)])
    assert _signal(res, "product", "affiliate_rate") is None
    assert _skipped(res, "affiliate_rate", "a") == set()


# ---- B3-7 Product · Discount: under the floor ----------------------------------------------
def test_product_under_its_floor_is_worth_each_sku_shortfall_times_its_units():
    prices = (
        SkuPrice("s1", price=D(90_000), floor=D(100_000), units=D(5)),  # 10,000 x 5
        SkuPrice("s2", price=D(95_000), floor=D(100_000), units=D(2)),  # 5,000 x 2
        SkuPrice("s3", price=D(120_000), floor=D(100_000), units=D(50)),  # above: 0
    )
    res = run(shop(), [product(sku_prices=prices, commission=0)])
    s = _signal(res, "product", "price_floor")
    assert s is not None and s.path == "below_floor"
    assert s.delta_profit == pytest.approx(60_000)
    assert s.current == pytest.approx(-10_000) and s.reference == 0.0
    assert "Shrink / end a discount; price up" in {st.name for st in s.strategies}


def test_product_floor_with_a_below_floor_sku_whose_units_are_unknown_is_skipped():
    prices = (
        SkuPrice("s1", price=D(90_000), floor=D(100_000), units=None),
        SkuPrice("s2", price=D(95_000), floor=D(100_000), units=D(2)),
    )
    res = run(shop(), [product(sku_prices=prices, commission=0)])
    assert _signal(res, "product", "price_floor") is None
    assert _skipped(res, "price_floor", "a") == {"unknown_input"}


def test_product_floor_unread_or_every_sku_above_gives_no_signal():
    res = run(shop(), [product(sku_prices=None, commission=0)])
    assert _skipped(res, "price_floor", "a") == {"unknown_input"}
    above = (SkuPrice("s1", price=D(110_000), floor=D(100_000), units=None),)
    res = run(shop(), [product(sku_prices=above, commission=0)])
    assert _signal(res, "product", "price_floor") is None
    assert _skipped(res, "price_floor", "a") == set()


# ---- B3-8 rule 2, rule 3, ROAS basis -------------------------------------------------------
def test_rule_two_a_cost_signal_under_one_percent_of_period_gmv_is_not_shown():
    # 1,000 x 5 = 5,000 < 1 % of the shop's 1,000,000
    prices = (SkuPrice("s1", price=D(99_000), floor=D(100_000), units=D(5)),)
    res = run(shop(), [product(sku_prices=prices, commission=0)])
    assert _signal(res, "product", "price_floor") is None


def test_rule_three_shop_discount_hidden_when_product_discount_cards_explain_over_half():
    # shop offers 16 % vs 10 %: 60,000; product floor shortfalls 36,000 = 60 % (cf. §9.1 59 %)
    prices = (SkuPrice("s1", price=D(91_000), floor=D(100_000), units=D(4)),)
    res = run(shop(offers=0.16), [product(sku_prices=prices, commission=0)])
    assert _signal(res, "product", "price_floor").delta_profit == pytest.approx(36_000)
    assert _signal(res, "shop", "offers_ratio") is None


def test_rule_three_shop_discount_is_the_unexplained_part_under_half():
    prices = (SkuPrice("s1", price=D(95_000), floor=D(100_000), units=D(4)),)  # 20,000 = 33 %
    res = run(shop(offers=0.16), [product(sku_prices=prices, commission=0)])
    s = _signal(res, "shop", "offers_ratio")
    assert s.path == "shop_card"
    assert s.delta_profit == pytest.approx(60_000 - 20_000)
    assert s.explained_share == pytest.approx(20_000 / 60_000)


def test_rule_three_shop_affiliate_explained_by_product_affiliate_cards():
    # shop affiliate: (9 % - 5 %) x 1,000,000 = 40,000; product loss 30,000 = 75 %
    p = product(commission=35_000, margin=0.10)  # 35,000 - 50,000 x 10 % = 30,000
    res = run(shop(commission=0.09, aff_orders=95), [p])
    assert _signal(res, "product", "affiliate_rate").delta_profit == pytest.approx(30_000)
    assert _signal(res, "shop", "affiliate_ratio") is None


def test_the_roas_signal_names_its_placed_basis():
    base = tuple(
        PeriodSums(
            orders=D(40),
            gmv=D(100_000),
            net_revenue_known=D(100_000),
            contribution=D(25_000),  # break-even ROAS 4
            profit=D(10_000),
        )
        for _ in range(12)
    )
    win = PeriodSums(
        orders=D(40),
        gmv=D(100_000),
        ads_spend=D(50_000),
        ads_gmv_direct=D(100_000),  # ROAS 2 < 4
    )
    res = run(shop(), [ItemSeries("a", win, base)])
    s = _signal(res, "product", "ads_roas")
    assert s is not None and "roas_basis:placed" in s.notes


def test_delta_profit_formulas_live_in_profit():
    assert profit.channel_loss(-120.0) == 120.0 and profit.channel_loss(5.0) is None
    assert profit.floor_shortfall([(100.0, 90.0, 2.0), (100.0, 110.0, 9.0)]) == 20.0
    assert profit.floor_shortfall([(100.0, 110.0, 9.0)]) is None


# ---- B3-1 / B3-2 adapter side --------------------------------------------------------------
def _row(**kw):
    base = {
        "item_id": "a",
        "end_day": END,
        "partial": False,
        "orders": 10,
        "gmv": D(1_000),
        "net_revenue_known": D(900),
        "net_revenue": D(900),
    }
    return {**base, **kw}


def test_the_adapter_hands_on_affiliate_gmv_and_orders_and_placed_ads_gmv():
    row = _row(
        affiliate_gmv=D(300),
        affiliate_orders=3,
        ads_spend=D(50),
        ads_gmv_direct=D(200),
        affiliate_commission=D(30),
    )
    sums = adapters.period_sums(row, "shopee", ads_read=True)
    assert (sums.affiliate_gmv, sums.affiliate_orders) == (D(300), D(3))
    assert (sums.ads_spend, sums.ads_gmv_direct) == (D(50), D(200))
    tiktok = adapters.period_sums(row, "tiktok", ads_read=False)
    assert tiktok.ads_gmv_direct is None and tiktok.ads_spend is None
    unknown = adapters.period_sums(_row(), "shopee", ads_read=True)
    assert unknown.affiliate_gmv is None and unknown.affiliate_orders is None


def test_the_adapter_puts_sku_prices_on_the_current_window_of_their_product_only():
    prices = {"a": (SkuPrice("s1", price=D(9), floor=D(10), units=D(1)),)}
    rows = [_row(), _row(item_id=None)]
    inp = adapters.engine_input("shopee", 7, END, rows, ads_read=True, sku_prices=prices)
    assert inp.products[0].sku_prices == prices["a"]
    assert inp.shop.sku_prices is None
    bare = adapters.engine_input("shopee", 7, END, rows, ads_read=True)
    assert bare.products[0].sku_prices is None
