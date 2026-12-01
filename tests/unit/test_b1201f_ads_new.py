"""Batch 1201-f, track t1 (owner #281 / #282 / #283 / #289): the new-ads forecast.

F1: bought clicks x the product's OWN conversion and order value -- own orders and source-row
clicks on the same days, the shortest window up to 60 days holding 30 own orders. F4: never from
a conversion over 100 %. F2: a product already advertised counts only the new money minus its
current ad spend. F3: several products show figures only when every one passes F1. Synthetic
rows, invented figures."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D
from types import SimpleNamespace
from typing import Any, cast

import pytest

from juli_backend.services.shopee_analytics import forecast_base, funnel, loaders
from juli_backend.services.shopee_analytics.product_ads import (
    CampaignDayRow,
    ProductAdsInput,
    ReportRow,
)
from juli_backend.services.shopee_analytics.windows import Window
from juli_backend.services.shopee_builder.engine.engine import run
from juli_backend.services.shopee_builder.engine_families import (
    FamilyRefused,
    families,
    integrate,
    measure,
)
from juli_backend.services.shopee_builder.engine_families.facts import (
    AdsFacts,
    AdsNewCampaign,
    OwnProduct,
)
from tests.unit.test_engine_families import base, camp

END = date(2026, 11, 30)
RATE = D("0.3")


def day(back: int) -> date:
    """``back`` days before the newest data day."""
    return END - timedelta(days=back)


def rows(
    per_day: dict[str, list[tuple[int, int | None, int, int]]],
    *,
    product_clicks: int = 999,
    unavailable: dict[str, frozenset[date]] | None = None,
) -> funnel.FunnelRows:
    """``item -> [(days back, source-row clicks, own orders, own GMV)]``. The product table
    carries its own (wrong) clicks, which the forecast must never read."""
    sources: list[funnel.SourceDay] = []
    products: list[funnel.ScopeDay] = []
    shop: dict[date, int] = {}
    for item, days in per_day.items():
        for back, clicks, orders, gmv in days:
            when = day(back)
            if clicks is not None:
                sources.append(
                    funnel.SourceDay(
                        when, item, "the_san_pham_khac", clicks * 20, clicks, 0, D(0), None
                    )
                )
            products.append(funnel.ScopeDay(when, item, orders, D(gmv), None, 5000, product_clicks))
            shop[when] = shop.get(when, 0) + orders
    return funnel.FunnelRows(
        Window(day(59), END),
        tuple(sources),
        tuple(funnel.ScopeDay(d, None, n, D(n * 100_000), None) for d, n in shop.items()),
        tuple(products),
        unavailable or {},
    )


def steady(item: str, clicks: int, orders: int, aov: int, n: int, start: int = 0):
    return {item: [(b, clicks, orders, orders * aov) for b in range(start, start + n)]}


# -- F1: the product's own conversion -------------------------------------------------------------


def test_own_conversion_takes_the_shortest_window_with_30_own_orders():
    # 3 orders a day: 14 days hold 42
    got = forecast_base.own_conversion(rows(steady("i1", 50, 3, 100_000, 60)), "i1")
    assert (got.window, got.days, got.orders, got.clicks, got.gmv) == (
        14,
        14,
        D(42),
        D(700),
        D(4_200_000),
    )
    # 1 order a day: 14 days hold 14, 30 days hold 30
    got = forecast_base.own_conversion(rows(steady("i1", 50, 1, 100_000, 60)), "i1")
    assert (got.window, got.orders, got.clicks) == (30, D(30), D(1500))


def test_own_conversion_counts_orders_only_on_days_with_source_clicks_never_product_clicks():
    data = {
        "i1": [(b, 40, 1, 100_000) for b in range(0, 10)]
        # no traffic read on these days: their orders stay out of both sides
        + [(b, None, 9, 900_000) for b in range(10, 20)]
        # a zero-sale day keeps its clicks
        + [(b, 40, 0, 0) for b in range(20, 25)]
        + [(b, 40, 2, 200_000) for b in range(30, 45)]
    }
    got = forecast_base.own_conversion(rows(data), "i1")
    assert got.window == 60  # the 30 days hold 90 more orders, none on a day with clicks
    assert got.days == 30 and got.orders == D(40) and got.clicks == D(1200)
    assert got.gmv == D(4_000_000)


def test_own_conversion_leaves_unavailable_days_out_of_both_sides():
    data = rows(steady("i1", 50, 3, 100_000, 30), unavailable={"i1": frozenset({day(0), day(1)})})
    got = forecast_base.own_conversion(data, "i1")
    assert (got.window, got.days, got.orders, got.clicks) == (14, 12, D(36), D(600))


def test_own_conversion_under_30_orders_reports_the_widest_window():
    got = forecast_base.own_conversion(rows(steady("i1", 50, 1, 100_000, 20)), "i1")
    assert got.window == 60 and got.orders == D(20)


def own_product(data: funnel.FunnelRows, item: str = "i1", rate: D | None = RATE) -> OwnProduct:
    return OwnProduct(forecast_base.own_conversion(data, item), rate)


def setup(*items: str, days: int = 10, budget: int = 100_000, **kw: Any) -> AdsNewCampaign:
    return AdsNewCampaign(
        item_ids=items or ("i1",),
        daily_budget=D(budget),
        start=date(2026, 12, 2),
        end=date(2026, 12, 2) + timedelta(days=days - 1),
        **kw,
    )


def ads(own: dict[str, OwnProduct], current: D | None = D(0)) -> AdsFacts:
    # CPM 2.000đ, CTR 3 %; the campaign's own CTOR (2 %) and AOV (100.000đ) are not used
    return AdsFacts(campaigns=(camp(),), own=own, current_spend=current)


GOOD = own_product(rows(steady("i1", 50, 3, 200_000, 30)))  # CTOR 6 %, AOV 200.000đ


def added(result: Any, field: str) -> D:
    return getattr(result.likely, field) - getattr(result.before, field)


def test_new_ads_orders_come_from_bought_clicks_times_the_own_conversion_and_order_value():
    o = families.ads_option(setup(), ads({"i1": GOOD}))
    r = run(base(), o)
    # 1.000.000đ / CPM 2.000 x 1000 = 500.000 views x CTR 3 % = 15.000 clicks x 6 % = 900 orders
    assert r.estimable and added(r, "orders") == pytest.approx(D(900))
    assert added(r, "gmv") == pytest.approx(D(900) * D(200_000))
    # #121: orders x profit per order (own rate x own AOV) minus spend
    assert added(r, "profit") == pytest.approx(D(900) * RATE * D(200_000) - D(1_000_000))
    assert r.cost_total == D(1_000_000)
    assert float(r.break_even_orders) == pytest.approx(1_000_000 / 60_000)


def test_an_unknown_contribution_rate_blanks_profit_only():
    o = families.ads_option(setup(), ads({"i1": replace(GOOD, contribution_rate=None)}))
    r = run(base(), o)
    assert r.estimable and r.likely.profit is None and added(r, "orders") > 0


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (rows(steady("i1", 50, 1, 100_000, 29)), "ads_few_orders"),
        (rows({"i1": [(b, None, 3, 300_000) for b in range(30)]}), "ads_no_clicks"),
        (rows(steady("i1", 2, 3, 100_000, 30)), "ads_conversion_over_100"),  # F4
        (rows(steady("i1", 0, 3, 100_000, 30)), "ads_conversion_over_100"),
    ],
)
def test_without_an_own_conversion_orders_gmv_profit_are_blank_cost_and_break_even_stay(data, code):
    o = families.ads_option(setup(), ads({"i1": own_product(data)}))
    r = run(base(), o)
    wire = r.json()
    assert not r.estimable and wire["reason_code"] == code and wire["reason_text"]
    delta = wire["delta"]
    assert delta["orders"]["value"] is None and delta["gmv"]["value"] is None
    assert delta["profit"] is None
    assert wire["cost"]["total"] == 1_000_000 and r.break_even_orders is not None
    assert wire["forecast"]["reason_code"] == code
    assert wire["forecast"]["metrics"]["orders"]["du_kien"] is None


def test_a_conversion_of_exactly_100_pct_is_still_shown():
    own = own_product(rows(steady("i1", 3, 3, 100_000, 30)))
    assert run(base(), families.ads_option(setup(), ads({"i1": own}))).estimable


def test_f1_reads_the_stored_clicks_as_they_are_a_doubled_product_day_halves_the_conversion():
    """The open double count (two traffic datasets summed into ``source_metrics_daily``, not
    fixed here): this fixture is the same product read once and twice. F1 has no second dedup,
    so the stored-twice rows give half the conversion; once the loader de-duplicates, F1 reads
    the single rows."""
    once = rows(steady("i1", 50, 3, 100_000, 14))
    twice = replace(once, sources=tuple(replace(s, clicks=2 * s.clicks) for s in once.sources))
    a, b = (forecast_base.own_conversion(x, "i1") for x in (once, twice))
    assert a.orders == b.orders and b.clicks == 2 * a.clicks
    r1, r2 = (
        run(base(), families.ads_option(setup(), ads({"i1": OwnProduct(x, RATE)}))) for x in (a, b)
    )
    assert added(r2, "orders") == pytest.approx(added(r1, "orders") / 2)


# -- F3: several products ---------------------------------------------------------------------


def two_products() -> dict[str, OwnProduct]:
    data = rows(
        steady("i1", 100, 5, 100_000, 30)  # 100 clicks a day, CTOR 5 %, AOV 100.000
        | steady("i2", 300, 3, 400_000, 30)  # 300 clicks a day, CTOR 1 %, AOV 400.000
    )
    return {"i1": own_product(data, "i1", D("0.5")), "i2": own_product(data, "i2", D("0.1"))}


def test_several_products_split_the_bought_clicks_by_their_own_clicks_per_day():
    r = run(base(), families.ads_option(setup("i1", "i2"), ads(two_products())))
    clicks = D(15_000)
    o1, o2 = clicks * D("0.25") * D("0.05"), clicks * D("0.75") * D("0.01")
    assert added(r, "orders") == pytest.approx(o1 + o2)
    assert added(r, "gmv") == pytest.approx(o1 * 100_000 + o2 * 400_000)
    want = o1 * D("0.5") * 100_000 + o2 * D("0.1") * 400_000 - D(1_000_000)
    assert added(r, "profit") == pytest.approx(want)


def test_one_failing_product_blanks_the_campaign_and_keeps_the_cost():
    own = two_products()
    own["i2"] = own_product(rows(steady("i2", 50, 1, 100_000, 20)), "i2")
    r = run(base(), families.ads_option(setup("i1", "i2"), ads(own)))
    wire = r.json()
    assert not r.estimable and wire["reason_code"] == "ads_few_orders"
    assert wire["cost"]["total"] == 1_000_000 and wire["delta"]["gmv"]["value"] is None


def test_a_chosen_product_without_facts_fails():
    r = run(base(), families.ads_option(setup("i1", "i9"), ads({"i1": GOOD})))
    assert not r.estimable and r.json()["reason_code"] == "ads_no_clicks"


def test_an_unknown_rate_of_one_product_blanks_the_campaign_profit():
    own = two_products()
    own["i2"] = replace(own["i2"], contribution_rate=None)
    r = run(base(), families.ads_option(setup("i1", "i2"), ads(own)))
    assert r.estimable and r.likely.profit is None


# -- F2: a product that is already advertised -----------------------------------------------------


def with_current(current: D | None, **kw: Any) -> Any:
    return run(base(), families.ads_option(setup(**kw), ads({"i1": GOOD}, current)))


def test_no_current_ads_is_unchanged():
    r = with_current(D(0))
    assert added(r, "orders") == pytest.approx(D(900)) and r.cost_total == D(1_000_000)


def test_a_higher_budget_counts_only_the_extra_money():
    r = with_current(D(600_000))  # extra 400.000đ -> 200.000 views -> 6.000 clicks -> 360 đơn
    assert r.cost_total == D(400_000)
    assert added(r, "orders") == pytest.approx(D(360))
    assert added(r, "gmv") == pytest.approx(D(360) * 200_000)
    assert added(r, "profit") == pytest.approx(D(360) * 60_000 - 400_000)
    assert r.json()["cost"]["text"].startswith("Chi phí 400")


def test_an_equal_budget_adds_nothing_and_costs_nothing():
    r = with_current(D(1_000_000))
    assert r.cost_total == 0 and added(r, "orders") == pytest.approx(D(0))
    assert added(r, "profit") == pytest.approx(D(0))
    assert r.json()["cost"]["text"].startswith("Không có chi phí thêm")
    assert r.break_even_orders is None


def test_a_lower_budget_shows_fewer_orders():
    r = with_current(D(1_050_000))  # 50.000đ less -> 45 orders fewer (the scope sells 95)
    assert r.cost_total == D(-50_000)
    assert added(r, "orders") == pytest.approx(D(-45))
    assert added(r, "gmv") == pytest.approx(D(-45) * 200_000)
    assert added(r, "profit") == pytest.approx(D(-45) * 60_000 + 50_000)
    wire = r.json()
    assert wire["delta"]["orders"]["value"] == -45
    assert wire["cost"]["text"].startswith("Chi phí giảm 50")
    assert r.break_even_orders is None


def test_a_much_lower_budget_never_takes_the_total_below_zero():
    r = with_current(D(40_000_000))  # would remove 35.100 orders of the 95 the scope sells
    assert r.likely.orders == 0 and r.likely.gmv == 0
    assert added(r, "orders") == -r.before.orders
    for row in r.likely.by_source.values():
        assert row["orders"] >= 0 and row["gmv"] >= 0
        assert row["views"] is None or row["views"] >= 0
    assert added(r, "profit") == pytest.approx(-r.before.orders * 60_000 - r.cost_total, abs=1)


def test_a_removal_bigger_than_the_card_source_comes_out_of_the_other_sources():
    r = with_current(D(1_100_000))  # 90 orders: more than Thẻ sản phẩm's 67, less than the 95
    card = r.before.by_source["the_san_pham_khac"]["orders"]
    assert card < 90 < r.before.orders
    assert added(r, "orders") == pytest.approx(D(-90))
    assert r.likely.by_source["the_san_pham_khac"]["orders"] == 0
    assert all(row["orders"] >= 0 for row in r.likely.by_source.values())


def test_a_drop_within_the_products_normal_swing_is_not_shown():
    swing = tuple(float(n) for n in (0, 40, 2, 55, 1, 60, 0, 35, 3, 50) * 3)
    noisy = replace(base(), daily=(("orders", swing),))
    o = families.ads_option(setup(), ads({"i1": GOOD}, D(1_001_000)))  # about one order fewer
    assert "orders" in run(noisy, o).within_noise


def test_a_roas_target_uses_the_expected_spend_as_the_new_money():
    hist = camp(daily_budget=D(100_000), days=10, roas_target=D("3.5"), spend=600_000)
    facts = AdsFacts(campaigns=(hist,), own={"i1": GOOD}, current_spend=D(200_000))
    o = families.ads_option(setup(roas_target=D("3.5")), facts)
    assert o.fixed_cost == D(600_000) - D(200_000)


def test_an_unknown_current_spend_refuses_with_its_own_reason():
    with pytest.raises(FamilyRefused) as e:
        families.ads_option(setup(), ads({"i1": GOOD}, None))
    assert e.value.code == "ads_spend_unknown" and e.value.text


def test_under_30_orders_with_a_known_spend_costs_the_extra_money_only():
    own = {"i1": own_product(rows(steady("i1", 50, 1, 100_000, 20)))}
    r = run(base(), families.ads_option(setup(), ads(own, D(600_000))))
    assert not r.estimable and r.cost_total == D(400_000)


# -- F2: the current ad spend of the chosen products ------------------------------------------

WIN = Window(day(29), END)


def ads_env(inp: ProductAdsInput) -> Any:
    return SimpleNamespace(view=SimpleNamespace(window=WIN, data=SimpleNamespace(product_ads=inp)))


def connector(
    spend: dict[str, dict[int, int]],
    shares: dict[str, dict[str, int]],
    read: range = range(30),
    types: dict[str, str] | None = None,
) -> ProductAdsInput:
    """``campaign -> {days back: spend}`` read by the Connector, and each campaign's by-product
    report (``item -> spend``) over the window."""
    days = {(key, day(b)): D(v) for key, by_day in spend.items() for b, v in by_day.items()}
    return ProductAdsInput(
        campaign_days=days,
        covered_days=frozenset(day(b) for b in read),
        day_rows={k: CampaignDayRow(v, ad_type=(types or {}).get(k[0])) for k, v in days.items()},
        report_rows=[
            ReportRow(key, item, WIN.start, WIN.end, D(v))
            for key, by_item in shares.items()
            for item, v in by_item.items()
        ],
    )


def every(spend: int, backs: range = range(30)) -> dict[int, int]:
    return dict.fromkeys(backs, spend)


def test_current_spend_is_the_mean_of_the_newest_read_days_times_the_campaign_days():
    spent = every(10_000, range(0, 10)) | every(40_000, range(10, 30))
    inp = connector({"c": spent}, {"c": {"i1": 3, "i2": 1}})
    # 10 days: the newest 10 read days -> 7.500đ a day for i1
    assert integrate.current_ad_spend(ads_env(inp), ("i1",), 10) == D(75_000)
    # 60 days: the mean of the last 30 read days x 60
    got = integrate.current_ad_spend(ads_env(inp), ("i1",), 60)
    assert got == pytest.approx((D(7_500) * 10 + D(30_000) * 20) / 30 * 60)


def test_current_spend_skips_days_that_were_not_read():
    inp = connector({"c": every(10_000, range(2, 30))}, {"c": {"i1": 1}}, read=range(2, 30))
    assert integrate.current_ad_spend(ads_env(inp), ("i1",), 7) == D(70_000)


def test_current_spend_of_several_products_is_their_sum():
    inp = connector({"c": every(10_000), "d": every(6_000)}, {"c": {"i1": 1}, "d": {"i2": 1}})
    assert integrate.current_ad_spend(ads_env(inp), ("i1", "i2"), 10) == D(160_000)


def test_a_product_in_no_campaign_has_no_current_spend():
    inp = connector({"c": every(10_000)}, {"c": {"i2": 1}})
    assert integrate.current_ad_spend(ads_env(inp), ("i1",), 10) == D(0)
    shop_plus = connector(
        {"s": every(5_000)}, {}, types={"s": "shop_gmv_max"}
    )  # no product campaign
    assert loaders.ad_type_class("shop_gmv_max") == loaders.AD_SHOP_PLUS
    assert integrate.current_ad_spend(ads_env(shop_plus), ("i1",), 10) == D(0)


@pytest.mark.parametrize(
    "inp",
    [
        ProductAdsInput(),  # nothing was read
        connector({"c": every(10_000)}, {}),  # a spending campaign without a by-product report
        connector({"c": every(10_000)}, {"c": {"i1": 0}}),  # listed, no cost basis
    ],
)
def test_current_spend_is_unknown_when_it_cannot_be_attributed(inp):
    assert integrate.current_ad_spend(ads_env(inp), ("i1",), 10) is None


def test_a_report_without_connector_days_still_reads():
    inp = ProductAdsInput(report_rows=[ReportRow("c", "i1", WIN.start, WIN.end, D(300_000))])
    assert integrate.current_ad_spend(ads_env(inp), ("i1",), 10) == D(100_000)


def test_own_rates_are_the_only_conversion_the_family_reads():
    got = measure.own_rates(("i1",), {"i1": GOOD})
    assert not isinstance(got, str)
    assert (got.ctor, got.aov, got.profit_per_order) == (D("0.06"), D(200_000), D(60_000))


def test_ads_option_needs_no_campaign_conversion():
    """A history campaign with impressions and clicks but no order still gives CPM and CTR."""
    facts = AdsFacts(campaigns=(camp(orders=0, gmv=0),), own={"i1": GOOD})
    assert run(base(), families.ads_option(setup(), facts)).estimable


def test_the_signed_floor_leaves_a_normal_addition_alone():
    o = families.ads_option(setup(), ads({"i1": GOOD}))
    assert cast(Any, o.drivers[0].added).signed is False
