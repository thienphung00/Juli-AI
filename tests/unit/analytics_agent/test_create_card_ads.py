"""F12 (batch f, owner #284): Chat drafts a Dịch vụ hiển thị Sản phẩm card from a product, a daily
budget and dates; a ROAS target only when the seller gives one; the builder's limits and refusals;
a DRAFT only (the seller approves it in the card). Fake parser output only: no paid runs."""

from __future__ import annotations

import json
from datetime import date
from typing import Any, cast

from juli_backend.services.analytics_agent import AskRequest, create_card, fmt, routing, run
from tests.unit.analytics_agent.fakes import (
    FakeCardEngine,
    FakeData,
    FakeJev,
    FakeLLM,
    ListSink,
    shop_rows,
    version,
)
from tests.unit.analytics_agent.test_engine import SHOP, L, full
from tests.unit.analytics_agent.test_routing import intent

YDAY = date(2026, 11, 22)  # today Monday 23/11 (VN)
SLOTS: dict[str, Any] = {
    "card_type": "ads_new",
    "from_date": "2026-11-26",
    "to_date": "2026-12-02",
    "daily_budget": 150_000,
    "roas_target": None,
    "item_id": "p1",
    "item_name": "Túi đựng rác",
}
TEXT = "Tạo quảng cáo Dịch vụ hiển thị cho Túi đựng rác, 150k/ngày, 26/11-02/12"


class AdsEngine(FakeCardEngine):
    """The builder answers a new campaign with an ``ads_new_campaign`` card."""

    def __init__(self, card: dict[str, Any] | None = None, refused: str | None = None) -> None:
        super().__init__()
        self.card = card
        self.refused = refused

    async def build_custom(self, spec: dict[str, Any], as_of: date) -> dict[str, Any]:
        self.custom_calls = [*getattr(self, "custom_calls", []), spec]
        if self.refused:
            return {"ok": False, "reason": self.refused}
        card = self.card or {
            "title": "Chiến dịch quảng cáo mới — Túi đựng rác",
            "versions": [version("Quảng cáo mới", 1_000_000.0, 80_000.0)],
        }
        return {"ok": True, "kind": "ads_new_campaign", "card": card}


def _llm(**kw: Any) -> FakeLLM:
    it = intent(
        question_type="create_card", metric_phrase=None, time_phrase=None, **{**SLOTS, **kw}
    )
    return FakeLLM({"restated_vi": "Tạo quảng cáo Dịch vụ hiển thị Sản phẩm", "intents": [it]})


async def _run(llm: FakeLLM, eng: FakeCardEngine, cards: list[dict[str, Any]] | None = None):
    sink = ListSink()
    res = await run(
        AskRequest(shop_id=SHOP, platform="shopee", as_of=YDAY, text=TEXT),
        llm=llm,
        jev=FakeJev(lambda s, q: full()),
        sink=sink,
        labels=L,
        data=FakeData(shop_rows(date(2026, 9, 1), YDAY, gmv=1000.0, orders=3.0), cards=cards),
        card_engine=eng,
    )
    return sink, res


async def test_a_clear_request_drafts_the_builders_setup_without_a_roas_target() -> None:
    eng = AdsEngine()
    sink, res = await _run(_llm(), eng)
    (spec,) = eng.custom_calls
    assert spec == {
        "kind": "ads_new",
        "campaign": "single",
        "item_ids": ["p1"],
        "daily_budget": 150_000,
        "roas_target": None,  # Shopee-optimised: a ROAS target only when the seller gives one
        "start": "2026-11-26",
        "end": "2026-12-02",
    }
    (card,) = sink.of("card")
    assert card["kind"] == "ads_new_campaign" and card["item_id"] == "p1"
    assert card["window_vi"] == "26/11 00:00–02/12 23:59"  # the card's own dates
    assert card["draft_ref"].startswith("d_")  # a draft: the seller sends / approves it
    assert [c["kind"] for c in res.cards] == ["ads_new_campaign"]


async def test_a_roas_target_said_is_carried() -> None:
    eng = AdsEngine()
    await _run(_llm(roas_target=6.0), eng)
    assert eng.custom_calls[0]["roas_target"] == 6.0


async def test_no_end_date_is_the_builders_thirty_day_horizon() -> None:
    eng = AdsEngine()
    sink, _ = await _run(_llm(to_date=None), eng)
    assert eng.custom_calls[0]["end"] is None
    assert sink.of("card")[0]["window_vi"] == "26/11 00:00–25/12 23:59"


