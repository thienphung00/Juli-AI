"""Batch 1203b chat track: window honesty, freshness in the answer body, two named months, one
rolling-window rule with the dashboard, deleted-product placeholder, card gate g1, empty forecast.
Synthetic data; no LLM."""

from __future__ import annotations

from datetime import date
from typing import Any

from juli_backend.services.analytics_agent import cards, present, readable, routing, windows
from juli_backend.services.analytics_agent.chains import ChainResult, Finding
from juli_backend.services.analytics_agent.data_service import is_deleted_name
from juli_backend.services.analytics_agent.labels import shopee_labels
from juli_backend.services.shopee_analytics.catalog import DELETED_PRODUCT_NAME
from juli_backend.services.shopee_analytics.windows import resolve_window
from tests.unit.analytics_agent.test_routing import ans, intent, nl

L = shopee_labels()
LATEST = date(2026, 12, 1)  # newest complete data day
AS_OF = date(2026, 12, 2)  # yesterday (VN)


# ------------------------------------------------------------------ item 1: window honesty
def test_a_cut_window_says_its_real_day_count() -> None:
    w = windows.build_windows("last_full_week_vs_week_before", date(2026, 12, 6))
    w = windows.clip_to_freshness(w, date(2026, 12, 3))
    notes = windows.window_notes_vi(w, date(2026, 12, 3), date(2026, 12, 6))
    assert notes[0] == "Kỳ này chỉ có 4 ngày vì số liệu mới đến hết 03/12."
    meta = windows.window_meta(w, date(2026, 12, 3))
    assert meta["window_days"] == 4 and meta["data_through"] == "2026-12-03"


def test_a_moved_baseline_names_the_new_dates_and_the_sale_days() -> None:
    w = windows.build_windows("last_full_week_vs_week_before", date(2026, 11, 22), sale_aware=True)
    notes = windows.window_notes_vi(w)
    assert notes == ["Kỳ trước đã dời sang 02/11–08/11 vì 11/11, 15/11 là ngày khuyến mãi."]
    meta = windows.window_meta(w, date(2026, 11, 22))
    assert meta["baseline_moved"] is True
    assert meta["baseline_from"] == ["2026-11-09", "2026-11-15"]
    assert meta["baseline_to"] == ["2026-11-02", "2026-11-08"]


def test_a_plain_window_has_no_note_and_keeps_baseline_flag_false() -> None:
    w = windows.build_windows("last_30d_vs_prev_30d", date(2026, 11, 8), sale_aware=True)
    assert windows.window_notes_vi(w, date(2026, 11, 8), date(2026, 11, 8)) == []
    assert windows.window_meta(w)["baseline_moved"] is False


def test_data_older_than_yesterday_is_said() -> None:
    w = windows.build_windows("last_7d_vs_prev_7d", LATEST)
    assert windows.window_notes_vi(w, LATEST, AS_OF)[-1] == "Chưa có số liệu của các ngày sau đó."


# ------------------------------------------------------------------ item 2: freshness in the body
def test_the_lead_names_the_day_the_data_ends_and_the_notes() -> None:
    answer = {
        "type": "data_answer",
        "kind": "metric_total",
        "title_vi": "Đơn hàng",
        "value": "27",
        "window_vi": "26/11–01/12 so với 29/10–03/11",
        "fresh_vi": "Số liệu đến hết 01/12",
        "notes_vi": ["Kỳ này chỉ có 6 ngày vì số liệu mới đến hết 01/12."],
    }
    out, _ = readable.shape([answer], None)
    lead = next(e for e in out if e["type"] == "lead")["text_vi"]
    assert "Số liệu đến hết 01/12." in lead and "chỉ có 6 ngày" in lead
    meta = next(e for e in out if e["type"] == "meta")
    assert meta["fresh_vi"] == "Số liệu đến hết 01/12"


def test_meta_carries_the_keys_for_the_page() -> None:
    got = readable.meta_of(
        {"window_vi": "a", "fresh_vi": "b", "window_days": 6, "baseline_moved": False,
         "data_through": "2026-12-01"}
    )  # fmt: skip
    assert got and got["window_days"] == 6 and got["data_through"] == "2026-12-01"


def _chain(now: float, before: float) -> ChainResult:
    w = windows.build_windows("last_7d_vs_prev_7d", LATEST)
    return ChainResult(
        "orders_change", "orders", w, "explained", [Finding("shop", "orders", now, before)], []
    )


