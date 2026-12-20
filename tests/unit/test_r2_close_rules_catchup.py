"""R1 (owner 2026-12-20): the 02:00 catch-up runs the close rules of a shop that is no longer
active but still has open cards. Close rules only (no data rebuild); an active shop is unchanged.
Synthetic shops only (SQLite)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from juli_backend.models.models import Shop
from juli_backend.models.shop_proposals import ShopProposal
from juli_backend.services.shopee_recommendations import product_queue, service, store
from juli_backend.services.shopee_recommendations.cards import build_card
from juli_backend.services.shopee_recommendations.loader import load_env
from juli_backend.services.shopee_recommendations.model import Candidate
from juli_backend.services.tiktok_cards import jobs
from juli_backend.workers import shop_chain
from tests.support.shopee_reco import AS_OF, NOW, seed_reco_shop
from tests.unit import test_tiktok_cards_lifecycle as lc

# The lifecycle suite's helpers and fixtures, by attribute (no import suppressions).
_approved = lc._approved
APPROVED_AT = lc.APPROVED_AT
FakeReadBack = lc.FakeReadBack
_end_run = lc._end_run
_life = lc._life
_partial_active_run_index = lc._partial_active_run_index
product = lc.product
shop = lc.shop

NIGHT = datetime(2026, 12, 24, 4, 0, tzinfo=UTC)  # 14 days and 1 hour after the approval


class _Factory:
    def __init__(self, session):
        self.session = session

    def __call__(self):
        return self

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *exc):
        return False


async def _plan(session) -> dict[uuid.UUID, str]:
    return {s: mode for s, _, mode in await shop_chain.catchup_plan(session, now=NIGHT)}


async def _idle_approved(session, shop, product):
    """An approved card whose start-time job has run once and found nothing written."""
    card, run = await _approved(session, shop, product)
    await _end_run(session, run, "cancelled")
    await jobs.tick(
        session, shop.id, now=APPROVED_AT + timedelta(hours=1), read_back=FakeReadBack(False)
    )
    return card


async def _close_rules(session, shop_id, platform) -> None:
    await shop_chain.run_close_rules(_Factory(session), shop_id, platform, now=NIGHT)


# -- TikTok ----------------------------------------------------------------------------------


async def test_an_inactive_tiktok_shop_with_an_overdue_approved_card_is_closed(
    session, shop, product
):
    card = await _idle_approved(session, shop, product)
    shop.is_active = False
    await session.flush()
    assert (await _plan(session))[shop.id] == shop_chain.MODE_CLOSE_RULES
    await _close_rules(session, shop.id, "tiktok")
    await session.refresh(card)
    assert _life(card)["closed_reason"] == "overdue"


async def test_an_inactive_tiktok_shop_with_no_open_cards_is_not_touched(session, shop, product):
    await _idle_approved(session, shop, product)
    await _close_rules(session, shop.id, "tiktok")  # the card closes while the shop is active
    shop.is_active = False
    await session.flush()
    assert shop.id not in await _plan(session)
    empty = Shop(id=uuid.uuid4(), user_id=shop.user_id, shop_name="No cards", is_active=False)
    session.add(empty)
    await session.flush()
    assert empty.id not in await _plan(session)


async def test_an_active_shop_still_gets_the_full_catchup_chain(session, shop, product):
    await _approved(session, shop, product)
    assert (await _plan(session))[shop.id] == shop_chain.MODE_CATCHUP


# -- Shopee ----------------------------------------------------------------------------------


@pytest.fixture
async def shopee_card(session):
    seeded = await seed_reco_shop(session)
    await session.commit()
    env = await load_env(session, seeded.shop_id, as_of=AS_OF)
    cand = Candidate("product_discount", ("1001",), {"discount_pct": 15}, wiring_key="ctor")
    card = build_card(env, cand, now=NOW)
    assert card is not None
    card["rank"] = {"position": 1, "score": 2.0}
    cid = await store.save_card(session, seeded.shop_id, card, cycle="2026-10", position=1, now=NOW)
    await product_queue.requeue_products(session, seeded.shop_id, ["1001"], NOW)
    await service.publish(session, seeded.shop_id, [cid], now=NOW)
    await session.commit()
    return seeded.shop_id, cid


async def test_an_inactive_shopee_shop_with_an_expired_card_is_closed(session, shopee_card):
    shop_id, cid = shopee_card
    (await session.get(Shop, shop_id)).is_active = False
    await session.flush()
    assert (await _plan(session))[shop_id] == shop_chain.MODE_CLOSE_RULES
    await shop_chain.run_close_rules(
        _Factory(session), shop_id, "shopee", now=NOW.replace(tzinfo=UTC) + timedelta(days=8)
    )
    status = await session.scalar(select(ShopProposal.status).where(ShopProposal.id == cid))
    assert status == "withdrawn"


async def test_an_inactive_shopee_shop_with_no_open_cards_is_not_touched(session):
    seeded = await seed_reco_shop(session)
    (await session.get(Shop, seeded.shop_id)).is_active = False
    await session.flush()
    assert seeded.shop_id not in await _plan(session)


async def test_one_inactive_shops_failing_check_never_cancels_the_catchup(
    session, shop, product, monkeypatch
):
    """Verifier finding: the open-card check of one inactive shop raising must not stop the
    nightly plan; that shop is skipped (logged by type), every other shop is still planned."""
    await _idle_approved(session, shop, product)
    shop.is_active = False
    broken = Shop(id=uuid.uuid4(), user_id=shop.user_id, shop_name="Broken", is_active=False)
    active = Shop(id=uuid.uuid4(), user_id=shop.user_id, shop_name="Active", is_active=True)
    session.add_all([broken, active])
    await session.flush()
    real = shop_chain._has_open_cards

    async def flaky(session_, shop_id, platform):
        if shop_id == broken.id:
            raise RuntimeError("boom")
        return await real(session_, shop_id, platform)

    monkeypatch.setattr(shop_chain, "_has_open_cards", flaky)
    plan = await _plan(session)
    assert plan[shop.id] == shop_chain.MODE_CLOSE_RULES
    assert broken.id not in plan
    assert plan[active.id] == shop_chain.MODE_CATCHUP