async def test_a_missing_budget_or_product_is_asked_once() -> None:
    eng = AdsEngine()
    sink, _ = await _run(_llm(daily_budget=None), eng)
    nc = sink.of("needs_choice")[0]
    assert "ngân sách mỗi ngày" in nc["question_vi"]
    assert not sink.of("card") and not getattr(eng, "custom_calls", [])
    sink, _ = await _run(_llm(item_id=None, item_name=None, product_phrase=None), eng)
    assert "sản phẩm" in sink.of("needs_choice")[0]["question_vi"]


def test_the_builders_limits() -> None:
    today = date(2026, 11, 23)

    def problems(**kw: Any) -> list[str]:
        return create_card.validate(create_card.slots_of({**SLOTS, **kw}), today)

    assert problems() == []
    floor = fmt.value("gmv", 100_000)  # Shopee's minimum, in Chat's money format
    assert any(floor in p for p in problems(daily_budget=50_000))
    assert any("ROAS" in p for p in problems(roas_target=0))
    assert any("ROAS" in p for p in problems(roas_target=101))
    assert any("365 ngày" in p for p in problems(to_date="2027-12-31"))


async def test_a_budget_under_shopees_minimum_is_explained_and_nothing_is_built() -> None:
    eng = AdsEngine()
    sink, _ = await _run(_llm(daily_budget=50_000), eng)
    assert fmt.value("gmv", 100_000) in "".join(e["text"] for e in sink.of("text_delta"))
    assert not sink.of("card") and not getattr(eng, "custom_calls", [])


def _stored_campaign(
    items: list[str], status: str = "sent", code: str = "JC-TEST-0001"
) -> dict[str, Any]:
    """A new-campaign card as ``ServiceData.open_cards`` returns it from ``shop_proposals``: the
    coarse stored kind ("ads"), the card's own kind in ``change_kind``, ``item_id`` = the first
    product only, every product in ``change_after.items`` (a JSON text)."""
    return {
        "kind": "ads",
        "change_kind": "ads_new_campaign",
        "item_id": items[0],
        "status": status,
        "planned_start": None,
        "subject_label": "Chiến dịch quảng cáo mới",
        "change_after": json.dumps(
            {
                "change_kind": "ads_new_campaign",
                "campaign": "new",
                "daily_budget": 150000,
                "items": items,
                "inputs": {"daily_budget": 150000, "start": "2026-11-26"},
            }
        ),
        "code": code,
    }


async def test_one_product_one_new_campaign_an_open_one_is_named_not_doubled() -> None:
    sink, _ = await _run(_llm(), AdsEngine(), cards=[_stored_campaign(["p1"])])
    nc = sink.of("no_card")[0]
    assert nc["existing_card_code"] == "JC-TEST-0001"
    assert not sink.of("card")


async def test_a_group_campaign_holding_the_product_blocks_a_second_one() -> None:
    eng = AdsEngine()
    sink, _ = await _run(_llm(), eng, cards=[_stored_campaign(["p9", "p1", "p3"])])
    assert sink.of("no_card")[0]["existing_card_code"] == "JC-TEST-0001"
    assert not sink.of("card") and not getattr(eng, "custom_calls", [])


async def test_a_campaign_of_another_product_does_not_block_a_draft() -> None:
    sink, _ = await _run(_llm(), AdsEngine(), cards=[_stored_campaign(["p2"])])
    assert len(sink.of("card")) == 1 and not sink.of("no_card")


async def test_a_withdrawn_or_expired_campaign_does_not_block_a_draft() -> None:
    cards = [
        _stored_campaign(["p1"], status="withdrawn"),
        _stored_campaign(["p1"], status="expired"),
    ]
    sink, _ = await _run(_llm(), AdsEngine(), cards=cards)
    assert len(sink.of("card")) == 1 and not sink.of("no_card")


async def test_the_refusal_names_the_card_for_this_product() -> None:
    sink, _ = await _run(_llm(), AdsEngine(), cards=[_stored_campaign(["p9", "p1"])])
    assert sink.of("no_card")[0]["reason_vi"] == "Đã có thẻ JC-TEST-0001 cho sản phẩm này"


