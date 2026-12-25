"""Batch 9 Chat tool loop: registry metric tool, refusal line, figure check, B2 tools, switch.
All model turns are scripted fakes (no vendor call)."""

from __future__ import annotations

import dataclasses
import re
import uuid
from datetime import date, timedelta
from types import MappingProxyType
from typing import Any

import pytest

from juli_backend.services.analytics_agent import (
    AskRequest,
    metric_tools,
    run,
    shopee_labels,
    tool_loop,
)
from juli_backend.services.analytics_agent.types import AnswerResult
from juli_backend.services.metrics import capabilities, registry
from juli_backend.services.metrics import compute as metric_compute
from tests.unit.analytics_agent.fakes import (
    AS_OF,
    FakeCardEngine,
    FakeData,
    FakeJev,
    FakeLLM,
    ListSink,
    shop_rows,
    source_rows,
)
from tests.unit.analytics_agent.test_now_answers import _market, _products

SHOP = uuid.uuid4()
A, B = AS_OF - timedelta(days=6), AS_OF  # a 7-day window ending on the newest complete day
BASELINE_REACHABLE = 13  # registry ids Chat reached before the tool loop (of 91 measurable)


class RichData(FakeData):
    """A sample shop with every reader the tool maps: day rows, sources, ads lines, vouchers."""

    def __init__(self, **kw: Any) -> None:
        first = AS_OF - timedelta(days=20)
        shop = shop_rows(
            first,
            AS_OF,
            gmv=1_000_000,
            orders=10,
            units=14,
            views=1000,
            clicks=100,
            ads_spend=50_000,
            ads_gmv=300_000,
        )
        srcs: list[dict[str, Any]] = []
        for s in ("the_san_pham_khac", "video", "ads", "lien_ket"):
            srcs += source_rows(first, AS_OF, s, views=100, clicks=10, orders=2, gmv=100_000)
        super().__init__(
            shop,
            srcs,
            names={"p1": "Hộp bút A"},
            needs=_products(),
            market={"p1": _market()},
            overview=lambda a, b: {"shop_profit": {"profit": 1_234_000, "net_revenue": 6_000_000}},
            costs=lambda a, b, i: {
                "net_revenue": 6_000_000,
                "cost_ads": 350_000,
                "cost_affiliate": 20_000,
                "cost_offers": 40_000,
            },
            **kw,
        )
        self.item_rows = shop_rows(first, AS_OF, gmv=200_000, orders=2, units=3, views=None)

    async def shop_daily(self, end: date, item: str | None = None) -> list[dict[str, Any]]:
        rows = self.item_rows if item else self.shop
        return [r for r in rows if r["day"] <= end]

    async def scope_ids(self) -> dict[str, str | None]:
        return {"platform": "shopee", "business_id": "b-1"}

    async def last_complete_day(self, end: date) -> date | None:
        return max((r["day"] for r in self.shop if r["day"] <= end and r["complete"]), default=None)

    async def ad_lines(self, a: date, b: date) -> dict[str, dict[str, Any]] | None:
        return {
            k: {"spend": 10_000, "gmv": 90_000, "orders": 3}
            for k in ("ads_product", "ads_shop", "ads_livestream", "ads_other")
        }

    async def voucher_figures(self, a: date, b: date) -> dict[str, Any] | None:
        return {"gmv": 500_000, "orders": 5, "cost": 25_000}


def _args(metric: str, scope: str = "shop", **kw: Any) -> dict[str, Any]:
    return {"metric": metric, "scope": scope, "start": A.isoformat(), "end": B.isoformat(), **kw}


def _use(name: str, args: dict[str, Any], tid: str = "t1") -> list[dict[str, Any]]:
    return [{"type": "tool_use", "id": tid, "name": name, "input": args}]


def _say(text: str) -> list[dict[str, Any]]:
    return [{"type": "text", "text": text}]


async def _ask(script: list[list[dict[str, Any]]], data: FakeData | None = None):
    llm = FakeLLM(agent_script=script)
    sink = ListSink()
    res = await tool_loop.run_chat(
        "câu hỏi",
        data=data or RichData(),
        llm=llm,
        emit=sink.emit,
        result=AnswerResult(),
        as_of=AS_OF + timedelta(days=1),
        latest=AS_OF,
    )
    return res, sink, llm


# ------------------------------------------------------------------ C3: schema from the registry


def test_tool_schema_lists_every_measurable_registry_metric() -> None:
    enum = metric_tools.tool_schema()["input_schema"]["properties"]["metric"]["enum"]
    assert set(enum) == {m for m in registry.METRICS if capabilities.scopes_for(m)}
    assert len(enum) > 90


