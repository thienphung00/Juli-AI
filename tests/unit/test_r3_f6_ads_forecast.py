"""F6 (owner #92, forecast contract): the Ads forecast -- spend, Shopee-attributed GMV, ROAS hoà
vốn and a profit RANGE from "none of the attributed orders is extra" to "all of them is"; the ROAS
target interpolated between the targets the campaign actually used. Synthetic campaigns, invented
figures."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal as D
from types import SimpleNamespace
from typing import Any, cast

import pytest

from juli_backend.services.shopee_builder.engine.contract import Band
from juli_backend.services.shopee_builder.engine.engine import run
from juli_backend.services.shopee_builder.engine_families import ads_edit, families, measure
from juli_backend.services.shopee_builder.engine_families.facts import AdsFacts, AdsNewCampaign
from juli_backend.services.shopee_builder.engine_families.measure import AdDay, CampaignDay
from juli_backend.services.shopee_recommendations import config, forecast
from juli_backend.services.shopee_recommendations.loader import target_reliable
from tests.unit.test_p100_ads_edit import BE_CPA, base, camp, evaluate, facts, on_off, spec

ALWAYS_ON = tuple(AdDay(True, D(8), D(4)) for _ in range(30))  # no day without ads


def tday(target: str, spend: int, gmv: int, budget: int = 150_000, ok: bool = True):
    return CampaignDay(D(spend), D(budget), roas_target=D(target), gmv=D(gmv), target_reliable=ok)


# -- the range: none .. all of the attributed orders credited -------------------------------------


def test_incremental_range_is_none_to_all_with_a_measured_or_prior_middle():
    band, basis = measure.incremental_range(on_off())
    assert basis == "measured" and band == Band(D(0), D("0.5"), D(1))
    band, basis = measure.incremental_range(ALWAYS_ON)
    assert basis == "prior" and band == Band(D(0), measure.INCREMENTAL_MIDPOINT, D(1))


def test_an_always_on_campaign_gets_a_forecast_labelled_prior():
    """Fault 2: no day without ads -> still a forecast; the middle credits half (prior)."""
    o, r = evaluate(spec(lever="budget", daily_budget=80_000), facts(days=ALWAYS_ON))
    assert r.estimable and o.drivers[0].basis == "prior"
    assert ads_edit.NOTE_INCREMENTAL_PRIOR in (o.note or "")
    j = r.json()["ads"]["incremental"]
    assert j["basis"] == "prior" and j["share"] == 50.0
    assert j["share_low"] == 0.0 and j["share_high"] == 100.0


def test_low_is_none_credited_and_high_is_all_attributed_credited():
    """Budget cut 100.000 -> 80.000/day (uncapped): Δ spend −600.000đ over 30 days, Δ direct
    orders −18 (confirmed); Shopee ad GMV ÷ direct GMV = 18 ÷ 15 -> −21,6 attributed orders.
    Low (none extra) = +600.000đ; high (all extra) = 600.000 − 21,6 × 50.000 = −480.000đ."""
    o, r = evaluate(spec(lever="budget", daily_budget=80_000), facts())
    dp = [s.profit - r.before.profit for s in (r.low, r.likely, r.high)]
    lo, hi = min(dp), max(dp)
    assert hi == pytest.approx(600_000, abs=1)  # a cut: crediting none of the lost orders
    assert lo == pytest.approx(600_000 - D("21.6") * BE_CPA, abs=1)
    assert dp[1] == pytest.approx(600_000 - D("10.8") * BE_CPA, abs=1)  # measured 50 %
    assert o.ads.attributed_ratio == pytest.approx(D("1.2"))
    assert r.json()["ads"]["incremental"]["orders_attributed"] == pytest.approx(-22)


def test_a_raise_ranks_none_credited_as_low():
    c = camp(budget=100_000)
    o, r = evaluate(spec(lever="budget", daily_budget=150_000), facts(c, budget=D(100_000)))
    low, high = r.low.profit - r.before.profit, r.high.profit - r.before.profit
    assert low == pytest.approx(-1_500_000, abs=1)  # all of the extra spend, no extra order
    assert high > low and r.likely.profit - r.before.profit == pytest.approx(
        (low + high) / 2, abs=2
    )


def test_the_result_carries_spend_shopee_gmv_and_break_even_roas():
    o, r = evaluate(spec(lever="budget", daily_budget=80_000), facts(break_even_roas=D("3.2")))
    j = r.json()["ads"]
    assert j["spend"]["after"] == 2_400_000 and j["roas_shopee"]["now"] == pytest.approx(6.0)
    assert j["break_even_roas"] == pytest.approx(3.2)
    # without the campaign profile: direct AOV (150.000) ÷ break-even CPA (50.000) = 3
    o2 = ads_edit.ads_edit_option(spec(lever="budget", daily_budget=80_000), facts())
    assert o2.ads.break_even_roas == pytest.approx(D(3))


def test_the_forecast_block_is_forecast_2_with_a_profit_range():
    o, r = evaluate(spec(lever="budget", daily_budget=80_000), facts(days=ALWAYS_ON))
    fc = forecast.forecast_of(r, reason=None, data_through=None)
    assert fc["schema"] == "forecast/2" and fc["estimable"] and fc["evidence"] == "prior"
    p = fc["metrics"]["profit"]
    assert p["low"] < p["du_kien"] < p["high"]


# -- the ROAS target between the targets used ----------------------------------------------------


def test_target_points_use_only_reliable_days():
    days = [tday("6", 90_000, 540_000)] * 6 + [tday("8", 60_000, 480_000, ok=False)] * 6
    pts = measure.target_points(days)
    assert [p.target for p in pts] == [D(6)]
    assert pts[0].utilisation == D("0.6") and pts[0].roas == D(6)


def test_a_target_between_two_used_targets_is_interpolated():
    """Days at 6 (spends 60 % of 150.000, ROAS 6) and at 8 (40 %, ROAS 8): at 7 -> 50 %,
    ROAS 7, i.e. 75.000/day; the band = the two targets' span."""
    days = [tday("6", 90_000, 540_000)] * 6 + [tday("8", 60_000, 480_000)] * 6
    fit = measure.fit_target(measure.target_points(days), D(7))
    assert fit is not None and fit.basis == "interpolated"
    assert fit.utilisation == Band(D("0.4"), D("0.5"), D("0.6"))
    assert fit.roas is not None and fit.roas.p50 == D(7)
    o = ads_edit.ads_edit_option(
        spec(lever="roas", roas_target=7), facts(daily=tuple(days), campaigns=(camp(roas=D(6)),))
    )
    a = o.ads
    assert a.target_basis == "interpolated" and a.targets_used == (D(6), D(8))
    assert a.spend_after == D(75_000) * 30
    assert a.gmv_after == pytest.approx(D(75_000) * 7 * 30)
    assert "Nội suy" in a.spend_text


