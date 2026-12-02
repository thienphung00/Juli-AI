"""Owner #185: the card's hover sentence is read from its saved reason code, never from the text
stored with the result: a changed sentence reaches every stored card with no recompute and no
engine version bump. Pure helper first, then the stored-card read. SQLite; synthetic."""

from __future__ import annotations

import copy

from sqlalchemy import select

from juli_backend.models.card_events import CardEvent
from juli_backend.services.shopee_builder.reasons import REASON_TEXT, current_texts
from juli_backend.services.shopee_recommendations import result_store, service, store
from juli_backend.services.shopee_recommendations.cards import build_card
from juli_backend.services.shopee_recommendations.loader import load_env
from juli_backend.services.shopee_recommendations.model import Candidate
from tests.support.shopee_reco import AS_OF, NOW, seed_reco_shop

OLD = "Chưa đủ số liệu của shop để tính phương án này."


def _stored(code: str | None, text: str | None = OLD) -> dict:
    return {"reason_code": code, "reason_text": text}


def _block() -> dict:
    """A result block as it was stored before the sentences changed."""
    return {
        "estimable": False,
        "reason": "no_spec",
        "forecast": _stored("no_spec"),
        "option": {
            **_stored("needs_trial_run"),
            "warnings": [
                {"type": "profit_unknown", **_stored("profit_cost_missing"), "message": OLD}
            ],
        },
    }


def test_every_stored_sentence_follows_its_saved_code():
    card = {
        "forecast": _stored("no_spec"),
        "result": _block(),
        "versions": [{"version": 1, "result": _block(), "forecast": _stored("no_spec")}],
        "result_at_approval": {"version": 1, "forecast": _stored("not_computed")},
        # an older warning: the code and the message only
        "warnings": [{"type": "profit_unknown", "reason_code": "profit_by_design", "message": OLD}],
    }
    current_texts(card)
    assert card["forecast"]["reason_text"] == REASON_TEXT["no_spec"]
    for block in (card["result"], card["versions"][0]["result"]):
        assert block["forecast"]["reason_text"] == REASON_TEXT["no_spec"]
        assert block["option"]["reason_text"] == REASON_TEXT["needs_trial_run"]
        warning = block["option"]["warnings"][0]
        assert warning["reason_text"] == warning["message"] == REASON_TEXT["profit_cost_missing"]
    assert card["versions"][0]["forecast"]["reason_text"] == REASON_TEXT["no_spec"]
    assert card["result_at_approval"]["forecast"]["reason_text"] == REASON_TEXT["not_computed"]
    assert card["warnings"][0]["message"] == REASON_TEXT["profit_by_design"]
    assert "reason_text" not in card["warnings"][0]  # no key is added


def test_an_unknown_code_no_code_and_other_reason_tables_keep_their_stored_text():
    kept = {
        "retired": _stored("a_retired_code"),
        "none": _stored(None, None),
        "other_table": {"reason": "not_read_yet", "reason_text": OLD},
        "warning": {"type": "profit_unknown", "reason_code": "a_retired_code", "message": OLD},
        # a known code on a warning of another type keeps its own message
        "note": {"type": "note", "reason_code": "no_spec", "message": "ghi chú"},
        "numbers": [1, None, "x"],
    }
    node = copy.deepcopy(kept)
    current_texts(node)
    assert node == kept


async def test_a_stored_card_reads_the_current_sentence_and_nothing_is_rewritten(session):
    seeded = await seed_reco_shop(session)
    await session.commit()
    sid = seeded.shop_id
    env = await load_env(session, sid, as_of=AS_OF)
    card = build_card(env, Candidate("product_discount", ("1001",), {"discount_pct": 15}), now=NOW)
    card["rank"] = {"position": 1, "score": 1.0}
    card["forecast"] = _stored("no_spec")
    card["versions"] = [{"version": 1, "inputs": card["inputs"], "result": _block()}]
    card["result"] = _block()
    cid = await store.save_card(session, sid, card, cycle="2026-10", position=1, now=NOW)
    await service.publish(session, sid, [cid], now=NOW)
    await session.commit()
    frozen_query = select(CardEvent.payload).where(
        CardEvent.card_id == cid, CardEvent.event_type == "proposed"
    )

    read = await store.card_payload(session, sid, cid)
    assert read["forecast"]["reason_text"] == REASON_TEXT["no_spec"]
    assert read["versions"][0]["result"]["option"]["reason_text"] == REASON_TEXT["needs_trial_run"]
    [(_, listed)] = await store.list_cards(session, sid)
    assert listed["result"]["forecast"]["reason_text"] == REASON_TEXT["no_spec"]
    shown = await service.list_cards(session, sid, audience="seller", now=NOW)
    assert shown["cards"][0]["forecast"]["reason_text"] == REASON_TEXT["no_spec"]
    assert (await session.scalar(frozen_query))["forecast"]["reason_text"] == OLD

    # a recomputed result lives in the card's metadata: read through the same helper
    await store.set_meta(session, sid, cid, {result_store.META_RESULTS: {"1": _block()}})
    await session.commit()
    detail = await service.card_detail(session, sid, cid, audience="seller")
    assert detail["forecast"]["reason_text"] == REASON_TEXT["no_spec"]
    assert (
        detail["result"]["option"]["warnings"][0]["message"] == REASON_TEXT["profit_cost_missing"]
    )
    meta = await store.card_meta(session, sid, cid)
    assert meta[result_store.META_RESULTS]["1"]["forecast"]["reason_text"] == OLD
