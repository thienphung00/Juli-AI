"""Batch 1201-f, track t1 (owner #288): every blank forecast says its real blocking reason.

Old data (the newest order day more than 2 days old) is its own code with "Đơn hàng đến dd/mm";
no traffic-source or ad-history reason shows for it. Otherwise the reason is the note that
blocks, never the first note that happens to be there."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from types import SimpleNamespace
from typing import Any

import pytest

from juli_backend.services.shopee_analytics import materialize
from juli_backend.services.shopee_builder import reasons
from juli_backend.services.shopee_builder import service as builder
from juli_backend.services.shopee_builder import specs as sp
from juli_backend.services.shopee_builder.engine.contract import (
    CARD_SOURCES,
    DriverEffect,
    OptionInput,
    StaleMarker,
)
from juli_backend.services.shopee_builder.engine.engine import run
from juli_backend.services.shopee_builder.engine_families import (
    FamilyRefused,
    common,
    families,
    integrate,
)
from juli_backend.services.shopee_builder.engine_families.facts import (
    AdsFacts,
    AdsNewCampaign,
    AffiliateRateFacts,
)
from juli_backend.services.shopee_recommendations import forecast, result_store
from juli_backend.services.shopee_recommendations.loader import forecast_stale, load_env
from tests.support.shopee_reco import AS_OF, seed_reco_shop
from tests.unit.test_engine_families import base, camp
from tests.unit.test_p100_ads_edit import camp as edit_camp
from tests.unit.test_p100_ads_edit import evaluate as edit_evaluate
from tests.unit.test_p100_ads_edit import facts as edit_facts
from tests.unit.test_p100_ads_edit import spec as edit_spec
from tests.unit.test_shopee_reco_plan import _USER_IDS

ITEM = "1001"
LIVE_NOTE = "Nguồn Live chưa có dữ liệu nên không tính vào."
HIDDEN = {"no_driver_data", "ads_no_history", "needs_trial_run", "no_estimate"}
STALE = StaleMarker("orders", date(2026, 11, 28))


def reason(result: Any) -> tuple[str, str]:
    """The reason of the wire block, which the card's forecast block repeats."""
    wire = result.json()
    assert wire["forecast"]["reason_code"] == wire["reason_code"]
    assert wire["forecast"]["reason_text"] == wire["reason_text"]
    return wire["reason_code"], wire["reason_text"]


def ads_new(**facts_kw: Any) -> OptionInput:
    setup = AdsNewCampaign(("i1",), D(100_000), date(2026, 12, 2), date(2026, 12, 11))
    return families.ads_option(setup, AdsFacts(**facts_kw))


# -- F5b: old data --------------------------------------------------------------------------------


def test_old_orders_are_their_own_reason_with_the_day_before_any_other():
    for option in (
        ads_new(),  # would say "no ads history"
        ads_new(campaigns=(camp(),)),  # would say "no clicks"
        OptionInput(
            kind="title",
            label="t",
            drivers=(DriverEffect("views", CARD_SOURCES, "not_estimable", note="cần chạy thử"),),
            duration_days=None,
        ),
    ):
        result = run(replace(base(), stale=STALE), option)
        assert reason(result) == ("data_stale", "Đơn hàng đến 28/11")


def test_old_traffic_only_has_its_own_code():
    result = run(replace(base(), stale=StaleMarker("traffic", date(2026, 11, 27))), ads_new())
    assert reason(result) == ("traffic_stale", "Lưu lượng đến 27/11")


def test_the_dated_sentence_survives_the_stored_result():
    """A card keeps ``core`` (notes, no marker): the rebuilt result says the same."""
    result = run(replace(base(), stale=STALE), ads_new())
    rebuilt = result_store.option_of(result_store.core_of(result))
    assert reason(rebuilt) == ("data_stale", "Đơn hàng đến 28/11")
    assert "data_stale" not in reasons.REASON_TEXT  # a table rewrite must keep the day


def test_a_stale_ads_edit_shows_no_ad_history_sentence():
    option, _ = edit_evaluate(edit_spec(lever="roas", roas_target=9), edit_facts())
    result = run(replace(base(), stale=STALE), option)
    assert reason(result)[0] == "data_stale"
    assert result.json()["ads"]["spend_text"] == "Đơn hàng đến 28/11"


@pytest.fixture
async def shop(session):
    seeded = await seed_reco_shop(session)
    await materialize.backfill_shop(session, seeded.shop_id)
    await session.commit()
    _USER_IDS[seeded.shop_id] = seeded.user.id
    return seeded


def clock(days_after: int) -> datetime:
    return datetime.combine(AS_OF + timedelta(days=days_after), datetime.min.time(), UTC).replace(
        hour=12, tzinfo=None
    )


