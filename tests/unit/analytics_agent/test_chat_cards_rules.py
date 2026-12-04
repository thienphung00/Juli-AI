"""C1-C4 (owner #112, #124 Q5-Q7): the rules of the cards Chat drafts.

- C1: a draft's kind is the lever asked for; the ads generator that emits several kinds never hands
  back the first one (the "remove a product from a group campaign" -> ROAS-target fault).
- C2: one card per action, at most 3, the options of one action are the versions of one card;
  a draft is Nháp until "Gửi vào Đề xuất".
- C3: an action with no card kind Juli can build -> text with the Shopee steps, never a card.
- C4: a card with no estimate reads "Chưa ước tính được" + one line of why, ranked below.
Fakes only: no paid call.
"""

from __future__ import annotations

import json
from typing import Any

from juli_backend.services.analytics_agent import advisor, levers
from juli_backend.services.analytics_agent import cards as cardstage
from tests.unit.analytics_agent.fakes import FakeCardEngine, FakeLLM, engine_card, tool_use, version
from tests.unit.analytics_agent.test_advisor import _ask_with, _rows, plan


def _card(title: str, kind: str, profit: float | None) -> dict[str, Any]:
    est = profit is not None
    return {
        "title": title,
        "change_kind": kind,
        "versions": [version("A", 1_000.0 if est else None, profit, estimable=est)],
    }


class Planner(FakeLLM):
    """Scripted tool turns, then a plan built from the refs the draft_card results returned:
    one action per draft_card call, in call order, with the lever it was called with."""

    def __init__(self, calls: list[tuple[str, str | None]]) -> None:
        self.calls_spec = calls
        drafts = [tool_use("draft_card", f"d{n}", kind=k, item=i) for n, (k, i) in enumerate(calls)]
        script = [[tool_use("product_margins", "t0")], drafts[:3]] + (
            [drafts[3:]] if drafts[3:] else []
        )
        super().__init__(None, agent_script=script)

    async def agent(self, system: Any, tools: Any, messages: Any, *, force_tool: Any = None):
        if not self.agent_script:
            refs: dict[str, str] = {}
            for m in messages:
                if m["role"] == "user" and isinstance(m["content"], list):
                    for r in m["content"]:
                        if str(r.get("tool_use_id", "")).startswith("d"):
                            refs[r["tool_use_id"]] = json.loads(r["content"]).get("card_ref") or ""
            actions = [
                {"lever": k, "card_ref": refs.get(f"d{n}") or "none", "why": "Theo số liệu."}
                for n, (k, _i) in enumerate(self.calls_spec)
            ]
            self.agent_script.append(plan(*actions, lead="Tuần này bán ổn định."))
        return await super().agent(system, tools, messages, force_tool=force_tool)


async def test_c1_remove_product_never_drafts_a_roas_target_card() -> None:
    """The fault: the engine's card for ads_remove_product was the ROAS-target one. A card whose
    kind is not the lever is refused by the engine; the plan never shows it as that lever."""
    wrong = {"ok": False, "reason": "kind_mismatch"}
    sink, res, _ = await _ask_with(
        Planner([("ads_remove_product", "p1")]),
        card_engine=FakeCardEngine(per_kind={"ads_remove_product": wrong}),
    )
    assert not [c for c in sink.of("card") if c["kind"] != "ads_remove_product"]
    assert all(c["kind"] != "ads_roas_target" for c in res.cards)


async def test_c1_the_card_title_is_the_engine_cards_own_title() -> None:
    card = _card("Gỡ sản phẩm khỏi chiến dịch nhóm — Găng tay", "ads_remove_product", None)
    sink, _, _ = await _ask_with(
        Planner([("ads_remove_product", "p1")]),
        card_engine=FakeCardEngine(per_kind={"ads_remove_product": {"ok": True, "card": card}}),
    )
    (ev,) = sink.of("card")
    assert ev["kind"] == "ads_remove_product"
    assert ev["title_vi"].startswith("Gỡ sản phẩm khỏi chiến dịch nhóm")


async def test_c2_c4_at_most_three_cards_estimable_by_profit_then_no_estimate() -> None:
    per = {
        "ads_budget": {"ok": True, "card": _card("Ngân sách", "ads_budget", 100.0)},
        "title": {"ok": True, "card": _card("Tên", "title", None)},
        "price": {"ok": True, "card": _card("Giá", "price", 900.0)},
        "flash_sale": {"ok": True, "card": _card("Flash", "flash_sale", 500.0)},
    }
    llm = Planner([("ads_budget", "p1"), ("title", "p1"), ("price", "p1"), ("flash_sale", "p1")])
    sink, res, _ = await _ask_with(llm, card_engine=FakeCardEngine(per_kind=per))
    cards = sink.of("card")
    assert len(cards) <= advisor.MAX_DRAFTS == 3
    kinds = [c["kind"] for c in cards]
    assert kinds == ["price", "ads_budget", "title"]  # 900 > 100, then the one with no estimate
    assert [c["kind"] for c in res.cards] == kinds  # the drafts stored = the cards shown
    no_est = cards[-1]
    assert no_est["estimable"] is False
    assert no_est["recommendation_vi"].startswith("—")
    assert no_est["not_estimable_reason_vi"]
    # #124 Q6: the card itself carries its Shopee steps (shown wherever the card is opened)
    from juli_backend.services.analytics_agent.levers import steps_vi

    assert no_est["steps_vi"] == steps_vi("title") and no_est["steps_vi"]
    assert all(
        "steps_vi" not in c for c in cards[:-1]
    )  # an estimable card is sent, not done by hand


