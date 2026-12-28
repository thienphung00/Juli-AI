"""ETL-R5 GAP-decision-read-switch (Q278, answered A by S1): a shop reads ``decision_cards`` only
once its own backfill has completed with matching counts.

The switch is one stored row per shop (``decision_read_switches``, migration 169). Only
``backfill.backfill_shop`` writes it, and only after a run whose ``decision_cards`` per status
equal the shop's ``shop_proposals`` per status (and whose plans all have their rows). A dry
run, a failed run or a count mismatch leaves it unset; a second run changes nothing. Until it
is set every surface reads the legacy rows, even when the hooks have given every card its row.
The sample-shop reset removes it with the rows. Synthetic shop, no client data.
"""

from __future__ import annotations

import logging
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from juli_backend.domains.decisions import backfill, reader
from juli_backend.models.decision_cards import DecisionCard, DecisionPlan, DecisionReadSwitch
from juli_backend.models.shop_proposals import ShopProposal
from juli_backend.services.shopee_recommendations import card_source, service, store, versions
from juli_backend.services.shopee_recommendations.cards import build_card
from juli_backend.services.shopee_recommendations.loader import load_env
from juli_backend.services.shopee_recommendations.model import Candidate
from tests.domains.decisions.test_legacy_hooks import _board, _plan
from tests.domains.decisions.test_surface_parity import NOW, _read_all, _seed
from tests.support.shopee_reco import AS_OF

pytestmark = pytest.mark.anyio
LATER = NOW + timedelta(hours=1)


async def _switch(session, sid) -> DecisionReadSwitch | None:
    return await session.scalar(select(DecisionReadSwitch).where(DecisionReadSwitch.shop_id == sid))


async def _listed_ids(session, sid) -> set[str]:
    got = await service._list_cards(session, sid, audience="ops", queue="all", now=NOW)
    return {c["id"] for c in got["cards"]}


async def test_a_shop_whose_every_card_has_its_row_reads_legacy_until_its_backfill(session):
    sid, ids = await _board(session, 2)
    rows = await session.scalar(
        select(func.count()).select_from(DecisionCard).where(DecisionCard.shop_id == sid)
    )
    assert rows == len(ids) == 2  # the hooks gave every card its row
    assert await reader.mirrored(session, sid) is False
    assert (await card_source.source(session, sid)).decisions is False
    counts = await backfill.backfill_shop(session, sid, now=NOW)
    assert (counts.cards, counts.switched) == (0, True)
    assert await reader.mirrored(session, sid) is True
    assert (await card_source.source(session, sid)).decisions is True


async def test_a_card_saved_before_the_backfill_leaves_every_surface_on_the_older_cards(session):
    sid, old = await _seed(session)  # legacy rows only: the shop as it stands at deploy
    env = await load_env(session, sid, as_of=AS_OF)
    cand = Candidate("product_discount", ("1002",), {"discount_pct": 20}, wiring_key="aov")
    card = build_card(env, cand, now=NOW)
    assert card is not None
    card["versions"] = versions.build_versions(env, cand, card, now=NOW)
    card["rank"] = {"position": 9, "score": 0.1, "detail": {}, "mode": "x", "explore": False}
    # saved after the older cards (the deploy came first): no created_at tie with them
    new = await store.save_card(session, sid, card, cycle="2026-10", position=9, now=LATER)
    assert await session.get(DecisionCard, new) is not None  # the hook wrote the new card's row
    assert (await card_source.source(session, sid)).decisions is False
    listed = await _listed_ids(session, sid)
    older = listed - {str(new)}
    assert str(new) in listed and older <= {str(i) for i in old} and len(older) >= 3
    every = [*old, new]
    before = await _read_all(session, sid, every)  # every surface, on the legacy read
    counts = await backfill.backfill_shop(session, sid, now=NOW)
    assert (counts.cards, counts.switched) == (len(old), True)
    assert (await card_source.source(session, sid)).decisions is True
    assert await _read_all(session, sid, every) == before


async def test_a_count_mismatch_leaves_the_switch_unset(session):
    sid, (a, b) = await _board(session, 2)
    row = await session.get(DecisionCard, a)
    assert row is not None
    row.status = "sent"  # the card row drifted from its legacy row (draft)
    await session.flush()
    counts = await backfill.backfill_shop(session, sid, now=NOW)
    assert counts.switched is False
    assert await _switch(session, sid) is None
    assert (await card_source.source(session, sid)).decisions is False


async def test_a_plan_without_its_row_leaves_the_switch_unset(session, monkeypatch, caplog):
    """The cards match but a legacy plan has no ``decision_plans`` row (its mirror wrote
    nothing): the plan half of the count check refuses the switch and says why."""
    sid, (a, b) = await _board(session, 2)
    plan = await _plan(session, sid)

    async def writes_nothing(*_args, **_kwargs):
        return None

    monkeypatch.setattr(backfill.writer, "mirror_plan", writes_nothing)
    with caplog.at_level(logging.WARNING, logger=backfill.logger.name):
        counts = await backfill.backfill_shop(session, sid, now=NOW)
    assert (counts.plans, counts.switched) == (1, False)
    assert await session.get(DecisionPlan, plan.id) is None
    assert await _switch(session, sid) is None
    [record] = [r for r in caplog.records if r.getMessage() == "decisions_backfill_counts_differ"]
    assert (record.legacy, record.decision) == ({"draft": 2}, {"draft": 2})  # the cards match
    assert (record.plans, record.plan_rows) == (1, 0)


async def test_a_dry_run_never_sets_the_switch(session):
    sid, _ = await _board(session, 2)
    counts = await backfill.backfill_shop(session, sid, dry_run=True, now=NOW)
    assert counts.switched is False
    assert await _switch(session, sid) is None


async def test_a_failed_backfill_leaves_the_switch_unset(session):
    sid, (cid,) = await _board(session)
    p = await session.get(ShopProposal, cid)
    assert p is not None
    row = await session.get(DecisionCard, cid)
    assert row is not None
    await session.delete(row)  # a card the backfill must copy
    await session.flush()
    await store.set_meta(session, sid, cid, {"origin": "robot"})  # an origin Q274 refuses
    with pytest.raises(backfill.states.UnknownOrigin):
        await backfill.backfill_shop(session, sid, now=NOW)
    assert await _switch(session, sid) is None


async def test_a_second_backfill_changes_nothing_and_the_switch_stays(session):
    sid, ids = await _board(session, 2)
    first = await backfill.backfill_shop(session, sid, now=NOW)
    switch = await _switch(session, sid)
    assert switch is not None and first.switched is True
    stamp, by_status = switch.switched_at, dict(switch.by_status)
    assert (stamp, by_status, switch.cards) == (NOW, {"draft": 2}, 2)
    again = await backfill.backfill_shop(session, sid, now=NOW.replace(hour=9))
    assert (again.cards, again.plans, again.switched) == (0, 0, True)
    switch = await _switch(session, sid)
    assert switch is not None
    assert (switch.switched_at, dict(switch.by_status), switch.cards) == (stamp, by_status, 2)
    rows = await session.scalar(
        select(func.count()).select_from(DecisionCard).where(DecisionCard.shop_id == sid)
    )
    assert rows == len(ids)


def test_the_sample_shop_reset_clears_the_switch_with_the_rows():
    from juli_backend.services.sample_shop.reset import REVIEWER_TABLES

    tables = {"decision_cards", "decision_plans", "decision_plan_cards", "decision_read_switches"}
    assert {f"public.{t}" for t in tables} <= REVIEWER_TABLES