VERSIONS = [
    sp.AdsNewSpec(
        kind="ads_new", campaign="single", item_ids=[ITEM], daily_budget=100_000,
        start=AS_OF, end=AS_OF + timedelta(days=13),
    ),
    sp.VoucherSpec(
        kind="voucher", scope="product", item_ids=[ITEM], discount_type="amount", value=5_000,
        min_spend=60_000,
    ),
]  # fmt: skip


@pytest.mark.parametrize(("age", "stale"), [(2, False), (3, True)])
async def test_the_builder_and_forecast_stale_use_one_rule_at_day_2_and_day_3(
    session, shop, age, stale
):
    env = await load_env(session, shop.shop_id, now=clock(age))
    marker = forecast_stale(env)
    assert (marker is not None) is stale
    out = await builder.evaluate_versions(
        session, shop.shop_id, VERSIONS, as_of=None, now=clock(age)
    )
    for version in out["versions"]:
        result = version["result"]
        code = None if result is None else result["reason_code"]
        if not stale:
            assert code not in ("data_stale", "traffic_stale")
            continue
        assert marker.dataset == "orders"
        text = f"Đơn hàng đến {marker.through:%d/%m}"
        assert reasons.stale_reason(marker) == {"reason_code": "data_stale", "reason_text": text}
        if result is None:  # refused: the refusal says the same
            assert version["result_refusal"] == {"code": "data_stale", "message": text}
            continue
        assert (result["reason_code"], result["reason_text"]) == ("data_stale", text)
        assert version["basis"]["reason_text"] == text
        assert not result["estimable"]


# -- F2: an unknown current spend leaves no result -----------------------------------------------


@pytest.mark.parametrize("stale", [False, True])
async def test_an_unknown_current_spend_blanks_every_figure_and_names_the_reason(
    session, shop, monkeypatch, stale
):
    monkeypatch.setattr(integrate, "current_ad_spend", lambda *_a: None)
    out = await builder.evaluate_versions(
        session, shop.shop_id, VERSIONS[:1], as_of=None, now=clock(3 if stale else 0)
    )
    version = out["versions"][0]
    assert version["ok"] and version["result"] is None  # no extra cost either
    code = version["result_refusal"]["code"]
    assert code == ("data_stale" if stale else "ads_spend_unknown")
    assert version["delta"]["profit"]["p50"] is None
    card = result_store.block_of(
        None, reason=code, start=None, targets=None, as_of=AS_OF, now=clock(0), hash_="x"
    )
    assert card["cost_total"] is None and card["forecast"]["reason_code"] == code


# -- F6: the blocking note, never notes[0] --------------------------------------------------------


def test_an_unused_source_is_not_the_reason():
    option = OptionInput(
        kind="title",
        label="t",
        drivers=(DriverEffect("views", CARD_SOURCES, "not_estimable", note="cần chạy thử"),),
        duration_days=None,
        note=LIVE_NOTE,
    )
    assert reason(run(base(), option))[0] == "needs_trial_run"
    assert reasons.code_for_note(LIVE_NOTE) == "no_estimate"


def test_a_driver_with_no_source_to_act_on_is_no_driver_data():
    option = OptionInput(
        kind="title",
        label="t",
        drivers=(DriverEffect("ctr", ("chenh_lech_nguon",), "prior"),),
        duration_days=None,
    )
    assert reason(run(base(), option))[0] == "no_driver_data"


def test_low_data_is_its_own_reason():
    option = OptionInput(
        kind="description_first_line",
        label="d",
        drivers=(DriverEffect("ctor", CARD_SOURCES, "prior"),),
        duration_days=None,
        note="Chưa tính được chi phí ưu đãi (thiếu giá vốn) — chưa có điểm hoà vốn.",
    )
    assert reason(run(replace(base(), low_data=("ctor",)), option))[0] == "low_data"


def test_new_ads_without_history_says_so_not_needs_a_trial_run():
    assert reason(run(base(), ads_new()))[0] == "ads_no_history"


def test_new_ads_fallback_note_is_not_the_reason():
    setup = AdsNewCampaign(
        ("i1",), D(100_000), date(2026, 12, 2), date(2026, 12, 11), roas_target=D(6)
    )
    option = families.ads_option(setup, AdsFacts(campaigns=(camp(),)))
    assert reason(run(base(), option))[0] == "ads_no_clicks"


def test_a_roas_target_no_campaign_runs_is_named():
    option, result = edit_evaluate(edit_spec(lever="roas", roas_target=6), edit_facts(cancel=None))
    assert reason(result)[0] == "ads_no_roas_target"


def test_a_full_budget_add_product_is_named():
    capped = edit_camp(spend=4_500_000)
    _, result = edit_evaluate(edit_spec(lever="add_product", item_id="i3"), edit_facts(capped))
    assert reason(result)[0] == "ads_budget_full"


