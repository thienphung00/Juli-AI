"""b1201d-fix1 D3 / D5 / D6 (independent verifier + owner #276, 2026-12-01). SQLite; synthetic.

- D3: the seller's own import still records a card that expired unanswered (planned-changes file
  "hoàn thành"; an outside-Juli re-import, also after a board reset); a card withdrawn for another
  reason keeps today's behaviour.
- D5: after a card expires, the same change on the same product is not sent again for 7 days.
- D6: Chat's lookup by code finds an expired card and names its status.
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import timedelta

import pytest

from juli_backend.models.shop_proposals import ShopProposal
from juli_backend.services import planned_changes as pc
from juli_backend.services.analytics_agent import cards_service
from juli_backend.services.planned_changes import external
from juli_backend.services.shopee_recommendations import (
    board_reset,
    daily_generation,
    service,
    store,
)
from juli_backend.services.shopee_recommendations import execution_state as es
from juli_backend.services.shopee_recommendations.cards import build_card
from juli_backend.services.shopee_recommendations.loader import load_env
from tests.support.shopee_reco import AS_OF, NOW, seed_reco_shop
from tests.unit import test_planned_changes as tpc
from tests.unit import test_shopee_daily_cards as daily_t
from tests.unit import test_shopee_reco_board_sync as bs
from tests.unit import test_shopee_reco_expiry as expiry

shop = bs.shop
WEEK = timedelta(days=7)
BASE = dict(ref="PL1", item_id="1002", kind="Gom phân loại", after=tpc.VARIATION_TEXT, window="7")


# ------------------------------------------------------------------ D3: imports


async def _imported_then_expired(session, *, expire=True):
    seeded = await seed_reco_shop(session)
    await session.commit()
    actor = pc.Actor("seller", user_id=seeded.user.id)
    first = tpc._xlsx(tpc._row(**BASE))
    await pc.apply_import(session, seeded.shop_id, first, actor=actor, reason="a", now=tpc.NOW)
    await session.commit()
    p = (await tpc._by_ref(session, seeded.shop_id))["PL1"]
    assert p.status == "sent"
    later = tpc.NOW + timedelta(days=8)
    if expire:
        assert await service.expire_old(session, seeded.shop_id, now=later) == 1
        await session.commit()
    return seeded, actor, later


@pytest.mark.parametrize("expire", [False, True])
async def test_a_done_import_records_an_expired_card_as_before_it_expired(session, expire):
    seeded, actor, later = await _imported_then_expired(session, expire=expire)
    done = tpc._xlsx(tpc._row(**BASE, decision="đồng ý", status="hoàn thành", date="17/10/2026"))
    result = await pc.apply_import(
        session, seeded.shop_id, done, actor=actor, reason="b", now=later
    )
    await session.commit()
    p = (await tpc._by_ref(session, seeded.shop_id))["PL1"]
    await session.refresh(p)
    assert (result.executed, p.status) == (1, "executed")
    (row,) = result.rows
    assert row["reopened"] is expire  # the result says the expired card was answered
    rows = (await es.measurement_states(session, seeded.shop_id, now=later))["cards"]
    assert [r["card_id"] for r in rows] == [str(p.id)]
    again = await pc.preview_import(session, seeded.shop_id, done, now=later)
    assert [x.action for x in again.plans] == ["unchanged"]  # unchanged = really recorded


async def test_an_import_with_nothing_to_answer_leaves_the_expired_card_closed(session):
    seeded, actor, later = await _imported_then_expired(session)
    moved = tpc._xlsx(tpc._row(**{**BASE, "window": "14"}))
    preview = await pc.preview_import(session, seeded.shop_id, moved, now=later)
    if [x.action for x in preview.plans] == ["advance"]:
        await pc.apply_import(session, seeded.shop_id, moved, actor=actor, reason="c", now=later)
        await session.commit()
    p = (await tpc._by_ref(session, seeded.shop_id))["PL1"]
    await session.refresh(p)
    assert p.status == "withdrawn"


async def test_a_card_withdrawn_for_another_reason_is_not_reopened(session):
    seeded, actor, later = await _imported_then_expired(session, expire=False)
    p = (await tpc._by_ref(session, seeded.shop_id))["PL1"]
    await service.withdraw(session, seeded.shop_id, p.id, reason_code="duplicate", now=later)
    await session.commit()
    assert not await service.reopen_expired(session, seeded.shop_id, p, now=later)
    assert p.status == "withdrawn"


@pytest.mark.parametrize("reset", [False, True])
async def test_an_expired_outside_juli_ref_no_longer_blocks_a_reimport(session, shop, reset):
    result = await bs._commit(session, shop)
    await session.commit()
    td3 = next(c for c in result.cards if c["ref"] == "TD-3")
    assert td3["status"] == "sent"
    later = bs.NOW + timedelta(days=8)
    assert await service.expire_old(session, shop.shop_id, now=later) >= 1
    if reset:
        await board_reset.reset_board(
            session, shop.shop, user_id=shop.user.id, reviewer=False, now=later
        )
    await session.commit()
    refs = await external.existing_refs(session, shop.shop_id)
    assert "TD-3" not in refs
    p = await session.get(ShopProposal, uuid.UUID(td3["card_id"]))
    assert p.status == "withdrawn"  # the expired card stays as history


# ------------------------------------------------------------------ D5: 7-day cooldown


async def _sent(session, sid):
    out = []
    for _p, c in await store.list_cards(session, sid, statuses=["sent"]):
        out.append(store.cooldown_key(c))
    return out


async def test_the_same_change_is_not_sent_again_for_seven_days_after_it_expired(
    session, monkeypatch
):
    monkeypatch.setattr("juli_backend.services.forecast.triggers.clears_band", lambda *a: True)
    seeded = await seed_reco_shop(session)
    await session.commit()
    sid = seeded.shop_id
    await daily_generation.run_shop(session, sid, now=daily_t.NOW)
    await session.commit()
    old = set(await _sent(session, sid))
    assert old
    monkeypatch.setattr(daily_generation.forecast_base, "stale_marker", lambda *a, **k: None)

    second = await daily_generation.run_shop(
        session, sid, now=daily_t.NOW + WEEK + timedelta(hours=1)
    )
    await session.commit()
    assert second.expired == len(old)
    assert not set(await _sent(session, sid)) & old  # none of the expired changes came back

    await daily_generation.run_shop(session, sid, now=daily_t.NOW + 2 * WEEK + timedelta(hours=2))
    await session.commit()
    # 7 days after they expired, the same changes may be sent again
    back = set(await _sent(session, sid)) & old
    assert back


def test_the_cooldown_identity_is_the_change_kind_and_its_products():
    a = {"change_kind": "price", "scope": {"product_ids": ["2", "1"], "level": "product"}}
    b = {"change_kind": "price", "scope": {"product_ids": ["1", "2"], "level": "product"}}
    c = {"change_kind": "title", "scope": {"product_ids": ["1", "2"], "level": "product"}}
    assert store.cooldown_key(a) == store.cooldown_key(b) != store.cooldown_key(c)


async def test_an_imported_card_that_expired_holds_nothing_back(session, shop):
    """Imported and manual cards never start a cooldown; only the engine's own cards do."""
    later = bs.NOW + timedelta(days=8)
    result = await bs._commit(session, shop)
    await session.commit()
    assert await service.expire_old(session, shop.shop_id, now=later) >= 1
    await session.commit()
    assert result.cards and await store.cooling_down(session, shop.shop_id, later) == set()


# ------------------------------------------------------------------ D6: Chat lookup by code


async def test_chat_finds_an_expired_card_by_code_and_names_its_status(session):
    seeded = await seed_reco_shop(session)
    await session.commit()
    sid = seeded.shop_id
    env = await load_env(session, sid, as_of=AS_OF)
    card = build_card(env, expiry._three_on_one_product()[0], now=NOW)
    card["rank"] = {"position": 1, "score": 1.0}
    cid = await store.save_card(session, sid, card, cycle="2026-10", position=1, now=NOW)
    await service.publish(session, sid, [cid], now=NOW)
    await session.commit()
    code = (await session.get(ShopProposal, cid)).code

    @asynccontextmanager
    async def factory():
        yield session

    engine = cards_service.ServiceCardEngine(factory, sid)
    before = await engine.stored_card(code)
    assert before["ok"] and before["card"]["title"] == card["title"]
    assert await service.expire_old(session, sid, now=NOW + WEEK) == 1
    await session.commit()
    got = await engine.stored_card(code)
    assert got["ok"] and got["status"] == "expired"
    assert got["card"]["title"] == f"{card['title']} · {cards_service.EXPIRED_LABEL}"
