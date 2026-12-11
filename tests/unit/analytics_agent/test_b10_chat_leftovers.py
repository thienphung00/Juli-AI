"""B10 chat leftovers: card explain safety net, open cards and Kế hoạch month."""

from __future__ import annotations

from datetime import date

from juli_backend.services.analytics_agent import now_answers as na
from juli_backend.services.analytics_agent import routing, shopee_labels
from tests.unit.analytics_agent.test_routing import intent

DAY = date(2026, 10, 7)


def test_card_code_or_pasted_card_is_an_explain_request() -> None:
    other = intent(question_type="other")
    assert routing.card_explain_asked(other, "Thẻ JC-2610-0001 tính thế nào?")
    assert routing.card_explain_asked(other, "P1 · 8k / 179k Lợi nhuận dự kiến: +8k hiện tại: 179k")
    assert not routing.card_explain_asked(intent(question_type="plan"), "JC-2610-0001")
    assert not routing.card_explain_asked(other, "Doanh thu tuần này")


def test_open_cards_and_month_questions_route_by_code() -> None:
    cards = intent(question_type="status", metric_phrase="open recommendation cards")
    assert routing.now_route({**cards, "raw_text": "Đang có thẻ đề xuất nào chưa làm?"}) == (
        "open_cards"
    )
    explain = {**cards, "raw_text": "Giải thích thẻ đề xuất đang mở"}
    assert routing.now_route(explain) is None
    month = intent(question_type="other", metric_phrase="forecast GMV", time_phrase="this month")
    assert routing.now_route(month) == "plan_month" and routing.forecast_asked(month)
    target = intent(
        question_type="status",
        metric_key="gmv",
        metric_phrase="GMV vs monthly target",
        time_phrase="this month",
    )
    assert routing.now_route(target) == "plan_month" and not routing.forecast_asked(target)


def test_open_cards_answer_lists_the_not_executed_cards() -> None:
    cards = [
        {"code": "JC-2610-0001", "change_kind": "price", "status": "draft", "subject_label": "A"},
        {"code": "JC-2610-0002", "change_kind": "price", "status": "executed"},
    ]
    [ans] = na.open_cards_answer(cards, shopee_labels(), DAY)
    assert [r["label_vi"] for r in ans["rows"]] == ["JC-2610-0001"]
    assert na.open_cards_answer([], shopee_labels(), DAY)[0]["lead_vi"] == na.NO_OPEN_CARDS_VI


def test_plan_month_answer_reads_the_screens_goal_and_never_a_zero() -> None:
    run = {"month": "2026-10", "day": 7, "goal_gmv": 3_000_000, "mtd_gmv": 600_000}
    [ans] = na.plan_month_answer(
        {"running": run, "running+draft": {"goal_gmv": 3_500_000}}, False, DAY
    )
    assert "mục tiêu" in ans["lead_vi"] and [r["label_vi"] for r in ans["rows"]][0] == "Đang chạy"
    assert na.plan_month_answer({"running": {**run, "goal_gmv": None}}, True, DAY)[0]["type"] == (
        "label"
    )
    assert na.plan_month_answer(None, True, DAY)[0]["text_vi"] == na.NO_PLAN_MONTH_VI
