"""F3 (owner 2026-11-25): one evidence step-down product -> similar -> shop -> prior; each step
widens; the level and its sample size are the forecast's evidence. Synthetic shops only."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D
from types import SimpleNamespace

import pytest

from juli_backend.services.shopee_builder import specs as sp
from juli_backend.services.shopee_builder.engine.contract import Band
from juli_backend.services.shopee_builder.engine_families import adapters, common, evidence
from juli_backend.services.shopee_builder.engine_families.facts import KolFacts
from juli_backend.services.shopee_builder.engine_families.families import (
    affiliate_option,
    voucher_option,
)
from juli_backend.services.shopee_builder.engine_families.measure import KolBeforeAfter, KolRates
from juli_backend.services.shopee_profit.order_profit import OrderLine
from juli_backend.services.shopee_recommendations.model import DiscountResponse
from tests.support.f3_backtest_shops import FakeShop, combo_shop, voucher_shop

CAT = ("Nhà cửa", "Bếp")


def info(price, path=CAT):
    return SimpleNamespace(category_path=path, current_price=D(price), list_price=D(price))


CATALOG = {
    "a": info(100_000),
    "b": info(120_000),  # same category, +20 %: similar
    "c": info(140_000),  # same category, +40 %: outside the band
    "d": info(100_000, ("Làm đẹp",)),  # other category
}


def test_similar_is_same_category_and_price_within_30_pct():
    shop = FakeShop([], CATALOG)
    assert evidence.similar_items(shop, ["a"]) == ("b",)
    assert [lv for lv, _, _ in evidence.levels_of(shop, ["a"])] == ["product", "similar", "shop"]
    assert [lv for lv, _, _ in evidence.levels_of(shop, [])] == ["shop"]  # a shop-wide option
    no_cat = FakeShop([], {"a": info(100_000, ()), "b": info(100_000, ())})
    assert evidence.similar_items(no_cat, ["a"]) == ()  # unknown category: no similar level


def test_each_step_down_widens_the_band():
    bands = {lv: evidence.rate_band(D(30), D(100), lv) for lv in ("product", "similar", "shop")}
    half = {lv: b.p50 - b.p10 for lv, b in bands.items()}
    assert bands["product"].p50 == bands["shop"].p50 == D("0.3")
    assert half["product"] < half["similar"] < half["shop"]
    assert half["similar"] >= half["product"] * D("1.5")
    assert half["shop"] >= half["product"] * 2
    # a measured rate's half band before widening is at least MIN_HALF of its level
    for lv in ("product", "similar", "shop"):
        got = evidence.rate_band(D(0), D(10_000), lv).p90
        assert got == evidence.MIN_HALF[lv] * evidence.WIDEN[lv]


def _without_own(shop: FakeShop, item: str) -> FakeShop:
    return replace(shop, lines=[ln for ln in shop.lines if ln.product_id != item])


def test_voucher_rho_steps_down_product_similar_shop_prior():
    shop = voucher_shop(1)
    own = evidence.voucher_rho(shop, ["p00"])
    assert own.level == "product" and own.n >= evidence.MIN_RHO_NEAR_ORDERS
    sim = evidence.voucher_rho(_without_own(shop, "p00"), ["p00"])
    assert sim.level == "similar" and sim.products > 1
    # no category: the whole shop
    flat = replace(shop, catalog={k: info(v.current_price, ()) for k, v in shop.catalog.items()})
    whole = evidence.voucher_rho(_without_own(flat, "p00"), ["p00"])
    assert whole.level == "shop"
    # category A's true rho is 35 %, B's 10 %: similar products are closer than the shop
    assert abs(sim.band.p50 - D("0.35")) < abs(whole.band.p50 - D("0.35"))
    assert evidence.voucher_rho(replace(shop, vouchers=[]), ["p00"]).level == "prior"
    prior = evidence.voucher_rho(replace(shop, vouchers=[]), ["p00"])
    assert prior.band == Band(*common.REACH)


def test_voucher_facts_and_option_carry_rho_and_its_evidence():
    shop = voucher_shop(2)
    spec = sp.VoucherSpec(
        kind="voucher", scope="product", item_ids=["p01"], discount_type="amount",
        value=20_000, min_spend=200_000,
    )  # fmt: skip
    f = adapters.voucher_facts(spec, shop)
    assert [e.driver for e in f.evidence] == ["voucher_takeup", "voucher_rho"]
    assert f.evidence[1].level == "product" and f.rho == f.evidence[1].band
    assert f.rho_basis == "product_history"
    opt = voucher_option(spec, f)
    aov = next(d for d in opt.drivers if d.metric == "aov")
    assert aov.basis == "product_history" and aov.upgrade_of == 0
    assert opt.offers[0].upgrade.share.p50 == f.rho.p50 * f.near_share
    assert opt.evidence == f.evidence


def test_voucher_takeup_is_one_per_shop_owner_116():
    shop = voucher_shop(3)
    assert evidence.voucher_takeup(shop).level == "prior"  # no voucher orders: the prior 40 %
    used = [replace(ln, shop_voucher_share=D(1_000)) if i % 3 == 0 else ln
            for i, ln in enumerate(shop.lines)]  # fmt: skip
    got = evidence.voucher_takeup(replace(shop, lines=used))
    assert got.level == "shop" and got.n > 0 and D("0.25") < got.band.p50 < D("0.45")
    assert got.band.p10 < got.band.p50 < got.band.p90
    assert adapters.shop_voucher_takeup(replace(shop, lines=used)) == (got.band.p50, "measured")


def test_combo_reach_steps_down_and_says_why_when_it_cannot():
    shop = combo_shop(1)
    band, note, own = evidence.combo_reach(shop, ["p00"], 2, D(1))
    assert own.level == "product" and band is not None and note is None
    band2, _, sim = evidence.combo_reach(_without_own(shop, "p00"), ["p00"], 2, D(1))
    assert sim.level == "similar" and band2 is not None
    assert (band2.p50 - band2.p10) > 0
    nothing = replace(shop, lines=[replace(ln, bundle_discount=D(0)) for ln in shop.lines])
    band3, note3, prior = evidence.combo_reach(nothing, ["p00"], 2, D(1))
    assert band3 is None and prior.level == "prior" and note3 == common.NOTE_COMBO_NO_HISTORY


def _resp(lo, hi, days=15, products=1):
    return DiscountResponse(lo, hi, "product_history", days, 75, products)


def test_price_response_product_then_similar_then_shop():
    catalog = {
        "a": info(100_000),
        "b": info(110_000),
        "c": info(95_000),
        "z": info(100_000, ("x",)),
    }
    own = _resp(0.01, 0.03)
    shop = FakeShop([], catalog, response_by_item={"a": own},
                    response_pool={"b": _resp(0.02, 0.04), "c": _resp(0.0, 0.02)},
                    response_shop=_resp(0.001, 0.005, products=3))  # fmt: skip
    assert evidence.price_response(shop, ["a"]) == (own, "product")
    no_own = replace(shop, response_by_item={})
    resp, level = evidence.price_response(no_own, ["a"])
    assert level == "similar" and resp.products == 2
    assert (resp.per_pct_low, resp.per_pct_high) == (0.01, 0.03)  # the median of b and c
    one_similar = replace(no_own, response_pool={"b": _resp(0.02, 0.04)})
    assert evidence.price_response(one_similar, ["a"])[1] == "shop"
    assert evidence.price_response(replace(one_similar, response_shop=None), ["a"]) is None
    w = evidence.widened_response(resp, "similar")
    assert w.per_pct_high - w.per_pct_low == pytest.approx(
        (resp.per_pct_high - resp.per_pct_low) * 1.5
    )


def test_price_lift_reads_the_level_and_widens_it():
    catalog = {"a": info(100_000), "b": info(110_000), "c": info(95_000)}
    pool = {"b": _resp(0.01, 0.03), "c": _resp(0.01, 0.03)}
    shop = FakeShop([], catalog, response_pool=pool)
    lead, ev = evidence.lift("product_discount", ["a"], shop, 10.0)
    assert ev.level == "similar" and ev.driver == "price_response" and lead.basis == "shop"
    own = replace(shop, response_by_item={"a": _resp(0.01, 0.03)})
    lead_own, ev_own = evidence.lift("product_discount", ["a"], own, 10.0)
    assert ev_own.level == "product" and lead_own.basis == "product_history"
    assert lead.band.p50 == lead_own.band.p50  # same response, wider band
    assert lead.band.p90 - lead.band.p10 > lead_own.band.p90 - lead_own.band.p10
    _, ev_none = evidence.lift("product_discount", ["a"], FakeShop([], catalog), 10.0)
    assert ev_none.level == "prior"


def _kol(orders_after):
    return KolBeforeAfter(14, 14, D(14), D(14 + orders_after), D(orders_after))


def _rates(handle):
    return KolRates(handle, handle, 30, D(1_000), D(50), D(10), D(1_000_000))


def test_kol_share_own_then_shop_then_not_estimable():
    facts = KolFacts(
        rates={k: _rates(k) for k in ("k1", "k2", "k3")},
        before_after={"k1": _kol(20), "k2": _kol(30)},
    )
    own, ev = evidence.kol_share(facts, "k1")
    assert ev.level == "product" and own is not None
    shop, ev_shop = evidence.kol_share(facts, "k3")  # no own before / after: the other two KOLs
    assert ev_shop.level == "shop" and ev_shop.n == 2 and shop is not None
    alone = KolFacts(rates=facts.rates, before_after={"k1": _kol(20)})
    none, ev_none = evidence.kol_share(alone, "k3")
    assert none is None and ev_none.level == "prior"  # d.9: measured only, no prior


def test_affiliate_option_uses_the_shop_level_for_an_unmeasured_kol():
    from juli_backend.services.shopee_builder.engine_families.facts import AffiliatePlan, KolChoice

    facts = KolFacts(
        rates={k: _rates(k) for k in ("k1", "k2", "k3")},
        before_after={"k1": _kol(20), "k2": _kol(30)},
    )
    plan = AffiliatePlan(kols=(KolChoice("k3", "k3", ("i1",), commission_pct=D(10)),))
    opt = affiliate_option(plan, facts)
    assert opt.drivers[0].basis == "shop" and opt.drivers[0].added is not None
    assert [e.level for e in opt.evidence] == ["shop"]
    measured = affiliate_option(
        AffiliatePlan(kols=(KolChoice("k1", "k1", ("i1",), commission_pct=D(10)),)), facts
    )
    assert measured.drivers[0].basis == "measured"


def test_forecast_block_keeps_its_shape_and_adds_the_levels():
    from juli_backend.services.shopee_builder.engine.engine import run
    from juli_backend.services.shopee_recommendations import forecast, result_store
    from tests.unit.test_funnel_engine import simple_base
    from tests.unit.test_funnel_engine import voucher_option as engine_voucher

    level = evidence.EvidenceLevel(
        "voucher_rho", "similar", 42, "đơn gần mức", Band(D("0.1"), D("0.2"), D("0.3")), D("1.5"), 4
    )
    r = run(simple_base(), replace(engine_voucher(), evidence=(level,)), seed=1)
    block = forecast.forecast_of(r, reason=None, data_through=date(2026, 11, 20))
    assert block["schema"] == "forecast/2" and block["evidence"] == r.basis
    (got,) = block["evidence_levels"]
    assert got["level"] == "similar" and got["n"] == 42 and got["basis"] == "shop"
    assert got["text"].endswith("(42 đơn gần mức)")
    back = result_store.option_of(result_store.core_of(r))
    assert back.evidence[0].level == "similar" and back.evidence[0].n == 42
    assert forecast.forecast_of(None, reason="x", data_through=None)["evidence_levels"] == []


def test_order_line_dates_parse_for_voucher_runs():
    v = SimpleNamespace(min_spend=D(1), starts_at="2026-11-01T00:00:00", ends_at="2026-11-03")
    bad = SimpleNamespace(min_spend=D(1), starts_at="nope", ends_at=None)
    assert evidence.voucher_runs(SimpleNamespace(vouchers=[v, bad])) == [
        (D(1), date(2026, 11, 1), date(2026, 11, 3))
    ]
    ln = OrderLine("o", "s", "i", date(2026, 11, 1) + timedelta(days=1), 1, D(1), D(1))
    assert evidence.order_values([ln]) == {"o": D(1)}
