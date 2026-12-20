"""The chain's signals step (the reco refresh) re-versions a card only when its inputs changed.

Root cause of the churn (t1-r2-chain, signals finding): a KOL card's versions pitch OTHER products
(``kol_cards.product_alternatives``), each stamped with the fingerprint of its own product
(``cards.build_card`` -> ``freshness.stamp(env, cand.items, now)``), but the stamp did not record
which products, and ``freshness.card_stale_reason`` checked every version against the CARD's
scope. A version on another product never matched, so every refresh flagged the card
``inputs_changed`` and wrote a new version. Real refresh path, synthetic reco shop (SQLite).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select

from juli_backend.models.shop_proposals import ShopProposal
from juli_backend.services import shopee_reco_refresh
from juli_backend.services.shopee_recommendations import daily_generation, freshness
from juli_backend.workers import shop_chain
from tests.support.shopee_reco import AS_OF, seed_reco_shop
from tests.unit.test_r2_shop_chain import _SessionFactory

NOW = datetime(AS_OF.year, AS_OF.month, AS_OF.day, 3, 0, tzinfo=UTC) + timedelta(days=1)


@pytest.fixture(autouse=True)
def band_off(monkeypatch):
    monkeypatch.setattr("juli_backend.services.forecast.triggers.clears_band", lambda *a: True)


async def _cards(session, shop_id) -> list[tuple[str, str]]:
    rows = await session.execute(
        select(ShopProposal.code, ShopProposal.status)
        .where(ShopProposal.shop_id == shop_id)
        .order_by(ShopProposal.code, ShopProposal.status)
    )
    return [(code, status) for code, status in rows.all()]


async def _generated(session) -> Any:
    seeded = await seed_reco_shop(session)
    await session.commit()
    await daily_generation.run_one(
        _SessionFactory(session), seeded.shop_id, "test", now=NOW.replace(tzinfo=None)
    )
    return seeded


async def _signals(session, shop_id) -> None:
    ctx = shop_chain.new_context(shop_id, "shopee", mode=shop_chain.MODE_CATCHUP)
    await shop_chain.run_step("signals", _SessionFactory(session), ctx, now=NOW)


async def test_the_fixture_has_a_card_whose_versions_are_other_products(session):
    """Guard: the shop really has the case (a version on a product outside the card's scope)."""
    from juli_backend.services.shopee_recommendations import store

    seeded = await _generated(session)
    found = []
    for _, card in await store.list_cards(session, seeded.shop_id):
        scope = set((card.get("scope") or {}).get("product_ids") or [])
        stamped = {
            (v.get("freshness") or {}).get("inputs_fingerprint") for v in card["versions"] or []
        }
        if len(stamped) > 1 and scope:
            found.append(card["change_kind"])
    assert len(found) >= 1, "no multi-product card: the test would prove nothing"


async def test_the_signals_step_run_three_times_on_the_same_inputs_adds_no_version(session):
    seeded = await _generated(session)
    after_generation = await _cards(session, seeded.shop_id)
    seen = []
    for _ in range(3):
        await _signals(session, seeded.shop_id)
        seen.append(await _cards(session, seeded.shop_id))
    assert seen == [after_generation] * 3
    assert not [status for _, status in seen[-1] if status == "superseded"]


async def test_a_refresh_on_unchanged_inputs_flags_no_card(session):
    seeded = await _generated(session)
    factory = _SessionFactory(session)
    first = await shopee_reco_refresh.refresh_one(factory, seeded.shop_id, "t", now=NOW)
    second = await shopee_reco_refresh.refresh_one(factory, seeded.shop_id, "t", now=NOW)
    assert (first["flagged"], first["stale"], first["revised"]) == (0, 0, 0)
    assert (second["flagged"], second["stale"], second["revised"]) == (0, 0, 0)


async def test_a_real_input_change_makes_exactly_one_new_version(session):
    from juli_backend.models.run_changes import ShopRule

    seeded = await _generated(session)
    factory = _SessionFactory(session)
    await shopee_reco_refresh.refresh_one(factory, seeded.shop_id, "t", now=NOW)
    before = await session.scalar(
        select(func.count()).select_from(ShopProposal).where(ShopProposal.shop_id == seeded.shop_id)
    )
    cost = await session.scalar(
        select(ShopRule).where(
            ShopRule.shop_id == seeded.shop_id,
            ShopRule.rule_key == "sku_cost",
            ShopRule.scope_ref == "G1",
        )
    )
    cost.value = 31_000  # the seller corrects one cost
    await session.commit()
    changed = await shopee_reco_refresh.refresh_one(factory, seeded.shop_id, "t", now=NOW)
    assert changed["stale"] >= 1
    assert changed["revised"] + changed["replaced"] + changed["dropped"] == changed["stale"]
    after = await session.scalar(
        select(func.count()).select_from(ShopProposal).where(ShopProposal.shop_id == seeded.shop_id)
    )
    assert after == before + changed["revised"] + changed["replaced"]  # one new version each
    again = await shopee_reco_refresh.refresh_one(factory, seeded.shop_id, "t", now=NOW)
    assert (again["flagged"], again["stale"]) == (0, 0)
    assert (
        await session.scalar(
            select(func.count())
            .select_from(ShopProposal)
            .where(ShopProposal.shop_id == seeded.shop_id)
        )
        == after
    )


async def test_a_card_stored_before_the_fix_is_not_flagged_on_unchanged_inputs(session):
    """Cards already stored in production carry version stamps without their products: such a
    version is current when its fingerprint is the one of a product the card pitches (its own
    scope or its product alternatives), so the fix does not re-version them once on deploy."""
    from juli_backend.services.shopee_recommendations import store
    from juli_backend.services.shopee_recommendations.loader import load_env

    seeded = await _generated(session)
    env = await load_env(session, seeded.shop_id, now=NOW.replace(tzinfo=None))
    checked = 0
    for _, card in await store.list_cards(session, seeded.shop_id):
        for block in [card.get("freshness") or {}] + [
            v.get("freshness") or {} for v in card.get("versions") or []
        ]:
            block.pop("items", None)  # the stamp as written before the fix
        assert freshness.card_stale_reason(card, env) is None, card["change_kind"]
        checked += 1
    assert checked >= 1