def test_a_rise_for_a_why_fall_question_says_so() -> None:
    line = present.claim_line(_chain(27, 6), "down", L)
    assert line and "không giảm mà tăng" in line and "6" in line and "27" in line
    assert present.claim_line(_chain(6, 27), "down", L) is None
    assert present.claim_line(_chain(6, 27), "up", L) and "không tăng mà giảm" in (
        present.claim_line(_chain(6, 27), "up", L) or ""
    )
    zero = present.claim_line(_chain(6, 27), "zero", L)
    assert zero and "không bằng 0" in zero
    assert present.claim_line(_chain(6, 27), "none", L) is None


def test_last_n_data_days_against_the_n_before() -> None:
    assert windows.window_from_phrase("3 hôm nay") == windows.LAST_N
    assert windows.last_n_of("3 hôm nay") == 3
    assert windows.last_n_of("7 ngày qua") is None  # a preset
    w = windows.build_windows(windows.LAST_N, LATEST, n_days=3)
    assert w.cur == (date(2026, 11, 29), LATEST) and w.prev == (
        date(2026, 11, 26),
        date(2026, 11, 28),
    )
    assert windows.anchor_for(windows.LAST_N, AS_OF, LATEST) == LATEST  # the data day, not today


# ------------------------------------------------------------------ item 3: named months
def test_two_named_months_are_one_window() -> None:
    got = windows.named_months_of("so sánh đơn hàng tháng 10 và tháng 11", date(2026, 12, 3))
    assert got == ["2026-10", "2026-11"]
    w = windows.build_windows("named_month_vs_previous", AS_OF, named_month=",".join(got))
    assert w.cur == (date(2026, 11, 1), date(2026, 11, 30))
    assert w.prev == (date(2026, 10, 1), date(2026, 10, 31))
    gap = windows.build_windows("named_month_vs_previous", AS_OF, named_month="2026-08,2026-11")
    assert gap.prev == (date(2026, 8, 1), date(2026, 8, 31))


def test_one_month_is_not_two() -> None:
    assert windows.named_months_of("GMV tháng 10", date(2026, 12, 3)) == []


def test_a_chip_tap_answers_its_own_question_only() -> None:
    it = intent(named_month="2026-10,2026-11", time_phrase="tháng 10 và tháng 11")
    pending = {
        "intent": it,
        "dec": {"window": "named_month_vs_previous", "checks": {}},
        "remaining": [["chain", ["orders_change"]]],
        "turns": 0,
    }
    dec = routing.resume(pending, {"item": "window", "value": "last_30d_vs_prev_30d"})
    assert dec["window"] == "named_month_vs_previous"  # not asked, so not overwritten
    dec = routing.resume(pending, {"item": "chain", "value": "orders_change"})
    assert dec["chain"] == "orders_change" and dec["window"] == "named_month_vs_previous"


def test_the_period_question_offers_the_two_months_first() -> None:
    it = intent(named_month="2026-10,2026-11")
    dec = {"remaining": [("window", list(windows.ASK_PERIODS))], "checks": {}}
    ev = routing.needs_choice_event(dec, it, L, AS_OF)
    assert ev["options"][0]["label_vi"] == "Tháng 10 và tháng 11"
    assert ev["options"][0]["value"] == "named_month_vs_previous"


# ------------------------------------------------------------------ item 3b: the window survives
def test_a_named_period_survives_the_chain_picker() -> None:
    """ "so sánh 30 ngày trước", fits 0.44, no metric: the window is set before the picker asks."""
    it = intent(
        question_type="compare", time_phrase="30 ngày trước", metric_phrase=None,
        claimed_direction="none",
    )  # fmt: skip
    dec = routing.decide(it, ans(fits=nl(0.44), metric_named=nl(0.1)))
    assert dec["outcome"] == "needs_choice" and dec["remaining"][0][0] == "chain"
    assert dec["window"] == "last_30d_vs_prev_30d"
    kept = {k: v for k, v in dec.items() if k not in ("remaining", "outcome")}
    remaining = [[i, list(v)] for i, v in dec["remaining"]]
    pending = {"intent": it, "dec": kept, "remaining": remaining, "turns": 0}
    got = routing.resume(pending, {"item": "chain", "value": "orders_change"})
    assert got["outcome"] == "go" and got["window"] == "last_30d_vs_prev_30d"


# ------------------------------------------------------------------ item 4: one rolling rule
def test_a_30_day_preset_is_the_dashboards_window() -> None:
    dash = resolve_window("30d", as_of=LATEST)
    chat = windows.build_windows("last_30d_vs_prev_30d", windows.anchor_for(
        "last_30d_vs_prev_30d", AS_OF, LATEST))  # fmt: skip
    assert chat.cur == (dash.start, dash.end) and chat.window_days == 30
    prev = dash.previous()
    assert chat.prev == (prev.start, prev.end)
    assert "clipped_to_freshness" not in chat.flags
    seven = windows.build_windows("last_7d_vs_prev_7d", windows.anchor_for(
        "last_7d_vs_prev_7d", AS_OF, LATEST))  # fmt: skip
    d7 = resolve_window("7d", as_of=LATEST)
    assert seven.cur == (d7.start, d7.end)