async def test_c2_options_of_one_action_are_versions_of_one_card() -> None:
    sink, res, _ = await _ask_with(
        Planner([("product_discount", "p1")]),
        card_engine=FakeCardEngine(
            per_kind={
                "product_discount": {
                    "ok": True,
                    "card": {**engine_card(), "change_kind": "product_discount"},
                }
            }
        ),
    )
    (ev,) = sink.of("card")
    assert [v["label_vi"] for v in ev["versions"]] == ["Nhẹ", "Vừa", "Mạnh"]
    assert len(res.cards) == 1 and res.cards[0]["draft_ref"] == ev["draft_ref"]


async def test_c3_an_action_with_no_card_kind_is_text_with_the_shopee_steps() -> None:
    none = {"ok": False, "reason": levers.NO_SPEC_BUILDER}
    sink, res, _ = await _ask_with(
        Planner([("ads_new_campaign", "p1")]),
        card_engine=FakeCardEngine(per_kind={"ads_new_campaign": none}),
    )
    assert not sink.of("card") and not res.cards
    (row,) = _rows(sink)
    assert row["lever"] == "ads_new_campaign" and row["value_vi"] == advisor.TEXT_ONLY_VALUE_VI
    assert row["steps_vi"] == levers.steps_vi("ads_new_campaign")
    assert row["steps_vi"][0] == "Mở Kênh Người Bán › Marketing › Quảng cáo Shopee."
    assert "Các bước:" in row["detail_vi"]


def test_c3_the_reason_code_is_the_generators_own() -> None:
    from juli_backend.services.analytics_agent import create_card
    from juli_backend.services.shopee_recommendations import generators

    assert levers.NO_SPEC_BUILDER == generators.NO_SPEC_BUILDER == create_card.NO_SPEC_BUILDER
    builderless = [k for k in levers.card_kinds() if not generators.has_spec_builder(k)]
    assert builderless and all(levers.steps_vi(k) for k in builderless)


def test_c4_reason_line_and_ranking() -> None:
    with_reason = {
        "versions": [
            {
                "label": "A",
                "result": {
                    "estimable": False,
                    "forecast": {"reason_text": "Chưa có lịch sử quảng cáo ở mức này để đo."},
                },
            }
        ]
    }
    assert cardstage.not_estimable_reason(with_reason).startswith("Chưa có lịch sử")
    assert (
        cardstage.not_estimable_reason({}, "generator_returned_none")
        == (cardstage.NO_OPTION_VI["generator_returned_none"])
    )
    evs = [
        {"draft_ref": "a", "estimable": False, "profit_p50": None},
        {"draft_ref": "b", "estimable": True, "profit_p50": 10.0},
        {"draft_ref": "c", "estimable": True, "profit_p50": 30.0},
    ]
    assert [e["draft_ref"] for e in cardstage.rank_drafts(evs)] == ["c", "b", "a"]


def test_c2_send_keeps_the_engine_cards_kind_and_target() -> None:
    """A draft goes to Đề xuất as the engine card it is: its own kind, products, campaign and
    the generator's extras (an ads card keeps its campaign)."""
    from juli_backend.services.juli_agent_api.cards import _variants

    draft = {
        "kind": "ads_remove_product",
        "item_id": "p1",
        "engine_card": {
            "change_kind": "ads_remove_product",
            "scope": {"product_ids": ["p1"], "campaign_key": "camp-1"},
            "candidate_extra": {"magnitude_pct": 10.0},
            "wiring_key": "roas",
            "versions": [{"label": "Gỡ", "inputs": {}}],
        },
    }
    (v,) = _variants(draft)
    assert v["change_kind"] == "ads_remove_product" and v["items"] == ["p1"]
    assert v["campaign_key"] == "camp-1" and v["extra"] == {"magnitude_pct": 10.0}
    assert v["wiring_key"] == "roas"


def test_no_spec_levers_name_what_juli_cannot_estimate() -> None:
    no_spec = {
        "versions": [{"result": {"forecast": {"reason_code": "no_spec", "reason_text": "x"}}}]
    }
    for kind, word in (
        ("ads_budget", "ngân sách"),
        ("variation_set", "phân loại"),
        ("ads_remove_product", "gỡ sản phẩm"),
    ):
        why = cardstage.not_estimable_reason(no_spec, "no_spec", kind)
        assert word in why and why == cardstage.NO_SPEC_KIND_VI[kind]
    # another kind keeps the engine's own sentence; no reason table entry carries a figure
    assert cardstage.not_estimable_reason(no_spec, "no_spec", "voucher") == "x"
    assert not any(ch.isdigit() for t in cardstage.NO_SPEC_KIND_VI.values() for ch in t)


def test_chat_margin_rate_is_the_registry_contribution_margin_on_net_revenue() -> None:
    from decimal import Decimal as D
    from types import SimpleNamespace as NS

    from juli_backend.services.analytics_agent.cards_service import ServiceCardEngine

    def pair(order: str, revenue: str, contribution: str) -> tuple[Any, Any]:
        z = D(0)
        pb = NS(
            excluded_reason=None, contribution=D(contribution), revenue=D(revenue), cogs=z,
            vat_input_credit=z, packaging=z, fees_total=D(revenue) - D(contribution),
            income_costs_total=z, commission=z, promo_discount=z, voucher=z, bundle=z,
        )  # fmt: skip
        return NS(order_id=order, affiliate=False), pb

    env = NS(view=NS(pairs=[pair("a", "800", "200"), pair("b", "800", "200"), pair("c", "9", "9")]))
    rate = ServiceCardEngine._margin_rate(env, {"a", "b"})
    assert (
        rate is not None and abs(rate - 0.25) < 1e-9
    )  # 400 / 1600 net revenue, whatever the buyers' GMV was
