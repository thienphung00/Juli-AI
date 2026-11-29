"""J-H1 (a written summary on every answer) and J-H2 (ROAS hoà vốn at shop / product / campaign
level from the shared profit service). Synthetic numbers; the writer LLM is a stub."""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import pytest

from juli_backend.services.analytics_agent import AskRequest, entities, lookup, routing, summary
from juli_backend.services.analytics_agent.data_service import (
    SHOP_SCOPE_VI,
    _product_break_even,
    apply_shop_break_even,
    merge_campaigns,
)
from juli_backend.services.analytics_agent.entities import campaign_row, campaign_verdict
from juli_backend.services.shopee_profit.shop_profit import ProductProfit
from tests.unit.analytics_agent.fakes import FakeData, FakeEntityData, FakeLLM, shop_rows
from tests.unit.analytics_agent.test_engine import SHOP, go
from tests.unit.analytics_agent.test_j_windows_entities import (
    CAMPS,
    YDAY,
    _ask,
    _lookup_jev,
    _shop,
    _week_rows,
)
from tests.unit.analytics_agent.test_routing import intent
from tests.unit.analytics_agent.test_track_j_a2 import _raw
from tests.unit.analytics_agent.test_weekly import _run_plan

PRESET = "last_7d_vs_prev_7d"
_REQ = AskRequest(shop_id=SHOP, platform="shopee", as_of=YDAY, text="q")


def _summary(res: Any) -> dict[str, Any]:
    """The summary writer's routing step (the frame step follows it, owner #128)."""
    return next(r for r in res.routing if r.get("step") == "summary")


def _body(sink: Any) -> str:
    """The text the seller reads: deltas, replaced by the last replace."""
    text = "".join(e["text"] for e in sink.of("text_delta"))
    for e in sink.of("text_replace"):
        text = e["text"]
    return text


def _named(da: dict[str, Any], sentence: str) -> str:
    """A stub writer text that names the window and the freshness day, as the prompt asks."""
    main = da["window_vi"].split(" so với ")[0]
    return f"Kỳ {main}. {da['fresh_vi']}. {sentence}"


# ------------------------------------------------------------------ J-H1: one summary per answer


async def test_lookup_answer_gets_a_summary_from_its_result() -> None:
    first = await _ask(FakeEntityData(_shop()), intent(metric_phrase="gmv"), _lookup_jev("gmv"))
    da = first[0].of("data_answer")[0]
    llm = FakeLLM(
        {"restated_vi": "câu hỏi", "intents": [intent(metric_phrase="gmv")]},
        text=_named(da, f"GMV là {da['value']}."),
    )
    sink, res = await go(_REQ, llm=llm, jev=_lookup_jev("gmv"), data=FakeEntityData(_shop()))
    text = _body(sink)
    assert da["value"] in text and da["fresh_vi"] in text
    assert len(llm.stream_calls) == 1  # one writer call for the answer
    assert [r for r in res.routing if r.get("step") == "summary"][0]["template"] is False


async def test_campaign_list_gets_a_summary() -> None:
    data = FakeEntityData(_shop(), entity={"campaigns": CAMPS})
    it = intent(question_type="status", entity_phrase="ad campaign", metric_phrase="roas")
    first, _ = await _ask(data, it, _lookup_jev("roas"))
    da = first.of("data_answer")[0]
    llm = FakeLLM(
        {"restated_vi": "câu hỏi", "intents": [it]},
        text=_named(da, "Chiến dịch CDN/01 đang dưới ROAS hoà vốn."),
    )
    sink, res = await go(_REQ, llm=llm, jev=_lookup_jev("roas"), data=data)
    assert "CDN/01" in _body(sink) and len(llm.stream_calls) == 1
    assert _summary(res)["template"] is False


async def test_voucher_list_gets_a_summary_via_the_template_when_the_llm_is_silent() -> None:
    data = FakeEntityData(
        _shop(),
        entity={
            "voucher": _week_rows(2.0, 400.0, 20.0),
            "voucher_codes": [{"code": "VC-A", "orders": 9, "gmv": 900.0, "cost": 90.0}],
        },
    )
    sink, res = await _ask(
        data,
        intent(question_type="status", entity_phrase="voucher", metric_phrase="orders"),
        _lookup_jev("orders"),
    )
    da = sink.of("data_answer")[0]
    text = _body(sink)
    # #110: the period and the data day once, in the top line; the text repeats neither
    (meta,) = sink.of("meta")
    assert meta["fresh_vi"] == da["fresh_vi"] and meta["window_vi"] == da["window_vi"]
    assert da["fresh_vi"] not in text
    assert sink.of("lead")[0]["text_vi"].startswith(da["title_vi"])
    assert _summary(res)["template"] is True  # the stub wrote nothing: code text, still shown


