"""B10 chat leftovers: card explain safety net, open cards and Kế hoạch month."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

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


# --- G5-2 partial cancelled


def _cancelled_overview(**sm):
    base = {"cancelled_known": True, "cancelled_after_confirm": {"orders": 12}}
    return lambda a, b: {"shop_metrics": {**base, **sm}}


async def _cancelled_answer(**sm):
    from juli_backend.services.analytics_agent import lookup
    from tests.unit.analytics_agent.fakes import FakeData
    from tests.unit.analytics_agent.test_chat_ads_orders_dates import YDAY, L, _shop

    data = FakeData(_shop(), overview=_cancelled_overview(**sm))
    return await lookup.run_lookup(data, L, "lookup", "cancelled_orders", "last_7d", YDAY)


async def test_a_partial_cancelled_total_says_its_coverage_beside_the_figure() -> None:
    got = await _cancelled_answer(
        cancelled_complete=False, cancelled_coverage={"days_with": 3, "days": 7, "share": 3 / 7}
    )
    assert got["value_raw"] == 12 and got["lead_vi"] == "12 đơn (dữ liệu 3/7 ngày)"


async def test_a_full_cancelled_total_has_no_coverage_line() -> None:
    got = await _cancelled_answer(
        cancelled_complete=True, cancelled_coverage={"days_with": None, "days": None, "share": 1.0}
    )
    assert got["value_raw"] == 12 and "lead_vi" not in got


# --- TD-40: which model Chat calls (config, no network)


def _model_spy() -> tuple[list[tuple[str, str]], Any]:
    from juli_backend.services.juli_agent_api.ports import Vendors

    seen: list[tuple[str, str]] = []

    async def messages(gate: object, *, purpose: str, body: dict[str, Any], timeout: float) -> Any:
        seen.append((purpose, body["model"]))
        if body.get("tools"):
            name = body["tools"][0]["name"]
            return {"content": [{"type": "tool_use", "name": name, "input": {}}]}, None
        return {"content": [{"type": "text", "text": "ok"}]}, None

    async def system_one(*_: object, **__: object) -> Any:
        return {}, None

    v = Vendors(
        messages=messages,
        stream=None,
        system_one=system_one,
        call_failed=RuntimeError,
        refused=PermissionError,
    )
    return seen, v


async def test_chat_parse_write_and_tool_loop_call_the_configured_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tool loop and the advisor call `LLMPort.agent`; the real port sends the write model
    (`JULI_AGENT_WRITE_MODEL`, default `DEFAULT_WRITE_MODEL`), the parser the parse model."""
    from juli_backend.services.juli_agent_api import ports

    monkeypatch.delenv(ports.WRITE_MODEL_ENV, raising=False)
    monkeypatch.delenv(ports.PARSE_MODEL_ENV, raising=False)
    seen, v = _model_spy()
    llm = ports.GateLLM(object(), v)
    await llm.agent("s", [{"name": "read_metric"}], [{"role": "user", "content": "x"}])
    await llm.text("s", "u")
    await llm.parse("s", {"name": "emit_intent"}, "u")
    assert ports.DEFAULT_WRITE_MODEL == ports.DEFAULT_PARSE_MODEL == "claude-haiku-5-5"
    assert seen == [
        ("agent_chat_write", "claude-haiku-5-5"),
        ("agent_chat_write", "claude-haiku-5-5"),
        ("agent_chat_parse", "claude-haiku-5-5"),
    ]
    monkeypatch.setenv(ports.WRITE_MODEL_ENV, "claude-sonnet-5-5")
    await llm.agent("s", [], [{"role": "user", "content": "x"}])
    assert seen[-1] == ("agent_chat_write", "claude-sonnet-5-5")


# --- TD-40 KOL scope: the shop's affiliate đơn / GMV are the Tiếp thị liên kết flow


@pytest.fixture(scope="module")
def bank_world(tmp_path_factory: pytest.TempPathFactory) -> tuple[Any, Any]:
    from tests.unit.analytics_agent.bank.world import build_sqlite

    path = tmp_path_factory.mktemp("b10_kol") / "shop.sqlite"
    return path, build_sqlite(path)