def test_an_affiliate_without_orders_is_named():
    spec = sp.AffiliateSpec(kind="affiliate", item_id="i1", commission_pct=8)
    option = families.affiliate_rate_option(spec, AffiliateRateFacts("i1", D(0), 30))
    assert reason(run(base(), option))[0] == "affiliate_no_orders"
    with_orders = families.affiliate_rate_option(spec, AffiliateRateFacts("i1", D(1_000_000), 30))
    assert reason(run(base(), with_orders))[0] == "kol_first_sample"


def test_deal_soc_on_too_few_main_orders_still_says_so():
    option = OptionInput(
        kind="gift",
        label="g",
        drivers=(DriverEffect("aov", CARD_SOURCES, "prior"),),
        duration_days=7,
        note=common.NOTE_ATTACH_FEW_ORDERS,
        blocking_note=common.NOTE_ATTACH_FEW_ORDERS,
    )
    assert reason(run(replace(base(), low_data=("aov",)), option))[0] == "attach_few_orders"


def test_a_sum_of_targets_takes_the_reason_of_the_one_that_blocks():
    good = run(base(), OptionInput(
        kind="ads_budget", label="a",
        drivers=(DriverEffect("views", CARD_SOURCES, "prior"),), duration_days=7,
        note="Chiến dịch A.",
    ))  # fmt: skip
    bad = run(base(), replace(ads_new(), duration_days=7))
    assert reason(integrate.sum_results([good, bad], "x"))[0] == "ads_no_history"


def test_every_new_code_has_a_short_sentence():
    for code in (
        "ads_few_orders",
        "ads_no_clicks",
        "ads_conversion_over_100",
        "ads_spend_unknown",
        "ads_no_roas_target",
        "ads_budget_full",
        "affiliate_no_orders",
        "low_data",
    ):
        text = reasons.text_for(code)
        assert text != reasons.REASON_TEXT["no_estimate"] and len(text) <= 100


def test_family_refusal_keeps_the_dated_text():
    refusal = FamilyRefused("data_stale", "Đơn hàng đến 28/11")
    assert integrate.Evaluated(base(), None, refusal).refusal_json() == {
        "code": "data_stale",
        "message": "Đơn hàng đến 28/11",
    }
    assert forecast.forecast_of(None, reason="data_stale", data_through=None)["reason_code"] == (
        "data_stale"
    )
    assert reasons.text_for("data_stale") != reasons.REASON_TEXT["no_estimate"]


def test_stale_helpers_take_the_env_clock():
    env = SimpleNamespace(funnel_history=None, view=SimpleNamespace(data=None), today=None)
    assert forecast_stale(env) is None


@pytest.mark.parametrize("days", [14, 30])
@pytest.mark.parametrize("current", [D(0), D(400_000), D(9_000_000), None])
async def test_the_version_cost_is_the_extra_ad_money_for_any_length(
    session, shop, monkeypatch, days, current
):
    """The version's cost block never shows the whole budget where the extra money is lower,
    negative or unknown (a 30-day version used to read the certain layer's budget)."""
    monkeypatch.setattr(integrate, "current_ad_spend", lambda *_a: current)
    spec = VERSIONS[0].model_copy(update={"end": AS_OF + timedelta(days=days - 1)})
    out = await builder.evaluate_versions(session, shop.shop_id, [spec], as_of=AS_OF, now=clock(0))
    version = out["versions"][0]
    amount = version["cost"]["amount"]
    if current is None:
        assert version["result"] is None and amount is None
    else:
        assert version["result"]["cost"]["total"] == float(100_000 * days - current)
        assert amount == pytest.approx(float(100_000 * days - current))


def test_an_unpriced_profit_delta_carries_the_cost_missing_reason():
    from types import SimpleNamespace

    from juli_backend.services.shopee_recommendations import result_store

    def scen(profit):
        return SimpleNamespace(profit=profit, gmv=100.0, orders=2.0)

    unpriced = SimpleNamespace(
        estimable=True,
        before=SimpleNamespace(profit=None, gmv=50.0, orders=1.0),
        low=scen(None),
        likely=scen(None),
        high=scen(None),
    )
    out = result_store._delta(unpriced, "profit")  # type: ignore[arg-type]
    assert out is not None
    assert out["p50"] is None and out["reason_code"] == "profit_cost_missing"
    assert out["reason_text"] == "Chưa tính được lợi nhuận: sản phẩm chưa có giá vốn."
    priced = SimpleNamespace(
        estimable=True,
        before=SimpleNamespace(profit=10.0, gmv=50.0, orders=1.0),
        low=scen(12.0),
        likely=scen(15.0),
        high=scen(20.0),
    )
    assert result_store._delta(priced, "profit") == {"p10": 2.0, "p50": 5.0, "p90": 10.0}  # type: ignore[arg-type]
    assert result_store._delta(priced, "gmv") == {"p10": 50.0, "p50": 50.0, "p90": 50.0}  # type: ignore[arg-type]