async def test_weekly_plan_gets_a_summary_naming_window_freshness_and_the_card() -> None:
    sink, res = await _run_plan()
    text = _body(sink)
    metas = sink.of("meta")
    assert metas and metas[0]["fresh_vi"] == "Số liệu đến hết 22/11"
    assert metas[0]["window_vi"].startswith("16/11–22/11")
    assert "Số liệu đến hết" not in text  # #110 rule 2: not repeated in the text
    assert [r for r in res.routing if r.get("step") == "summary"]
    assert len([e for e in sink.of("text_replace")]) <= 1  # one writer pass, one fallback


async def test_card_answer_summary_names_the_card_and_never_its_values() -> None:
    events = [
        {
            "type": "card",
            "draft_ref": "d_1",
            "kind": "ads_budget",
            "kind_vi": "Ngân sách quảng cáo",
            "item_id": None,
            "item_name": None,
            "versions": [{"label_vi": "Phương án 1", "value_vi": "+1,234,567 đ"}],
        }
    ]
    sent: list[str] = []

    async def delta(t: str) -> None:
        sent.append(t)

    async def replace(t: str) -> None:
        sent[:] = [t]

    llm = FakeLLM(None, text="Mình đã tạo thẻ ngân sách quảng cáo cho bạn. Số liệu đến hết 22/11.")
    meta = await summary.write_summary(
        llm, delta, replace, events, fresh_vi="Số liệu đến hết 22/11"
    )
    assert meta is not None and meta["template"] is False
    assert "1,234,567" not in "".join(sent)


async def test_guard_removes_a_number_that_is_not_in_the_result() -> None:
    data = FakeEntityData(_shop())
    first, _ = await _ask(data, intent(metric_phrase="gmv"), _lookup_jev("gmv"))
    da = first.of("data_answer")[0]
    bad = _named(da, "GMV là 99,999,999 đ, tăng 77 %.")
    llm = FakeLLM({"restated_vi": "q", "intents": [intent(metric_phrase="gmv")]}, text=bad)
    sink, res = await go(_REQ, llm=llm, jev=_lookup_jev("gmv"), data=data)
    final = _body(sink)
    assert "99,999,999" not in final and "77 %" not in final
    assert da["value"] in sink.of("lead")[0]["text_vi"]  # the figure is the answer's lead
    step = _summary(res)
    assert step["template"] is True and any(i.startswith("number:") for i in step["issues"])


async def test_unavailable_llm_falls_back_to_the_template() -> None:
    class Down(FakeLLM):
        async def stream_text(self, system: str, user: str) -> AsyncIterator[str]:
            raise RuntimeError("down")
            yield ""  # pragma: no cover

    events = [
        {
            "type": "data_answer",
            "title_vi": "GMV",
            "window_vi": "16/11–22/11",
            "fresh_vi": "Số liệu đến hết 22/11",
            "value": "14,000,000 đ",
        }
    ]
    out: list[str] = []

    async def noop(t: str) -> None:
        out.append(t)

    meta = await summary.write_summary(Down(None), noop, noop, events)
    assert meta is not None and meta["template"] is True
    assert out[-1] == ""  # one figure: the lead says it, the period is the top line (#110)
    second = {**events[0], "title_vi": "Đơn hàng", "value": "120"}
    meta2 = await summary.write_summary(Down(None), noop, noop, [*events, second])
    assert meta2 is not None and "Đơn hàng: 120" in out[-1] and "Số liệu đến hết" not in out[-1]


async def test_summary_is_skipped_when_the_chain_already_wrote_text() -> None:
    from tests.unit.analytics_agent.fakes import FakeJev
    from tests.unit.analytics_agent.test_engine import TEXT, data_orders, full

    llm = FakeLLM({"restated_vi": "Vì sao đơn hàng giảm", "intents": [intent()]}, text=TEXT)
    _, res = await go(_REQ, llm=llm, jev=FakeJev(lambda s, q: full()), data=data_orders())
    assert not [r for r in res.routing if r.get("step") == "summary"]


# ------------------------------------------------------------------ J-H2 (A): campaigns


def test_zero_gmv_segment_counts_as_zero_not_unknown() -> None:
    (row,) = merge_campaigns(
        [
            _raw("k1", "CDN/07", "100", "300", "150"),
            _raw("k2", "CDN/07", "50", "0", "0"),  # spend, no direct GMV: contributes 0
        ]
    )
    assert row["break_even"] == pytest.approx(2.0) and row["profit_after_ads"] == Decimal(0)


def test_unknown_campaign_takes_the_shop_value_labelled_ca_shop() -> None:
    rows = apply_shop_break_even(
        merge_campaigns(
            [_raw("k1", "CDN/05", "100", "300", None), _raw("k2", "CDN/06", "100", "300", "150")]
        ),
        3.09,
    )
    unknown, own = rows
    assert unknown["break_even"] == 3.09 and unknown["break_even_scope"] == SHOP_SCOPE_VI
    assert "break_even_scope" not in own and own["break_even"] == pytest.approx(2.0)
    assert "hoà vốn 3.09 (cả shop)" in campaign_row(unknown)["value_vi"]
    assert "(cả shop)" not in campaign_row(own)["value_vi"]
    assert apply_shop_break_even([dict(unknown, break_even=None)], None)[0]["break_even"] is None