async def test_shop_affiliate_orders_and_gmv_equal_the_tong_quan_ttlk_row(
    bank_world: tuple[Any, Any],
) -> None:
    from tests.unit.analytics_agent.bank.sqlite_data import SqliteServiceData
    from tests.unit.analytics_agent.bank.world import sqlite_factory

    path, shop_id = bank_world
    a, b = date(2026, 10, 1), date(2026, 10, 7)
    async with sqlite_factory(path) as factory:
        data = SqliteServiceData(factory, shop_id)
        got = await data.entity_totals("affiliate", a, b)
        # D696 rule 9 (v10 §6.7) supersedes the KOL-cell basis: Chat's shop TTLK đơn / GMV are the
        # Tổng quan TTLK row, the flagged order lines (old: == kol.orders / kol.gmv, the traffic
        # report)
        [flagged] = await data._q(
            "SELECT COUNT(DISTINCT order_ref) AS orders, SUM(deal_price * qty) AS gmv"
            " FROM order_lines WHERE shop_id = :s AND affiliate AND day >= :a AND day <= :b"
            " AND (status IS NULL OR status NOT IN ('cancelled', 'refunded_accepted',"
            " 'refunded_not_received', 'returned'))",
            a=a,
            b=b,
        )
        lines = await data.entity_totals("affiliate", a, b, item="1001")
    assert float(got["orders"]) == float(flagged["orders"])
    assert float(got["gmv"]) == float(flagged["gmv"])
    assert "cost" in got  # the commission still comes from affiliate_lines
    assert lines["orders"] is not None  # one product keeps its own order lines


async def test_a_missing_affiliate_flow_is_no_answer_never_zero() -> None:
    from juli_backend.services.analytics_agent import entities
    from tests.unit.analytics_agent.fakes import FakeEntityData
    from tests.unit.analytics_agent.test_chat_ads_orders_dates import YDAY, _shop

    class NoFlow(FakeEntityData):
        async def entity_totals(self, kind: str, a: date, b: date, item: str | None = None) -> Any:
            return {"orders": None, "gmv": None, "cost": 5_000}

    port = NoFlow(_shop())
    for metric in ("orders", "gmv", "aov"):
        got = await entities.run_entity("affiliate", port, {}, metric, "last_7d_vs_prev_7d", YDAY)
        assert got == [], metric
    [cost] = await entities.run_entity("affiliate", port, {}, "cost", "last_7d_vs_prev_7d", YDAY)
    assert cost["value_raw"] == 5_000 and cost["before"] == 5_000


# --- TD-40 margins via the tool: the Tổng quan margins the default path answers


async def test_the_tool_answers_the_three_margins_from_the_screens_own_figures() -> None:
    from juli_backend.services.analytics_agent import metric_tools
    from tests.unit.analytics_agent.test_tool_loop import A, B, RichData

    data = RichData()
    data._overview = lambda a, b: {"shop_profit": {"profit": 1_234_000, "margin_pct": 20.5}}
    data._costs = lambda a, b, i: {
        "net_revenue": 6_000_000,
        "margin_gross_pct": 41.2,
        "margin_contribution_pct": 30.0,
    }
    reader = metric_tools.DataPortReader(data)
    got = {}
    for m in ("margin", "margin_gross", "margin_contribution"):
        args = {"metric": m, "scope": "shop", "start": A.isoformat(), "end": B.isoformat()}
        got[m] = await metric_tools.run_tool(reader, args, B)
    # the registry rounds a ratio to percent points (pct_0_1): the same figures Tổng quan shows
    assert {m: float(r["value"]) for m, r in got.items()} == pytest.approx(
        {"margin": 20.5, "margin_gross": 41.2, "margin_contribution": 30.0}
    )
    data._overview = lambda a, b: {"shop_profit": {"profit": None, "margin_pct": None}}
    data._costs = lambda a, b, i: {"net_revenue": 6_000_000}
    for m in ("margin", "margin_gross", "margin_contribution"):
        args = {"metric": m, "scope": "shop", "start": A.isoformat(), "end": B.isoformat()}
        assert (await metric_tools.run_tool(reader, args, B))["no_data"] is True, m