def test_calendar_presets_stay_calendar() -> None:
    assert windows.anchor_for("last_month_vs_month_before", AS_OF, LATEST) == AS_OF


# ------------------------------------------------------------------ item 5: placeholder
def test_the_deleted_listing_placeholder_is_recognised() -> None:
    assert is_deleted_name(DELETED_PRODUCT_NAME)
    assert is_deleted_name(DELETED_PRODUCT_NAME.upper())
    assert not is_deleted_name("Áo thun cotton")


# ------------------------------------------------------------------ item 6: card gate g1
def test_g1_needs_the_claimed_direction() -> None:
    up, down = _chain(27, 6), _chain(6, 27)
    assert not cards.g1(up, None, "down")
    assert cards.g1(down, None, "down")
    assert cards.g1(up, None, "none") and cards.g1(up, None, None)
    assert not cards.g1(up, None, "zero") and cards.g1(_chain(0, 5), None, "zero")


def test_head_direction() -> None:
    assert (
        cards.head_direction(_chain(2, 1)) == "up" and cards.head_direction(_chain(1, 2)) == "down"
    )


# ------------------------------------------------------------------ item 7: empty forecast
def _card(codes: list[str]) -> dict[str, Any]:
    return {
        "versions": [
            {"result": {"forecast": {"reason_code": c, "reason_text": f"text:{c.split(':')[0]}"}}}
            for c in codes
        ]
    }


def test_a_discount_below_today_is_never_offered() -> None:
    code = "discount_not_below_current"
    mixed, why = cards.without_discount_below_today(_card([code, "x"]))
    assert why is None and len(mixed["versions"]) == 1
    _, why = cards.without_discount_below_today(_card([code, code + ":i:126360:143400:17"]))
    assert why == f"text:{code}"


def test_the_forecast_keeps_the_code_and_the_manual_sentence() -> None:
    from juli_backend.services.shopee_recommendations.forecast import forecast_of

    raw = "discount_not_below_current:item1:126360:143400:17"
    f = forecast_of(None, reason=raw, data_through=None)
    assert f["reason_code"] == "discount_not_below_current"
    assert "Nhập %GIẢM từ 17 % trở lên" in f["reason_text"]
    assert forecast_of(None, reason=None, data_through=None)["reason_code"] == "no_estimate"


def test_text_for_reads_the_head_of_a_detailed_code() -> None:
    from juli_backend.services.shopee_builder.reasons import REASON_TEXT, text_for

    assert (
        text_for("discount_not_below_current:a:1:2:3") == REASON_TEXT["discount_not_below_current"]
    )


# ------------------------------------------------------------------ round 2
def test_catalog_search_skips_the_placeholder_but_sales_rows_keep_the_name() -> None:
    import asyncio

    from juli_backend.services.analytics_agent.data_service import ServiceData

    data = ServiceData.__new__(ServiceData)
    data._items_cache = {
        "1": ("Áo thun cotton", None),
        "2": (DELETED_PRODUCT_NAME, None),
    }
    found = asyncio.run(data.catalog_search("không thể lấy thông tin"))
    assert found == []
    assert [r["item_id"] for r in asyncio.run(data.catalog_search("áo thun"))] == ["1"]
    assert asyncio.run(data.item_names(["2"])) == {"2": DELETED_PRODUCT_NAME}


def _reason_card(code: str, text: str) -> dict[str, Any]:
    return {"forecast": {"reason_code": code, "reason_text": text}}


def test_card_read_keeps_the_minimum_for_a_new_style_code() -> None:
    from juli_backend.services.shopee_recommendations import forecast, result_store

    reason = "discount_not_below_current:i1:126360:143400:17"
    block = forecast.forecast_of(None, reason=reason, data_through=None)
    assert block["reason_code"] == "discount_not_below_current"
    card = result_store.apply({"forecast": block}, None)
    assert "Nhập %GIẢM từ 17 % trở lên" in card["forecast"]["reason_text"]


def test_card_read_rebuilds_an_old_row_from_its_long_code() -> None:
    from juli_backend.services.shopee_recommendations import result_store

    old = _reason_card(
        "discount_not_below_current:i1:126360:143400:17",
        "Chưa đủ số liệu của shop để tính phương án này.",
    )
    text = result_store.apply(old, None)["forecast"]["reason_text"]
    assert "Nhập %GIẢM từ 17 % trở lên" in text
    assert "Chưa đủ số liệu" not in text