def test_outside_the_used_targets_is_extrapolated_with_a_wider_band_never_no_forecast():
    """Fault 1: a campaign at 6 asked 7,2 had no history. Now: from its own target (window
    totals at 6), extrapolated with a 20 % wider spend band."""
    c = camp(roas=D(6))
    o, r = evaluate(spec(lever="roas", roas_target=7.2), facts(c, campaigns=(c,)))
    a = o.ads
    assert a.target_basis == "extrapolated" and r.estimable
    assert a.spend_after == pytest.approx(D(3_000_000))
    assert a.spend_low == pytest.approx(D(2_400_000)) and a.spend_high == pytest.approx(
        D(3_600_000)
    )
    assert "ngoại suy" in a.spend_text
    assert r.json()["ads"]["target"]["basis"] == "extrapolated"


def test_extrapolation_follows_the_slope_of_the_two_nearest_targets():
    days = [tday("4", 120_000, 480_000)] * 6 + [tday("6", 90_000, 540_000)] * 6
    fit = measure.fit_target(measure.target_points(days), D(8))
    assert fit is not None and fit.basis == "extrapolated" and fit.utilisation is not None
    assert fit.utilisation.p50 == D("0.4")  # 0,8 -> 0,6 per +2 -> 0,4 at 8
    assert fit.utilisation.p10 < fit.utilisation.p50 < fit.utilisation.p90


def test_new_campaign_gets_a_range_and_interpolated_spend():
    hist = (camp("c1", roas=D(4), spend=3_000_000), camp("c2", roas=D(8), spend=1_500_000))
    setup = AdsNewCampaign(
        ("i1",), D(150_000), date(2026, 11, 1), date(2026, 11, 30), roas_target=D(6)
    )
    o = families.ads_option(
        setup, AdsFacts(campaigns=hist, days=ALWAYS_ON, profit_per_order=BE_CPA)
    )
    assert o.columns == "bounds" and o.drivers[0].basis == "prior"
    assert o.fixed_cost == pytest.approx(D(150_000) * D("0.5") * 30)  # between 66,7 % and 33,3 %
    r = run(base(), o, seed=1)
    assert r.estimable and r.low.profit - r.before.profit == pytest.approx(-o.fixed_cost, abs=1)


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


def test_engine_version_bumped_for_f6():
    assert config.ENGINE_VERSION >= "2026-11-27"