def test_client_shaped_fixture_roas_above_break_even_is_lai() -> None:
    camps = apply_shop_break_even(
        merge_campaigns(
            [
                _raw("a", "CDN/A", "200", "1000", "400"),
                _raw("b", "CDN/A", "50", "0", "0"),  # a segment that only spent
                _raw("c", "CDN/B", "100", "0", "0"),  # no GMV at all: the shop value
            ]
        ),
        3.09,
    )
    by = {c["name"]: c for c in camps}
    assert by["CDN/A"]["roas"] == pytest.approx(4.0) and by["CDN/A"]["break_even"] == 2.5
    assert campaign_verdict(by["CDN/A"]) == "Lãi"
    assert (
        by["CDN/B"]["break_even_scope"] == SHOP_SCOPE_VI and campaign_verdict(by["CDN/B"]) == "Lỗ"
    )


# ------------------------------------------------------------------ J-H2 (B): shop level


async def test_lookup_reads_the_overview_profit_block() -> None:
    def ov(a: Any, b: Any) -> dict[str, Any]:
        # `shop_profit` has no contribution_before_ads; the figure lives in `profit`
        return {"shop_profit": {"net_revenue": 1000}, "profit": {"break_even_roas": 3.09}}

    shop = shop_rows(YDAY.replace(month=9), YDAY, gmv=1000.0, orders=3.0)
    out = await lookup.run_lookup(
        FakeData(shop, overview=ov), entities_labels(), "metric_total", "roas_break_even",
        PRESET, YDAY,
    )  # fmt: skip
    assert out["value"] == "3.09" and out["value_raw"] == pytest.approx(3.09)


def entities_labels() -> Any:
    from tests.unit.analytics_agent.test_engine import L

    return L


# ------------------------------------------------------------------ J-H2: product level


def _product(contribution: str, covered: str) -> ProductProfit:
    return ProductProfit(
        product_id="p1",
        orders=3,
        gmv=Decimal(covered),
        buyer_paid=Decimal(covered),
        buyer_paid_covered=Decimal(covered),
        gmv_covered=Decimal(covered),
        contribution=Decimal(contribution),
        ad_spend=Decimal(0),
        profit=Decimal(contribution),
        line_ads_display=Decimal(0),
        gmv_net=Decimal(covered),  # fully known: inside the 70-100 % gate
        gmv_known_net=Decimal(covered),
    )


def test_product_value_is_the_shared_profit_rows_contribution_and_break_even() -> None:
    got = _product_break_even(_product("250", "1000"))
    assert got == {"contribution_before_ads": Decimal(250), "break_even_roas": 4.0}
    assert _product_break_even(_product("0", "1000"))["break_even_roas"] is None


class _ProductData(FakeEntityData):
    async def product_profit(self, item: str, a: Any, b: Any) -> dict[str, Any] | None:
        return {"profit": 100.0, "margin_pct": 10.0, "break_even_roas": 3.5,
                "contribution_before_ads": 300.0}  # fmt: skip


async def test_product_question_answers_from_the_products_own_value() -> None:
    (ans,) = await entities.run_entity(
        None, _ProductData(_shop()), intent(), "roas_break_even", PRESET, YDAY,
        item_id="p1", item_name="Sản phẩm A",
    )  # fmt: skip
    assert ans["title_vi"] == "ROAS hoà vốn · Sản phẩm A" and ans["value"] == "3.50"
    assert ans["contribution_vi"] == "Đóng góp trước quảng cáo 300 đ"


async def test_which_products_lose_after_ads_lists_the_losing_ones_with_their_figures() -> None:
    rows = [
        {"item_id": "p1", "name": "Sản phẩm A", "profit": -500.0, "ad_spend": 900.0,
         "contribution_before_ads": 400.0, "break_even_roas": 4.5},
        {"item_id": "p2", "name": "Sản phẩm B", "profit": 800.0, "ad_spend": 100.0,
         "contribution_before_ads": 900.0, "break_even_roas": 2.0},
    ]  # fmt: skip
    it = intent(raw_text="sản phẩm nào lỗ sau quảng cáo", metric_phrase="lỗ sau quảng cáo")
    assert routing.entity_kind(it) == "product_loss"
    (ans,) = await entities.run_entity(
        "product_loss", FakeEntityData(_shop(), entity={"product_rows": rows}), it,
        "profit", PRESET, YDAY,
    )  # fmt: skip
    assert ans["title_vi"] == "Sản phẩm đang lỗ sau quảng cáo"
    (row,) = ans["rows"]
    assert row["label_vi"] == "Sản phẩm A" and row["value_vi"] == "Lỗ 500 đ"
    assert (
        "đóng góp trước quảng cáo 400 đ" in row["detail_vi"] and "hoà vốn 4.50" in row["detail_vi"]
    )
    none_lose = await entities.run_entity(
        "product_loss", FakeEntityData(_shop(), entity={"product_rows": rows[1:]}), it,
        "profit", PRESET, YDAY,
    )  # fmt: skip
    assert none_lose[0]["title_vi"] == "Chưa có sản phẩm nào lỗ sau quảng cáo"
