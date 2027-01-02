"""F6 (owner #92, reworked by owner #121 on 27/11): the Ads forecast.

Ads profit = orders × profit per order − spend = orders × (profit per order − CPA), on the
campaign's OWN products (direct GMV / direct orders); profit per order = contribution after giá
vốn, Shopee fees and vouchers (tag 1) = break-even CPA; ROAS hoà vốn = AOV ÷ profit per order.
No incrementality share. A change: Δ profit = Δ orders × profit per order − Δ spend, from the
campaign's own history at the targets / budgets it used; the range is only that history's spread.
Tổng quan keeps Shopee's all-credited GMV. Synthetic campaigns, invented figures."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal as D
from types import SimpleNamespace
from typing import Any, cast

import pytest

from juli_backend.services.shopee_analytics import loaders
from juli_backend.services.shopee_analytics.forecast_base import OwnConversion
from juli_backend.services.shopee_builder.engine.contract import Band
from juli_backend.services.shopee_builder.engine.engine import run
from juli_backend.services.shopee_builder.engine_families import (
    ads_edit,
    families,
    integrate,
    measure,
)
from juli_backend.services.shopee_builder.engine_families.facts import (
    AdsEditFacts,
    AdsFacts,
    AdsNewCampaign,
    OwnProduct,
)
from juli_backend.services.shopee_builder.engine_families.measure import (
    AdCampaignHist,
    CampaignDay,
)
from juli_backend.services.shopee_recommendations import config, forecast
from juli_backend.services.shopee_recommendations.loader import target_reliable
from tests.support.campaign_rows import campaign_row
from tests.unit.test_p100_ads_edit import BE_CPA, base, camp, evaluate, facts, spec

MARGIN = D("0.307")  # contribution ÷ GMV after giá vốn, Shopee fees and vouchers
AOV = D(100_000)


def own_campaign(key: str, roas: str) -> AdCampaignHist:
    """30 days, 1.000.000đ spend, own-product ROAS ``roas`` at a 100.000đ AOV."""
    gmv = D(1_000_000) * D(roas)
    return AdCampaignHist(
        key,
        frozenset({"i1"}),
        "product_search",
        D(1_000_000),
        D(500_000),
        D(10_000),
        gmv / AOV,
        gmv,
        days=30,
        daily_budget=D(50_000),
        gmv=gmv * 2,  # Shopee credits other products too: Tổng quan's figure, not the card's
    )


def own_facts(c: AdCampaignHist) -> AdsEditFacts:
    return AdsEditFacts(
        campaign=c,
        name=c.key,
        daily_budget=c.daily_budget,
        campaigns=(c,),
        profit_per_order_before_ads=AOV * MARGIN,
        cancel_rate=D(0),
        break_even_roas=D(1) / MARGIN,  # the registry's roas_break_even, handed in by the facts
    )


def tday(target: str, spend: int, gmv: int, budget: int = 150_000, ok: bool = True):
    return CampaignDay(D(spend), D(budget), roas_target=D(target), gmv=D(gmv), target_reliable=ok)


# -- profit = orders × (profit per order − CPA) on the own products ------------------------------


def test_sanity_campaign_a_positive_b_negative_break_even_roas_3_26():
    a = ads_edit.ads_edit_option(
        spec(lever="budget", daily_budget=50_000), own_facts(own_campaign("A", "4.0"))
    )
    b = ads_edit.ads_edit_option(
        spec(lever="budget", daily_budget=50_000), own_facts(own_campaign("B", "2.5"))
    )
    assert a.ads is not None and b.ads is not None
    # A: 40 đơn × 30.700 − 1.000.000 = +228.000đ; B: 25 × 30.700 − 1.000.000 = −232.500đ
    assert a.ads.profit_after_ads(a.ads.spend_now, a.ads.orders_now) == pytest.approx(D(228_000))
    assert b.ads.profit_after_ads(b.ads.spend_now, b.ads.orders_now) == pytest.approx(D(-232_500))
    assert a.ads.break_even_roas == pytest.approx(D(1) / MARGIN)  # 3,257
    assert float(a.ads.break_even_roas) == pytest.approx(3.26, abs=0.005)
    assert b.ads.break_even_roas == a.ads.break_even_roas
    assert a.ads.gmv_now == pytest.approx(D(4_000_000))  # own products, not Shopee's 8.000.000


def test_profit_per_order_is_own_aov_over_the_registry_break_even_roas():
    """Slice 2b: BE CPA = AOV / registry roas_break_even, so BE CPA / AOV = 1 / BE."""
    be = 1 / MARGIN
    monkeypatch_prof = {"break_even_roas": be}
    c = own_campaign("A", "4.0")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(integrate, "campaign_profile", lambda _env, _key: monkeypatch_prof)
        got = integrate.campaign_profit_per_order(cast(Any, None), "A", c)
        assert got is not None and abs(got - AOV * MARGIN) < D("0.000001")
        assert abs(got / AOV - 1 / be) < D("0.000000001")
        mp.setattr(integrate, "campaign_profile", lambda _env, _key: None)
        assert integrate.campaign_profit_per_order(cast(Any, None), "A", c) is None
        mp.setattr(integrate, "campaign_profile", lambda _env, _key: {"break_even_roas": None})
        assert integrate.campaign_profit_per_order(cast(Any, None), "A", c) is None


def test_budget_change_profit_is_orders_times_profit_per_order_minus_spend():
    """Cut 100.000 -> 80.000/day (uncapped): Δ spend −600.000đ, Δ orders −18 (confirmed):
    Δ profit = −18 × 50.000 + 600.000 = −300.000đ; every own-product order counts."""
    o, r = evaluate(spec(lever="budget", daily_budget=80_000), facts())
    assert r.likely.profit - r.before.profit == pytest.approx(-300_000, abs=1)
    assert o.drivers[0].added.extra_share == Band(D(1), D(1), D(1))
    assert not o.ends  # no day history: the range is the point
    assert r.low.profit == r.likely.profit == r.high.profit


def test_budget_change_range_is_the_own_roas_day_spread():
    days = tuple(
        CampaignDay(D(100_000), D(150_000), gmv=D(g))
        for g in (400_000, 500_000, 500_000, 500_000, 600_000)
    )
    o, r = evaluate(spec(lever="budget", daily_budget=80_000), facts(daily=days))
    assert len(o.ends) == 2
    low, mid, high = (s.profit - r.before.profit for s in (r.low, r.likely, r.high))
    assert low < mid < high and mid == pytest.approx(-300_000, abs=1)
    # P10 / P90 day = ×0,88 / ×1,12 of the mean: −18 × 1,12 × 50.000 + 600.000 = −408.000đ
    assert low == pytest.approx(600_000 - 18 * D("1.12") * BE_CPA, abs=1)


def test_an_always_on_campaign_gets_a_forecast_without_any_share():
    o, r = evaluate(spec(lever="budget", daily_budget=80_000), facts())
    assert r.estimable and o.drivers[0].basis == "measured"
    j = r.json()["ads"]
    assert j["incremental"] == {"share": None, "orders_all": -18, "orders_extra": None}


def test_the_forecast_block_is_forecast_2():
    o, r = evaluate(spec(lever="budget", daily_budget=80_000), facts())
    fc = forecast.forecast_of(r, reason=None, data_through=None)
    assert fc["schema"] == "forecast/2" and fc["estimable"] and fc["evidence"] == "measured"
    p = fc["metrics"]["profit"]
    assert p["low"] <= p["du_kien"] <= p["high"]


# -- GMV scope: the card = own products, Tổng quan = all credited ---------------------------------


def test_gmv_scope_card_own_products_overview_all_credited():
    o = ads_edit.ads_edit_option(
        spec(lever="budget", daily_budget=50_000), own_facts(own_campaign("A", "4.0"))
    )
    r = run(base(), o, seed=1).json()["ads"]
    assert r["roas_shopee"]["now"] == pytest.approx(4.0)  # the card's ROAS: own products
    assert r["roas_all"]["now"] == pytest.approx(8.0)  # Shopee's all-credited, reference
    # Tổng quan's ads day sums Shopee's all-credited GMV (row.gmv = broad_gmv), unchanged
    cell: list[D | None] = [D(0), D(0), D(0), D(0), D(0)]
    row = SimpleNamespace(gmv=D(8), orders=D(2), impressions=D(10), clicks=D(1))
    loaders._add_type_cell(cell, D(1), row)
    assert cell[1] == D(8)


# -- ROAS target between the targets used --------------------------------------------------------


def test_target_points_use_only_reliable_days():
    days = [tday("6", 90_000, 540_000)] * 6 + [tday("8", 60_000, 480_000, ok=False)] * 6
    pts = measure.target_points(days)
    assert [p.target for p in pts] == [D(6)]
    assert pts[0].utilisation == D("0.6") and pts[0].roas == D(6)


def test_a_target_between_two_used_targets_is_interpolated_with_the_neighbours_range():
    """Days at 6 (60 % of 150.000, own ROAS 6) and 8 (40 %, ROAS 8): at 7 -> 75.000/day, ROAS
    7; the range spans the two neighbours."""
    days = [tday("6", 90_000, 540_000)] * 6 + [tday("8", 60_000, 480_000)] * 6
    fit = measure.fit_target(measure.target_points(days), D(7))
    assert fit is not None and fit.basis == "interpolated"
    assert fit.utilisation == Band(D("0.4"), D("0.5"), D("0.6"))
    o, r = evaluate(spec(lever="roas", roas_target=7), facts(daily=tuple(days)))
    a = o.ads
    assert a.target_basis == "interpolated" and a.targets_used == (D(6), D(8))
    assert a.spend_after == D(75_000) * 30
    assert a.gmv_after == pytest.approx(D(75_000) * 7 * 30)
    assert a.spend_low == D(60_000) * 30 and a.spend_high == D(90_000) * 30
    assert r.low.profit < r.likely.profit < r.high.profit
    assert "Nội suy" in a.spend_text and o.drivers[0].basis == "measured"


def test_outside_the_used_targets_is_extrapolated_with_a_wider_range_never_no_forecast():
    """Fault 1: a campaign at 6 asked 7,2 had no history; now extrapolated, ±20 % spend."""
    c = camp(roas=D(6))
    o, r = evaluate(spec(lever="roas", roas_target=7.2), facts(c, campaigns=(c,)))
    a = o.ads
    assert a.target_basis == "extrapolated" and r.estimable
    assert a.spend_after == pytest.approx(D(3_000_000))
    assert a.spend_low == pytest.approx(D(2_400_000))
    assert a.spend_high == pytest.approx(D(3_600_000))
    assert "ngoại suy" in a.spend_text
    assert r.json()["ads"]["target"]["basis"] == "extrapolated"


def test_extrapolation_follows_the_slope_of_the_two_nearest_targets():
    days = [tday("4", 120_000, 480_000)] * 6 + [tday("6", 90_000, 540_000)] * 6
    fit = measure.fit_target(measure.target_points(days), D(8))
    assert fit is not None and fit.basis == "extrapolated" and fit.utilisation is not None
    assert fit.utilisation.p50 == D("0.4")  # 0,8 -> 0,6 per +2 -> 0,4 at 8
    assert fit.utilisation.p10 < fit.utilisation.p50 < fit.utilisation.p90


def test_new_campaign_counts_every_order_and_interpolates_spend():
    hist = (camp("c1", roas=D(4), spend=3_000_000), camp("c2", roas=D(8), spend=1_500_000))
    setup = AdsNewCampaign(
        ("i1",), D(150_000), date(2026, 11, 1), date(2026, 11, 30), roas_target=D(6)
    )
    # owner #281 (batch 1201-f): profit per order comes from the product's own rows
    own = {"i1": OwnProduct(OwnConversion(30, 30, D(100), D(3_000), D(10_000_000)), D("0.5"))}
    o = families.ads_option(setup, AdsFacts(campaigns=hist, own=own))
    assert o.ends and o.drivers[0].added.extra_share == Band(D(1), D(1), D(1))
    assert o.fixed_cost == pytest.approx(D(150_000) * D("0.5") * 30)  # between 66,7 % and 33,3 %
    r = run(base(), o, seed=1)
    assert r.estimable and r.low.profit <= r.likely.profit <= r.high.profit


# -- fault 3: a day's target is only its own when read on the day or the next ---------------------


def test_target_reliable_by_read_lag_in_vietnam_time():
    day = date(2026, 11, 20)
    assert target_reliable(day, datetime(2026, 11, 20, 20, 0, tzinfo=UTC))  # 21/11 03:00 +7
    assert not target_reliable(day, datetime(2026, 11, 22, 18, 0, tzinfo=UTC))  # 23/11 +7
    assert not target_reliable(day, None)
    assert not target_reliable(day, datetime(2026, 11, 19, 10, 0, tzinfo=UTC))


# -- fault 4: the ≤ 3,5 caution only when the current target is not already above ----------------


def _warn(snapshot_target: float | None, daily_target: str | None, new: float) -> list[str]:
    from juli_backend.services.shopee_builder.translate import _ads_warnings

    setting = SimpleNamespace(
        roas_target=None if daily_target is None else D(daily_target),
        roas_changes_7d=0,
        campaign_id="9",
        name="A",
    )
    info = (
        None if snapshot_target is None else {"campaign_id": "9", "roi_two_target": snapshot_target}
    )
    ctx = SimpleNamespace(
        env=SimpleNamespace(
            setting_for=lambda _k: setting, view=SimpleNamespace(ads=SimpleNamespace(campaigns=[]))
        ),
        campaigns=SimpleNamespace(match=lambda *_a: info),
    )
    s = SimpleNamespace(lever="roas", roas_target=new, campaign_key="c1")
    return [w["code"] for w in _ads_warnings(cast(Any, s), cast(Any, ctx))]


def test_hint_warning_reads_the_settings_snapshot_target():
    assert _warn(6.0, None, 7.2) == []  # the daily rows lost the target; the snapshot says 6
    assert _warn(6.0, "3", 7.2) == []
    assert _warn(3.0, None, 5.0) == ["ads_roas_above_hint"]
    assert _warn(None, "4", 5.0) == []


def test_engine_version_for_f6():
    assert config.ENGINE_VERSION == "2026-12-07.2"  # tag 6: card ROAS hoa von = registry


# -- the latest row's own (null) target means system-set -----------------------------------------


async def _settings(monkeypatch, rows):
    from juli_backend.services.shopee_recommendations import loader as reco_loader

    class _Repo:
        def __init__(self, _session):
            pass

        async def window(self, *_a, **_k):
            return rows

    monkeypatch.setattr(reco_loader, "PlatformDailyMetricsRepo", _Repo)
    window = SimpleNamespace(start=date(2026, 11, 1), end=date(2026, 11, 3))
    ctx = SimpleNamespace(purposes={})
    return await reco_loader.load_campaign_settings(
        cast(Any, None), uuid.uuid4(), cast(Any, ctx), cast(Any, window)
    )


def _row(day: int, extra: dict[str, Any]):
    return campaign_row(
        segment="c1",
        day=date(2026, 11, day),
        captured_at=datetime(2026, 11, day, 20, 0),
        order_type=None,
        platform_source="A",
        extra=extra,
    )


async def test_a_campaign_custom_then_system_set_has_a_null_target(monkeypatch):
    rows = [_row(1, {"roi_two_target": "4.5"}), _row(2, {"roi_two_target": None})]
    out = await _settings(monkeypatch, rows)
    assert out["c1"].roas_target is None


async def test_a_row_without_the_target_key_keeps_the_newest_known_target(monkeypatch):
    rows = [_row(1, {"roi_two_target": "4.5"}), _row(2, {"cost": "10"})]
    out = await _settings(monkeypatch, rows)
    assert out["c1"].roas_target == D("4.5")
    out = await _settings(monkeypatch, [_row(1, {"roi_two_target": "4.5"})])
    assert out["c1"].roas_target == D("4.5")