def test_a_new_registry_metric_reaches_the_tool_with_no_chat_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = dataclasses.replace(
        registry.METRICS["gmv"],
        id="gmv_double",
        label_vi="GMV gấp đôi",
        formula=("mul", "gmv", ("const", "2")),
    )
    metrics = MappingProxyType({**registry.METRICS, "gmv_double": fake})
    shop = capabilities.SCOPES["shop"]
    scopes = MappingProxyType(
        {
            **capabilities.SCOPES,
            "shop": dataclasses.replace(shop, measurable=shop.measurable | {"gmv_double"}),
        }
    )
    for mod in (metric_tools, capabilities, metric_compute):
        monkeypatch.setattr(mod, "METRICS", metrics)
    monkeypatch.setattr(capabilities, "SCOPES", scopes)
    schema = metric_tools.tool_schema()
    assert "gmv_double" in schema["input_schema"]["properties"]["metric"]["enum"]
    assert "GMV gấp đôi" in schema["description"]


async def test_new_metric_is_answered_by_the_registry_formula(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = dataclasses.replace(
        registry.METRICS["gmv"], id="gmv_double", formula=("mul", "gmv", ("const", "2"))
    )
    metrics = MappingProxyType({**registry.METRICS, "gmv_double": fake})
    shop = capabilities.SCOPES["shop"]
    scopes = MappingProxyType(
        {
            **capabilities.SCOPES,
            "shop": dataclasses.replace(shop, measurable=shop.measurable | {"gmv_double"}),
        }
    )
    for mod in (metric_tools, capabilities, metric_compute):
        monkeypatch.setattr(mod, "METRICS", metrics)
    monkeypatch.setattr(capabilities, "SCOPES", scopes)
    out = await metric_tools.run_tool(
        metric_tools.DataPortReader(RichData()), _args("gmv_double"), AS_OF
    )
    assert out["value_vi"] == "14,000,000 đ"  # 7 days x 1,000,000 x 2


# ------------------------------------------------------------------ C4: reach over the registry

SCOPE_CASES = {
    "shop": {},
    "product": {"item_id": "p1"},
    "organic": {},
    "ads": {},
    "affiliate": {},
    "dvht_product": {},
    "dvht_shop": {},
    "ads_live": {},
    "ads_other": {},
    "voucher": {},
}


async def _reach() -> dict[str, dict[str, bool]]:
    reader = metric_tools.DataPortReader(RichData())
    table: dict[str, dict[str, bool]] = {}
    for scope, extra in SCOPE_CASES.items():
        table[scope] = {}
        for m in metric_tools.metric_ids():
            out = await metric_tools.run_tool(reader, _args(m, scope, **extra), AS_OF)
            assert "error" not in out, (m, scope, out)
            if out.get("no_data"):
                assert out["refusal_vi"] == metric_tools.refusal_line(m, scope, A, B)
            table[scope][m] = not out.get("no_data")
    return table


async def test_every_registry_id_answers_or_refuses_on_every_scope() -> None:
    table = await _reach()
    reached = {m for scope in table.values() for m, ok in scope.items() if ok}
    assert len(reached) > BASELINE_REACHABLE
    assert table["shop"]["gmv"] and table["shop"]["profit"] and table["shop"]["net_revenue"]
    assert not table["shop"]["margin"]  # this overview has no margin_pct: no figure, never 0
    assert table["product"]["gmv"] and table["voucher"]["orders"]
    assert table["ads"]["clicks"] and table["organic"]["views"]
    assert table["dvht_product"]["cost_ads"] and table["affiliate"]["orders"]


async def test_per_day_series_for_a_summable_metric_only() -> None:
    reader = metric_tools.DataPortReader(RichData())
    out = await metric_tools.run_tool(reader, _args("gmv", per_day=True), AS_OF)
    assert len(out["per_day"]) == 7 and out["per_day"][0]["value_vi"] == "1,000,000 đ"
    ratio = await metric_tools.run_tool(reader, _args("ctr", per_day=True), AS_OF)
    assert "per_day" not in ratio and ratio["value_vi"]


async def test_a_missing_day_makes_the_window_unknown_never_a_partial_sum() -> None:
    data = RichData()
    data.shop = [r for r in data.shop if r["day"] != AS_OF - timedelta(days=2)]
    out = await metric_tools.run_tool(metric_tools.DataPortReader(data), _args("gmv"), AS_OF)
    assert out["no_data"] is True and "value_vi" not in out


# ------------------------------------------------------------------ C5: the refusal line


async def test_no_data_is_exactly_one_line_and_nothing_after() -> None:
    expect = metric_tools.refusal_line("gmv", "product", A, B)
    assert expect == f"Juli chưa có số liệu GMV cho Sản phẩm {A:%d/%m} – {B:%d/%m}."
    text, sink, _ = await _ask(
        [
            _use("read_metric", _args("gmv", "product", item_id="zzz")),
            _say("GMV của sản phẩm là 123,456 đ. Bạn muốn xem kỳ khác không?"),
        ],
        data=_NoItemData(),
    )
    assert text == expect
    assert sink.of("text_replace")[-1]["text"] == expect
    assert set(tool_loop.numbers(text)) <= tool_loop.numbers(f"{A:%d/%m} {B:%d/%m}")


class _NoItemData(RichData):
    async def shop_daily(self, end: date, item: str | None = None) -> list[dict[str, Any]]:
        return [] if item else await super().shop_daily(end, item)


async def test_a_scope_that_cannot_carry_the_metric_refuses_with_the_same_line() -> None:
    out = await metric_tools.run_tool(
        metric_tools.DataPortReader(RichData()), _args("roas", "voucher"), AS_OF
    )
    assert out["refusal_vi"] == metric_tools.refusal_line("roas", "voucher", A, B)


async def test_a_period_past_the_newest_complete_day_has_no_data() -> None:
    args = _args("gmv") | {"end": (AS_OF + timedelta(days=1)).isoformat()}
    out = await metric_tools.run_tool(metric_tools.DataPortReader(RichData()), args, AS_OF)
    assert out["no_data"] is True


# ------------------------------------------------------------------ C6: figures from tool results


async def test_an_answer_with_a_number_no_tool_returned_is_blocked() -> None:
    text, _, _ = await _ask(
        [_use("read_metric", _args("gmv")), _say("GMV của bạn là 99,999,999 đ.")]
    )
    assert "99,999,999" not in text and "7,000,000 đ" in text


async def test_an_answer_with_no_tool_call_and_a_number_is_blocked() -> None:
    text, _, _ = await _ask([_say("GMV hôm qua là 5,000,000 đ")])
    assert "5,000,000" not in text and text == tool_loop.NO_ANSWER_VI


async def test_an_answer_with_the_tool_figure_passes_and_the_loop_ran_two_turns() -> None:
    text, _, llm = await _ask(
        [_use("read_metric", _args("gmv")), _say("GMV kỳ này là 7,000,000 đ.")]
    )
    assert text == "GMV kỳ này là 7,000,000 đ."
    assert len(llm.agent_calls) == 2
    assert "read_metric" in llm.agent_calls[0]["tools"]


# ------------------------------------------------------------------ C7: stock and market price


async def test_stock_and_market_are_tools_with_the_b2_answers() -> None:
    _, sink, llm = await _ask(
        [
            _use("read_stock", {}, "a") + _use("read_market_price", {"item_id": "p1"}, "b"),
            _say("Đã xem."),
        ]
    )
    assert {"read_stock", "read_market_price"} <= set(llm.agent_calls[0]["tools"])
    titles = [e["title_vi"] for e in sink.of("data_answer")]
    assert titles[0] == "Sản phẩm sắp hết hàng / cần nhập thêm"
    assert titles[1].startswith("Giá thị trường")
    # same rows as the B2 code route
    from juli_backend.services.analytics_agent import now_answers as na

    want = (await na.stock_answer(RichData(), None, AS_OF))[0]
    assert sink.of("data_answer")[0]["rows"] == want["rows"]


async def test_stock_without_reader_data_is_the_b2_line() -> None:
    data = RichData()
    data.needs = []
    text, _, _ = await _ask([_use("read_stock", {}), _say("Còn 3 sản phẩm.")], data=data)
    assert text == "Juli chưa có số liệu tồn kho."


# ------------------------------------------------------------------ C8: the switch


def test_switch_is_off_by_default_and_reads_the_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(tool_loop.ENV, raising=False)
    assert tool_loop.enabled() is False
    for v in ("", "0", "false", "no", "maybe"):
        monkeypatch.setenv(tool_loop.ENV, v)
        assert tool_loop.enabled() is False
    monkeypatch.setenv(tool_loop.ENV, "true")
    assert tool_loop.enabled() is True


async def _engine_run(llm: FakeLLM) -> ListSink:
    sink = ListSink()
    await run(
        AskRequest(shop_id=SHOP, platform="shopee", as_of=AS_OF, text="GMV 7 ngày qua"),
        llm=llm,
        jev=FakeJev(lambda s, q: {}),
        sink=sink,
        labels=shopee_labels(),
        data=RichData(),
        card_engine=FakeCardEngine(),
    )
    return sink


async def test_engine_off_uses_the_existing_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(tool_loop.ENV, raising=False)
    llm = FakeLLM(intent=None)  # the old path parses first; no agent turn is scripted
    sink = await _engine_run(llm)
    assert llm.parse_calls >= 1 and not llm.agent_calls
    assert sink.of("unsupported")


async def test_engine_on_runs_the_tool_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(tool_loop.ENV, "true")
    llm = FakeLLM(
        agent_script=[_use("read_metric", _args("gmv")), _say("GMV kỳ này: 7,000,000 đ.")]
    )
    sink = await _engine_run(llm)
    assert llm.parse_calls == 0 and len(llm.agent_calls) == 2
    assert sink.of("text_replace")[-1]["text"] == "GMV kỳ này: 7,000,000 đ."
    assert re.fullmatch(r"[a-z_]+", sink.of("done")[-1]["stop_reasons"][0])


def test_figure_guard_keeps_decimal_and_thousands_marks_distinct() -> None:
    assert tool_loop.numbers("1,5") != tool_loop.numbers("15")
    assert tool_loop.numbers("1,5") == tool_loop.numbers("1.50")
    assert tool_loop.numbers("7,000,000") == tool_loop.numbers("7.000.000") == {"7000000"}
    assert tool_loop.numbers("1.234,5") == tool_loop.numbers("1,234.5") == {"1234.5"}
    assert tool_loop.numbers("7000000.0") == {"7000000"}
