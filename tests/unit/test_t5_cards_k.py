"""b9 t5-cards-k: the kind label per card, the Đo lường row at day N/N, the Tối ưu fields."""

from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace

from juli_backend.services.shop_proposals import lifecycle
from juli_backend.services.shopee_recommendations import execution_state as es
from juli_backend.services.shopee_recommendations import kinds
from juli_backend.services.shopee_recommendations.kinds import FAMILY_LABELS, KINDS
from tests.unit.test_p100_execution_state import _card

START = datetime(2026, 11, 1)
RUNNING = {
    "days_measured": 7,
    "metrics": {"gmv": {"thuc_te": 1_200_000, "delta_pct": 0.1}},
}


def _row(today, *, reading=None, final=False, closed=False, running=None):
    return es.measurement_row(
        _card(),
        started=START,
        today=today,
        window_days=7,
        window_closed=closed,
        reading=reading,
        final=final,
        running_actual=running,
    )


def test_kind_label_is_the_kind_not_its_family():
    assert kinds.kind_label("add_on") == KINDS["add_on"].label
    assert kinds.kind_label("add_on") != FAMILY_LABELS[KINDS["add_on"].family]
    assert kinds.kind_label("no_such_kind", "x") == "x"


def test_combo_family_kinds_read_by_their_own_label():
    for kind in ("add_on", "gift", "variation_set"):
        assert kinds.kind_label(kind) != FAMILY_LABELS["combo"], kind


def test_day_n_of_n_is_never_still_measuring():
    row = _row(date(2026, 11, 8))  # day 7 of 7, window not closed, no final reading
    assert row["days_measured"] == 7 and row["window_elapsed"] is True
    assert row["verdict"] != es.VERDICT_RUNNING


def test_mid_window_is_still_measuring():
    row = _row(date(2026, 11, 4))
    assert row["verdict"] == es.VERDICT_RUNNING and row["window_elapsed"] is False


def test_measure_days_fields_feed_the_x_of_n_label():
    row = _row(date(2026, 11, 8), running=RUNNING)
    assert (row["data_days_measured"], row["measure_days_total"]) == (7, 7)
    assert _row(date(2026, 11, 4))["data_days_measured"] == 0


def test_a_verdict_carries_its_actuals_or_is_withheld():
    with_actuals = _row(date(2026, 11, 8), reading={"impact_pct": 0.3}, final=True, closed=True)
    assert with_actuals["verdict"] == es.VERDICT_ABOVE
    assert with_actuals["verdict_actuals"]["reading_change_pct"] == {"ctr": 0.3}
    bare = _row(date(2026, 11, 8), reading=None, final=True, closed=True)
    assert bare["verdict"] == es.VERDICT_NONE
    assert bare["actual_missing_reason"]


def test_actuals_clear_the_missing_reason():
    row = _row(date(2026, 11, 8), running=RUNNING)
    assert row["actual_missing_reason"] is None
    assert row["verdict_actuals"]["metrics"]["gmv"]["thuc_te"] == 1_200_000


def _opt(state, reason=None):
    p = SimpleNamespace(id="c1", code="X-1", item_id="p1")
    card = {"change_kind": "title", "forecast": {"estimable": True}}
    st = {"state": state, "closed_reason": reason}
    return es._optimize_fields(p, card, st, {"verdict": "x"}, {"actual": {"days": 7}})


def test_optimize_button_on_measured_and_finished_closed_only():
    assert _opt(lifecycle.STATE_MEASURED)["can_optimize"] is True
    assert _opt(lifecycle.STATE_CLOSED, lifecycle.CLOSED_FINISHED)["can_optimize"] is True
    assert _opt(lifecycle.STATE_CLOSED, lifecycle.CLOSED_INCONCLUSIVE)["can_optimize"] is False
    assert _opt(lifecycle.STATE_MEASURING)["optimize"] is None


def test_optimize_context_hands_expected_and_measured_to_chat():
    ctx = _opt(lifecycle.STATE_MEASURED)["optimize"]
    assert ctx["expected"] == {"estimable": True} and ctx["measured"] == {"days": 7}
    assert ctx["card_id"] == "c1" and ctx["product_id"] == "p1"


# ---------------------------------------------------------------- R5: kind x forecast field


def _forecast(kind):
    import dataclasses

    from juli_backend.services.shopee_recommendations import forecast
    from tests.unit.test_p98_plan_results import result

    r = dataclasses.replace(
        result(1_000_000, 10, 300_000, lo=100_000, hi=500_000, days=7), kind=kind
    )
    return forecast.forecast_of(r, reason=None, data_through=date(2026, 10, 7))


def test_every_shopee_kind_carries_gmv_cost_and_profit_delta():
    missing = []
    for kind in KINDS:
        fc = _forecast(kind)
        got = (
            fc["metrics"]["gmv"]["delta"],
            fc["cost"],
            fc["metrics"]["profit"]["delta"],
        )
        if any(v is None for v in got):
            missing.append(kind)
    assert missing == []


def test_a_card_without_a_result_names_what_is_missing():
    from juli_backend.services.shopee_recommendations import forecast

    for reason in ("not_computed", "no_estimate"):
        fc = forecast.forecast_of(None, reason=reason, data_through=None)
        assert fc["estimable"] is False
        assert fc["reason_code"] == reason and fc["reason_text"]
        assert fc["metrics"]["profit"]["delta"] is None


# ---------------------------------------------------------------- K3: faces


def test_image_url_is_renderable_never_a_raw_id():
    from juli_backend.services.shopee_recommendations.sheet import image_url_of

    assert image_url_of("https://cdn.example/a.jpg") == "https://cdn.example/a.jpg"
    assert image_url_of("/sample-shop/a.png") == "/sample-shop/a.png"
    assert image_url_of("vn-11134207-7r98o-abc123").startswith("https://down-vn.img.")
    assert image_url_of("not an image") is None and image_url_of(None) is None


def test_cover_step_has_an_image_url_and_no_raw_path_in_its_text():
    from juli_backend.services.shopee_recommendations.sheet import build_sheet

    before = {
        "cover_url": "/sample-shop/a.png",
        "text": "Ảnh bìa hiện tại (ảnh 1 trong 3): /sample-shop/a.png",
    }
    sheet = build_sheet("cover_image", {}, before, {"text": "Ảnh bìa mới: nền sáng"}, {})
    step = sheet["steps"][0]
    assert step["image_url"] == "/sample-shop/a.png"
    assert "/sample-shop" not in step["before"]


def test_current_roas_falls_back_to_the_campaigns_own_roas():
    from juli_backend.services.shopee_recommendations.cards import _current_of

    set_ev = SimpleNamespace(before={"roas_target": 4.0}, certain={"roas_direct": 3.1})
    unset_ev = SimpleNamespace(before={"roas_target": None}, certain={"roas_direct": 3.1})
    assert _current_of("roas_target", set_ev) == 4.0
    assert _current_of("roas_target", unset_ev) == 3.1
    assert _current_of("roas_target", None) is None


def test_old_names_are_gone_from_the_sheet_labels():
    from juli_backend.services.shopee_recommendations import sheet

    assert sheet.FIELD_LABELS["roas_target"] == "Mục tiêu ROAS"
    assert sheet.FIELD_LABELS["daily_budget"] == "Ngân sách hàng ngày"
    assert KINDS["ads_roas_target"].sliders[0].label == "Mục tiêu ROAS"