def test_chat_and_the_builder_share_one_open_campaign_check() -> None:
    """``store.open_campaign_of`` is the one check (Chat here, the builder in
    ``manual.create_manual``): any product of the group, the open statuses only."""
    from juli_backend.services.shopee_recommendations import store

    for status in ("draft", "sent", "changes_requested", "planned", "approved", "executed"):
        hit = store.open_campaign_of([_stored_campaign(["p9", "p1"], status=status)], {"p1"})
        assert hit is not None and hit["code"] == "JC-TEST-0001", status
    for status in ("withdrawn", "expired", "rejected", "superseded", "measured"):
        assert store.open_campaign_of([_stored_campaign(["p1"], status=status)], {"p1"}) is None
    assert store.open_campaign_of([_stored_campaign(["p2"])], {"p1", "p3"}) is None
    as_dict = {**_stored_campaign(["p2", "p3"]), "change_after": {"items": ["p2", "p3"]}}
    assert store.open_campaign_of([as_dict], {"p3"}) is not None
    assert store.campaign_duplicate_message("JC-TEST-0001") == (
        "Đã có thẻ JC-TEST-0001 cho sản phẩm này"
    )


async def test_another_ads_card_of_the_product_is_not_a_second_campaign() -> None:
    other = {**_stored_campaign(["p1"]), "change_kind": "ads_budget"}
    sink, _ = await _run(_llm(), AdsEngine(), cards=[other])
    assert len(sink.of("card")) == 1


async def test_no_figure_is_the_builders_dash_and_its_reason() -> None:
    v = version("Quảng cáo mới", None, None, estimable=False)
    v["result"]["forecast"] = {"reason_code": "data_stale", "reason_text": "Đơn hàng đến 20/11"}
    eng = AdsEngine(card={"title": "Chiến dịch quảng cáo mới — Túi đựng rác", "versions": [v]})
    sink, _ = await _run(_llm(), eng)
    (card,) = sink.of("card")
    assert card["estimable"] is False
    assert card["not_estimable_reason_vi"] == "Đơn hàng đến 20/11"


async def test_an_excluded_product_says_the_builders_reason() -> None:
    sink, _ = await _run(_llm(), AdsEngine(refused="item_excluded"))
    assert "Sản phẩm này đã bị loại trừ" in "".join(e["text"] for e in sink.of("text_delta"))
    assert not sink.of("card")


async def test_the_card_type_question_offers_the_ads_card() -> None:
    sink, _ = await _run(_llm(card_type=None), AdsEngine())
    opts = sink.of("needs_choice")[0]["options"]
    ads = next(o for o in opts if o["value"] == "card_type=ads_new")
    assert ads["label_vi"] == "Dịch vụ hiển thị Sản phẩm"


def test_the_parser_schema_has_the_ads_slots() -> None:
    props = routing.INTENT_TOOL["input_schema"]["properties"]["intents"]["items"]["properties"]
    card = props["card"]
    assert "ads_new" in card["properties"]["card_type"]["enum"]
    assert {"daily_budget", "roas_target"} <= set(card["required"])
    it = routing.flatten_card(
        {
            "question_type": "create_card",
            "card": {**routing.CARD_SLOT_EMPTY, "card_type": "ads_new", "daily_budget": 200_000},
        }
    )
    assert it["daily_budget"] == 200_000 and it["roas_target"] is None
    assert "Dịch vụ hiển thị" in routing.PARSE_SYSTEM


async def test_chat_reads_cards_on_its_real_clock(monkeypatch) -> None:
    """F5: the production card engine gets the run's clock (old data judged on it, as the
    builder judges it), never the as_of 12:00 a replay uses."""
    from datetime import datetime

    from juli_backend.services.analytics_agent import engine as agent

    seen: dict[str, Any] = {}

    class Spy(AdsEngine):
        def __init__(self, factory: Any, shop: Any, *, now: Any = None) -> None:
            super().__init__()
            seen["now"] = now

    class Data(FakeData):
        def __init__(
            self, factory: Any, shop: Any, platform: str = "shopee", now: Any = None
        ) -> None:
            super().__init__(shop_rows(date(2026, 9, 1), YDAY, gmv=1000.0, orders=3.0))

    monkeypatch.setattr(agent, "ServiceCardEngine", Spy)
    monkeypatch.setattr(agent, "ServiceData", Data)

    async def _no_calendar_read(_factory: Any) -> None:  # R1-S1: the fake factory opens nothing
        return None

    monkeypatch.setattr(agent, "_refresh_sale_calendar", _no_calendar_read)

    def clock() -> datetime:
        return datetime(2026, 11, 23, 9)

    await run(
        AskRequest(shop_id=SHOP, platform="shopee", as_of=YDAY, text=TEXT),
        read_session_factory=cast(Any, object()),
        llm=_llm(),
        jev=FakeJev(lambda s, q: full()),
        sink=ListSink(),
        labels=L,
        now=clock,
    )
    assert seen["now"] is clock
