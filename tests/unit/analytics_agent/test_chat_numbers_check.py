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
    # ETL-G4: the five agent day tables are one more typed tool; still no free-SQL tool
    assert names == ["read_metric", "read_agent_table", "read_stock", "read_market_price"]
    assert not any("sql" in n.lower() for n in names)


# ------------------------------------------------------------------ phrasings (verify F1, F4)


def wider() -> facts.Facts:
    f = given()
    f.add("orders", 1_234, window=CUR, scope=facts.SHOP_SCOPE)
    f.add("profit", 2_100_000, window=CUR, scope=facts.SHOP_SCOPE)
    f.add("gmv", 512_000, window=CUR, scope="Áo B")
    return f


def check_wide(text: str) -> list[str]:
    names = ["Găng tay A", "Áo B"]
    return facts.numbers_check(HEAD + text, wider(), card_figures=[], scope_names=names)


def test_a_unit_word_after_the_number_names_its_metric() -> None:
    """ "1,234 đơn" is the order count, "1,250,000 đ quảng cáo" the ads spend: the name right
    after a number binds it, not the last metric named before it."""
    assert check_wide("GMV 8,728,160 đ từ 1,234 đơn.") == []
    assert check_wide("GMV đạt 8,728,160 đ nhờ 1,234 đơn hàng.") == []
    assert check_wide("Lợi nhuận 2,100,000 đ sau khi trừ 1,250,000 đ quảng cáo.") == []
    assert check_wide("8,728,160 đ GMV và 1,250,000 đ chi phí quảng cáo.") == []
    # the name after still refuses a real mismatch
    assert check_wide("GMV 8,728,160 đ từ 1,250,000 đơn.") == ["metric:1,250,000"]
    ads_as_orders = "Lợi nhuận 2,100,000 đ sau khi trừ 1,234 đ quảng cáo."
    assert check_wide(ads_as_orders) == ["metric:1,234 đ"]


def test_respectively_binds_each_value_to_its_own_metric_in_order() -> None:
    text = "GMV và chi phí quảng cáo lần lượt là {} và {}."
    assert check_wide(text.format("8,728,160 đ", "1,250,000 đ")) == []
    assert check_wide(text.format("1,250,000 đ", "8,728,160 đ")) == [
        "metric:1,250,000 đ",
        "metric:8,728,160 đ",
    ]


def test_two_products_in_one_clause_match_either_scope() -> None:
    assert check_wide("Găng tay A và Áo B có GMV lần lượt 748,312 đ và 512,000 đ.") == []
    # a figure of neither product (the shop's) is still refused
    assert check_wide("Găng tay A và Áo B có GMV lần lượt 748,312 đ và 8,728,160 đ.") == [
        "scope:8,728,160 đ"
    ]


def test_pct_points_results_are_tagged_in_points() -> None:
    """A `pct_points` metric's tool value is already in points ("1.4 điểm %"): its fact is
    1.4, never 140; a ratio metric's value is a share (0.031 -> 3.1 %)."""
    pts = {"metric": "cost_affiliate_pct", "value": "1.4", "value_vi": "1.4 điểm %"}
    ratio = {"metric": "cost_coverage", "value": "0.031", "value_vi": "3.1 %"}
    got = facts.facts_of_results([{**pts, "window": CUR, "scope_key": facts.SHOP_SCOPE}, ratio])
    tagged = {(t.metric, t.value) for t in got.tagged}
    assert ("cost_affiliate_pct", 1.4) in tagged and ("cost_affiliate_pct", 140.0) not in tagged
    assert any(m == "cost_coverage" and abs(v - 3.1) < 1e-9 for m, v in tagged)
    assert 1.4 in got.pct
