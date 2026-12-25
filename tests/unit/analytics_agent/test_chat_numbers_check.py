"""The numbers check on metric, window, scope and value (D467 point 9, D469 C3 / Q133).

A number in a Chat answer must be a value a tool or chain gave, for the metric, period and
scope its clause names: the same value under a nearby metric's name, another period or another
scope is refused, never shown. `sql_query` (free SQL) stays off until the SQL guard exists.
Synthetic values."""

from __future__ import annotations

from datetime import date
from typing import Any

from juli_backend.services.analytics_agent import facts, tool_loop
from juli_backend.services.analytics_agent.types import AnswerResult

CUR = facts.window_key(date(2026, 10, 1), date(2026, 10, 7))
PREV = facts.window_key(date(2026, 9, 24), date(2026, 9, 30))
HEAD = "Đang tìm hiểu: GMV\n"


def given() -> facts.Facts:
    f = facts.Facts()
    f.add("gmv", 8_728_160, window=CUR, scope=facts.SHOP_SCOPE)
    f.add("gmv", 9_100_000, window=PREV, scope=facts.SHOP_SCOPE)
    f.add("ads_spend", 1_250_000, window=CUR, scope=facts.SHOP_SCOPE)
    f.add("gmv", 748_312, window=CUR, scope="Găng tay A")
    return f


def check(text: str) -> list[str]:
    return facts.numbers_check(HEAD + text, given(), card_figures=[], scope_names=["Găng tay A"])


def test_accepts_matching_metric_window_scope_value() -> None:
    assert check("GMV cả shop 01/10 – 07/10 là 8,728,160 đ.") == []
    assert check("Chi phí quảng cáo 1,250,000 đ.") == []
    assert check("Găng tay A có GMV 748,312 đ.") == []


def test_refuses_value_under_a_nearby_metric() -> None:
    """Q133: the ads spend is never shown as GMV, nor GMV as ads."""
    assert check("GMV là 1,250,000 đ.") == ["metric:1,250,000 đ"]
    assert check("Chi phí quảng cáo 8,728,160 đ.") == ["metric:8,728,160 đ"]


def test_refuses_the_wrong_window() -> None:
    assert check("GMV 24/09 – 30/09 là 8,728,160 đ.") == ["window:8,728,160 đ"]
    # a comparison names both periods: each value may belong to either
    assert check("GMV từ 9,100,000 đ (24/09 – 30/09) xuống 8,728,160 đ (01/10 – 07/10).") == []


def test_refuses_the_wrong_scope() -> None:
    """A product's figure is never the shop's, and the shop's never a product's."""
    assert check("GMV cả shop là 748,312 đ.") == ["scope:748,312 đ"]
    assert check("Găng tay A có GMV 8,728,160 đ.") == ["scope:8,728,160 đ"]


def test_refuses_an_untraced_value() -> None:
    assert check("GMV là 7,000,000 đ.") == ["untraced:7,000,000 đ"]


def test_an_untagged_value_still_traces_on_value() -> None:
    f = given()
    f.add_pct(45.0)  # a contribution share: no metric of its own
    assert facts.numbers_check(HEAD + "Đóng góp GMV 45 %.", f, card_figures=[]) == []


async def test_tool_loop_blocks_a_mismatch_and_answers_from_the_results() -> None:
    """The model writes the ads figure as GMV: blocked, the code answer is built from the
    tool results (no substitute figure), and the routing names the mismatch."""
    res = {
        "metric": "cost_ads",
        "label_vi": "Quảng cáo",
        "scope": "shop",
        "scope_key": facts.SHOP_SCOPE,
        "window": CUR,
        "period_vi": "01/10 – 07/10",
        "value": "1250000",
        "value_vi": "1,250,000 đ",
        "platform": "shopee",
        "business_id": None,
    }
    sent: list[dict[str, Any]] = []

    async def emit(ev: dict[str, Any]) -> None:
        sent.append(ev)

    result = AnswerResult()
    text = await tool_loop._finish("GMV tuần này là 1,250,000 đ.", [res], emit, result)
    assert text == "Quảng cáo (01/10 – 07/10): 1,250,000 đ"
    blocked = [r for r in result.routing if r.get("step") == "figure_check"]
    assert blocked and blocked[0]["issues"] == ["metric:1,250,000 đ"]
    ok = AnswerResult()
    fine = await tool_loop._finish("Chi phí quảng cáo là 1,250,000 đ.", [res], emit, ok)
    assert fine == "Chi phí quảng cáo là 1,250,000 đ."
    assert not [r for r in ok.routing if r.get("step") == "figure_check"]


def test_no_sql_query_tool() -> None:
    """D469 D13 / D670: Chat has typed tools only; no free-SQL tool until the SQL guard."""
    names = [t["name"] for t in tool_loop.tools()]
    assert names == ["read_metric", "read_stock", "read_market_price"]
    assert not any("sql" in n.lower() for n in names)
