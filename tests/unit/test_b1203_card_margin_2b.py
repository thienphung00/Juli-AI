"""Slice 2b: one ads card, one set of numbers -- BE CPA / AOV = 1 / BE ROAS (registry
``roas_break_even``), a new campaign reads the running campaign's ratio of sums, and the card
margins are the registry's ``margin`` / ``margin_contribution``. Synthetic shops only."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from juli_backend.services.metrics.compute import evaluate
from juli_backend.services.shopee_analytics.compute import AdsFigures, CampaignAlloc
from juli_backend.services.shopee_builder.engine_families.integrate import (
    campaign_break_even_roas,
    campaign_profit_per_order,
)
from juli_backend.services.shopee_profit import registry_ratios as rr
from juli_backend.services.shopee_profit.shop_profit import ProductProfit
from juli_backend.services.shopee_recommendations.evaluate import (
    campaign_profile,
    products_break_even_roas,
)

D = Decimal


def _prod(net: int, contribution: int, affiliate: int = 0) -> SimpleNamespace:
    return SimpleNamespace(
        buyer_paid_covered=D(net),
        contribution=D(contribution),
        organic_contribution=D(contribution + affiliate),
        gmv_covered=D(net),
    )


def _env(products: dict[str, SimpleNamespace], campaigns: list | None = None) -> SimpleNamespace:
    ads = SimpleNamespace(
        campaigns=campaigns or [],
        product_figures={k: AdsFigures(D(20_000), None, None) for k in products},
        product_spend={k: D(20_000) for k in products},
    )
    return SimpleNamespace(
        view=SimpleNamespace(ads=ads, profit=SimpleNamespace(products=products)),
        window_days=30,
        product=products.get,
    )


def _alloc(items: dict[str, Decimal]) -> CampaignAlloc:
    return CampaignAlloc(
        "c1", "Nhóm", sum(items.values(), D(0)), D(150_000), D(120_000), D(4), D(90), D(3000),
        True, items, "daily",
    )  # fmt: skip


TWO = {"A": _prod(100_000, 50_000, 10_000), "B": _prod(100_000, 20_000, 0)}


def _campaign_env() -> SimpleNamespace:
    return _env(TWO, [_alloc({"A": D(20_000), "B": D(10_000)})])


def test_break_even_fallback_uses_the_scope_margin_basis_when_the_campaign_has_no_profile():
    env = _env({"A": _prod(200_000, 80_000)})  # no campaign allocated: profile is None
    assert campaign_profile(env, "missing") is None
    assert campaign_break_even_roas(env, "missing", ["A"]) == D(200_000) / D(80_000)  # 2.5
    assert campaign_break_even_roas(env, "missing", ["nope"]) is None  # no basis
    assert campaign_break_even_roas(_env({"A": _prod(200_000, 0)}), "missing", ["A"]) is None


def test_affiliate_is_before_the_contribution_so_break_even_roas_is_2_250_not_2_368():
    pp = ProductProfit(
        product_id="p", orders=40, gmv=D(10_000_000), buyer_paid=D(9_000_000),
        buyer_paid_covered=D(9_000_000), gmv_covered=D(10_000_000), contribution=D(3_800_000),
        ad_spend=D(500_000), profit=D(3_100_000), line_ads_display=D(0),
        affiliate_commission=D(200_000),
    )  # fmt: skip
    assert pp.break_even_roas == D("2.25")
    assert pp.break_even_roas != D(9_000_000) / D(3_800_000)  # the old 2.368
    reg = evaluate(
        "roas_break_even",
        {
            "net_revenue_known": D(9_000_000), "cogs": D(4_000_000), "packaging": D(0),
            "fees": D(900_000), "shipping_net": D(100_000),
        },
    ).value  # fmt: skip
    assert reg is not None and abs(reg - D("2.25")) < D("0.1")


def test_be_cpa_over_aov_is_one_over_be_roas_on_a_two_product_campaign():
    env = _campaign_env()
    prof = campaign_profile(env, "c1")
    assert prof is not None
    be = prof["break_even_roas"]
    assert be == D(200_000) / D(80_000)  # ratio of sums: 2.5 (net 200k / contribution 80k)
    camp = SimpleNamespace(direct_gmv=D(1_200_000), direct_orders=D(40))
    cpa = campaign_profit_per_order(env, "c1", camp)
    aov = camp.direct_gmv / camp.direct_orders
    assert cpa is not None
    assert abs(cpa / aov - 1 / be) < D("0.0000001")
    assert abs(prof["rate"] - 1 / be) < D("0.0000001")  # profit before ads uses the same rate
    # profit before ads per day = direct GMV x the one rate / days
    assert prof["profit_before_ads_per_day"] == D(120_000) * prof["rate"] / 30


def test_new_campaign_break_even_equals_the_running_campaign_ratio_of_sums():
    env = _campaign_env()
    running = campaign_profile(env, "c1")
    assert running is not None
    new = products_break_even_roas(env, ["A", "B"])
    assert new == running["break_even_roas"]
    per_product = [
        rr.break_even_roas(p.buyer_paid_covered, p.organic_contribution) for p in TWO.values()
    ]
    assert new is not None and new != max(p for p in per_product if p is not None)  # not max()
    assert products_break_even_roas(env, ["unknown"]) is None
    assert products_break_even_roas(env, []) is None


def test_edge_cases_return_none_as_before():
    # no contribution known at all / no revenue: no break-even, no rate, no CPA
    env = _env({"A": _prod(0, 0)}, [_alloc({"A": D(20_000)})])
    prof = campaign_profile(env, "c1")
    assert prof is not None and prof["break_even_roas"] is None and prof["rate"] is None
    assert prof["profit_before_ads_per_day"] == D(0)
    camp = SimpleNamespace(direct_gmv=D(100_000), direct_orders=D(4))
    assert campaign_profit_per_order(env, "c1", camp) is None
    assert campaign_profit_per_order(_campaign_env(), "c1", None) is None  # missing ads history
    zero_orders = SimpleNamespace(direct_gmv=D(0), direct_orders=D(0))
    assert campaign_profit_per_order(_campaign_env(), "c1", zero_orders) is None
    assert campaign_profit_per_order(_campaign_env(), "nope", camp) is None
    assert rr.margin_contribution(None, D(100)) is None
    assert rr.margin_contribution(D(10), D(0)) is None
    assert rr.margin(D(10), None) is None


def test_card_margins_are_the_registry_margins():
    paid, cogs, fees, ads = D(1_000_000), D(400_000), D(100_000), D(50_000)
    comps = {
        "net_revenue_known": paid, "cogs": cogs, "packaging": D(0), "fees": fees,
        "shipping_net": D(0), "ads_spend": ads, "affiliate_commission": D(0),
        "other_marketing": D(0),
    }  # fmt: skip
    contribution = paid - cogs - fees
    # product.py waterfall margin_pct = (contribution - ad cost) / paid = registry margin
    reg = evaluate("margin", comps).value
    got = rr.margin(contribution - ads, paid)
    assert reg is not None and got is not None and abs(got * 100 - reg) < D("0.1")
    # bundle / add-on / price-line margin_pct = registry margin_contribution (before affiliate)
    reg_c = evaluate("margin_contribution", comps).value
    got_c = rr.margin_contribution(contribution, paid)
    assert reg_c is not None and got_c is not None and abs(got_c * 100 - reg_c) < D("0.1")
    assert got_c == D("0.5")
