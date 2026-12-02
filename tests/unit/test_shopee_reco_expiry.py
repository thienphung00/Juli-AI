"""Owner #184: a card waiting for approval with no answer expires after 7 days. It leaves Đề xuất
and shows in history (status ``expired``), no longer locks its product or counts as an open
duplicate, and the product's next card moves up. No other status expires. SQLite; synthetic."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from juli_backend.models.card_events import CardEvent
from juli_backend.models.shop_proposals import ShopProposal
from juli_backend.services.shop_proposals import ProposalError
from juli_backend.services.shopee_recommendations import (
    manual,
    plans,
    product_queue,
    refs,
    service,
    stale,
    store,
)
from juli_backend.services.shopee_recommendations.cards import build_card
from juli_backend.services.shopee_recommendations.loader import load_env
from juli_backend.services.shopee_recommendations.model import Candidate
from tests.support.shopee_reco import AS_OF, NOW, seed_reco_shop

WEEK = timedelta(days=7)


def _three_on_one_product() -> list[Candidate]:
    return [
        Candidate("product_discount", ("1001",), {"discount_pct": 15}, wiring_key="ctor"),
        Candidate(
            "min_spend_voucher",
            ("1001",),
            {"value": 3000, "min_spend": 90_000, "quantity": 50, "days": 14},
            wiring_key="aov",
        ),
        Candidate("bundle_deal", ("1001",), {"tier2_pct": 4, "tier3_pct": 6}, wiring_key="aov"),
    ]


@pytest.fixture
async def shop(session):
    """Three draft cards on one product, queued best first."""
    seeded = await seed_reco_shop(session)
    await session.commit()
    env = await load_env(session, seeded.shop_id, as_of=AS_OF)
    ids = []
    for n, cand in enumerate(_three_on_one_product(), 1):
        card = build_card(env, cand, now=NOW)
        assert card is not None, cand.kind
        card["rank"] = {"position": n, "score": 3.0 - n}
        ids.append(
            await store.save_card(
                session, seeded.shop_id, card, cycle="2026-10", position=n, now=NOW
            )
        )
    await product_queue.requeue_products(session, seeded.shop_id, ["1001"], NOW)
    await session.commit()
    return seeded, ids


async def _queue(session, ids: list[uuid.UUID]) -> list[int | None]:
    rows = (await session.scalars(select(ShopProposal).where(ShopProposal.id.in_(ids)))).all()
    by = {p.id: p.product_queue for p in rows}
    return [by[i] for i in ids]


async def _expired_head(session, shop) -> tuple[uuid.UUID, list[uuid.UUID]]:
    """The head card sent a week ago and expired; the other two sent three days later."""
    seeded, ids = shop
    sid = seeded.shop_id
    await service.publish(session, sid, [ids[0]], now=NOW)
    await service.publish(session, sid, ids[1:], now=NOW + timedelta(days=3))
    assert await service.expire_old(session, sid, now=NOW + WEEK) == 1
    await session.commit()
    return sid, ids


async def test_a_card_sent_seven_days_ago_leaves_de_xuat_and_shows_in_history(session, shop):
    seeded, ids = shop
    sid = seeded.shop_id
    await service.publish(session, sid, [ids[0]], now=NOW)
    assert await service.expire_old(session, sid, now=NOW + WEEK - timedelta(minutes=1)) == 0
    assert await service.expire_old(session, sid, now=NOW + WEEK) == 1
    await session.commit()
    assert await service.expire_old(session, sid, now=NOW + WEEK + timedelta(days=1)) == 0
    events = await session.scalar(
        select(func.count())
        .select_from(CardEvent)
        .where(CardEvent.card_id == ids[0], CardEvent.event_type == "expired")
    )
    assert events == 1

    listed = await service.list_cards(session, sid, audience="seller", queue="all")
    assert [(c["id"], c["status"]) for c in listed["cards"]] == [(str(ids[0]), "expired")]
    open_only = await service.list_cards(session, sid, audience="seller", status="sent")
    assert open_only["cards"] == []
    history = await service.list_cards(
        session, sid, audience="seller", status="expired", queue="all"
    )
    assert [c["id"] for c in history["cards"]] == [str(ids[0])]
    detail = await service.card_detail(session, sid, ids[0], audience="seller")
    assert detail["status"] == "expired" and detail["product_queue"] is None
    assert [j["event"] for j in detail["journey"]] == ["proposed", "expired"]
    by_code = await service.card_by_code(session, sid, detail["code"], audience="seller")
    assert by_code["status"] == "expired"


async def test_an_expired_card_no_longer_locks_its_product_or_counts_as_a_duplicate(session, shop):
    seeded, ids = shop
    sid = seeded.shop_id
    await service.publish(session, sid, [ids[0]], now=NOW)
    card = await store.card_payload(session, sid, ids[0])
    assert set(await store.locked_products(session, sid, NOW + WEEK)) == {"1001"}
    twin = await store.find_open_duplicate(session, sid, card)
    assert twin is not None and twin.id == ids[0]
    await service.expire_old(session, sid, now=NOW + WEEK)
    await session.commit()
    assert await store.locked_products(session, sid, NOW + WEEK) == {}
    assert await store.find_open_duplicate(session, sid, card) is None
    index = await refs.load_index(session, sid, audience="seller")
    assert index.all_for_product("1001") == []


async def test_the_next_card_of_the_product_moves_up(session, shop):
    sid, ids = await _expired_head(session, shop)
    assert await _queue(session, ids) == [None, 1, 2]
    top = await service.list_cards(session, sid, audience="seller")
    waiting = [c["id"] for c in top["cards"] if c["status"] == "sent"]
    assert waiting == [str(ids[1])]
    # the whole shop's re-queue agrees
    assert await service.requeue(session, sid, now=NOW + WEEK) == 0


async def test_an_expired_card_takes_no_answer_and_a_refresh_does_not_bring_it_back(session, shop):
    seeded, ids = shop
    sid, user = seeded.shop_id, seeded.user.id
    await service.publish(session, sid, [ids[0]], now=NOW)
    await service.expire_old(session, sid, now=NOW + WEEK)
    await session.commit()
    later = NOW + WEEK + timedelta(hours=1)
    for decision in ("approve", "request_change", "dismiss"):
        with pytest.raises(ProposalError) as refused:
            await service.decide(session, sid, ids[0], decision=decision, user_id=user, now=later)
        assert refused.value.status == 409, decision
    with pytest.raises(ProposalError) as adjusted:
        await service.recompute(session, sid, ids[0], {"discount_pct": 10}, now=later)
    assert adjusted.value.status == 409
    with pytest.raises(ProposalError) as planned:
        await plans.add_card(
            session, sid, ids[0], actor=manual.Actor(kind="seller", id=user), now=later
        )
    assert planned.value.status == 409
    await stale.mark_stale_for(session, sid, shop_wide=True, product_ids=["1001"], now=later)
    await stale.rerun_stale(session, sid, now=later, resend=True)
    rows = (await session.scalars(select(ShopProposal).where(ShopProposal.shop_id == sid))).all()
    assert not [p for p in rows if p.supersedes_id == ids[0]]
    detail = await service.card_detail(session, sid, ids[0], audience="seller")
    assert detail["status"] == "expired"


@pytest.mark.parametrize("status", ["draft", "changes_requested", "approved", "planned"])
async def test_only_a_card_waiting_for_approval_expires(session, shop, status):
    seeded, ids = shop
    sid = seeded.shop_id
    if status != "draft":
        await service.publish(session, sid, [ids[0]], now=NOW)
        proposal = await session.get(ShopProposal, ids[0])
        proposal.status = status
    await session.commit()
    assert await service.expire_old(session, sid, now=NOW + timedelta(days=30)) == 0
    assert (await session.get(ShopProposal, ids[0])).status == status


async def test_a_card_ops_took_off_stays_hidden_from_the_seller(session, shop):
    seeded, ids = shop
    sid = seeded.shop_id
    await service.publish(session, sid, [ids[0]], now=NOW)
    await service.withdraw(session, sid, ids[0], now=NOW)
    await session.commit()
    listed = await service.list_cards(session, sid, audience="seller", queue="all")
    assert listed["cards"] == []
    with pytest.raises(ProposalError):
        await service.card_detail(session, sid, ids[0], audience="seller")
    ops = await service.list_cards(session, sid, audience="ops", queue="all")
    assert {c["id"]: c["status"] for c in ops["cards"]}[str(ids[0])] == "withdrawn"
