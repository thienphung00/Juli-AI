"""ETL-R5 Q272 after t1: every legacy write calls ``domains.decisions`` for the same move, and
the ``decision_cards`` row equals the legacy rows after each (``legacy_equals``).

Real board cards (``store.save_card``, the card's one call into decisions), moved through the
legacy one writers: ``cycle.py`` (every status and field move), ``store.set_meta`` (metadata),
the plans service (``plans.mirror`` -> ``decisions.writer.mirror_plan``). Also:

- GAP-plan-approve-no-guard: ``cycle.plan_approve`` approves a ``planned`` card only (the
  ``plan_approve`` transition); any other status is a 409 and writes nothing;
- GAP-approval-shop-id-pin: the approval row's ``shop_id`` is the proposal's shop on both
  approval paths (``record_approval`` and ``plan_approve``);
- the expired / reopened / revised card, ``measure``'s guard, and a plan's mirror.
Synthetic shop, no client data.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

import pytest
from sqlalchemy import func, select

from juli_backend.models.decision_cards import DecisionCard, DecisionPlan, DecisionPlanCard
from juli_backend.models.shop_proposals import ShopProposal, ShopProposalApproval
from juli_backend.models.shopee_plans import ShopRecoPlan, ShopRecoPlanCard
from juli_backend.services.shop_proposals import ProposalError, cycle
from juli_backend.services.shopee_recommendations import plans, store, versions
from juli_backend.services.shopee_recommendations.cards import build_card
from juli_backend.services.shopee_recommendations.loader import load_env
from juli_backend.services.shopee_recommendations.model import Candidate
from tests.domains.decisions.test_writer_mirror import legacy_equals
from tests.support.shopee_reco import AS_OF, seed_reco_shop

pytestmark = pytest.mark.anyio
NOW = datetime(2026, 10, 8, 3, 0)
LATER = datetime(2026, 10, 9, 3, 0)


async def _board(session, n: int = 1):
    """``n`` real board cards on one seeded shop (``store.save_card``)."""
    seeded = await seed_reco_shop(session)
    await session.commit()
    env = await load_env(session, seeded.shop_id, as_of=AS_OF)
    sid = seeded.shop_id
    ids = []
    for i in range(n):
        cand = Candidate("product_discount", ("1001",), {"discount_pct": 10 + i}, wiring_key="ctor")
        card = build_card(env, cand, now=NOW)
        assert card is not None
        card["versions"] = versions.build_versions(env, cand, card, now=NOW)
        card["rank"] = {
            "position": i + 1,
            "score": 1.0,
            "detail": {},
            "mode": "x",
            "explore": False,
        }
        ids.append(
            await store.save_card(session, sid, card, cycle="2026-10", position=i + 1, now=NOW)
        )
    await session.flush()
    return sid, ids


async def _p(session, cid) -> ShopProposal:
    p = await session.get(ShopProposal, cid)
    assert p is not None
    return p


async def _approve(session, p, decision="approved"):
    return await cycle.record_approval(
        session,
        p,
        decision=decision,
        channel="document",
        decided_at=NOW,
        now=NOW,
        recorded_by_staff_id=uuid.uuid4(),
        evidence_ref="synthetic",
    )


async def _plan(session, sid) -> ShopRecoPlan:
    plan = ShopRecoPlan(id=uuid.uuid4(), shop_id=sid, status="draft", product_windows={},
                        created_by={}, created_at=NOW, updated_at=NOW)  # fmt: skip
    session.add(plan)
    await session.flush()
    return plan


async def test_save_card_writes_the_card_row_equal_to_its_legacy_rows(session):
    sid, (cid,) = await _board(session)
    await legacy_equals(session, sid, cid)
    row = await session.get(DecisionCard, cid)
    assert row is not None
    assert (row.origin, row.metric, row.key_enforced) == ("engine", "ctor", False)


async def test_a_card_life_through_the_legacy_writers_keeps_the_rows_equal(session):
    sid, (cid,) = await _board(session)
    p = await _p(session, cid)
    plan = await _plan(session, sid)
    await cycle.send(session, p, now=NOW)
    await legacy_equals(session, sid, cid)
    await cycle.plan_add(session, p, plan_id=plan.id, now=NOW)
    await legacy_equals(session, sid, cid)
    await cycle.plan_remove(session, p, prior_status="sent", now=NOW)
    await legacy_equals(session, sid, cid)
    await _approve(session, p)
    await legacy_equals(session, sid, cid)
    await cycle.set_import_start(session, p, date(2026, 10, 12))
    await cycle.replan(session, p, start=date(2026, 10, 14), now=LATER)
    await legacy_equals(session, sid, cid)
    await cycle.record_execution(
        session, p, executed_at=NOW, executor_role="juli_operator", channel="ops", now=LATER,
        recorded_by_staff_id=uuid.uuid4(), evidence_ref="synthetic",
    )  # fmt: skip
    await legacy_equals(session, sid, cid)
    await cycle.plan_attach_executed(session, p, plan_id=plan.id)
    await legacy_equals(session, sid, cid)
    await cycle.measure(session, cid, now=LATER)
    await session.refresh(p)
    await legacy_equals(session, sid, cid)
    row = await session.get(DecisionCard, cid)
    assert row is not None
    await session.refresh(row)
    assert (p.status, row.status) == ("measured", "measured")


async def test_measure_leaves_a_card_that_is_not_executed(session):
    sid, (cid,) = await _board(session)
    await cycle.measure(session, cid, now=LATER)
    row = await session.get(DecisionCard, cid)
    assert row is not None
    await session.refresh(row)
    assert row.status == "draft"


async def test_withdraw_expire_reopen_and_reset_keep_the_rows_equal(session):
    sid, (a, b) = await _board(session, 2)
    p = await _p(session, a)
    await cycle.send(session, p, now=NOW)
    await cycle.withdraw(session, p, now=NOW)
    await store.set_meta(session, sid, a, {"withdrawn": {"reason_code": "expired"}})
    await legacy_equals(session, sid, a)
    row = await session.get(DecisionCard, a)
    assert row is not None and row.withdrawn_reason == "expired"
    await cycle.reopen_expired(session, p, now=LATER)
    await legacy_equals(session, sid, a)
    q = await _p(session, b)
    plan = await _plan(session, sid)
    await cycle.send(session, q, now=NOW)
    await cycle.plan_add(session, q, plan_id=plan.id, now=NOW)
    await cycle.plan_detach(session, q, prior_status=None)  # the owner's board reset
    await cycle.withdraw(session, q, now=LATER, reason=cycle.REASON_RESET)
    await legacy_equals(session, sid, b)


async def test_a_request_change_then_reject_and_a_revision_keep_the_rows_equal(session):
    sid, (a, b) = await _board(session, 2)
    p = await _p(session, a)
    await cycle.send(session, p, now=NOW)
    await _approve(session, p, "changes_requested")
    await legacy_equals(session, sid, a)
    # today's reject also takes a card sent back for changes (service.reject's from_states)
    await cycle.record_approval(
        session, p, decision="rejected", channel="document", decided_at=NOW, now=NOW,
        recorded_by_staff_id=uuid.uuid4(), evidence_ref="synthetic",
        from_states=frozenset({"sent", "changes_requested"}),
    )  # fmt: skip
    await legacy_equals(session, sid, a)
    q = await _p(session, b)
    await cycle.send(session, q, now=NOW)
    draft = cycle.ProposalDraft(
        cycle=q.cycle, kind=q.kind, subject_type=q.subject_type, item_id=q.item_id,
        subject_label=q.subject_label, change_after=dict(q.change_after), reason="revised",
    )  # fmt: skip
    successor = await cycle.revise(session, q, draft, staff_id=None, now=LATER)
    await legacy_equals(session, sid, b)
    made = await session.get(DecisionCard, successor.id)
    assert made is not None and (made.status, made.origin, made.revision) == ("draft", "manual", 2)


async def test_a_plan_approves_only_a_planned_card(session):
    """GAP-plan-approve-no-guard, closed: a card that is not ``planned`` is refused (409) and
    nothing is written; a planned one is approved with the plan and its day."""
    sid, (cid,) = await _board(session)
    p = await _p(session, cid)
    plan = await _plan(session, sid)
    await cycle.send(session, p, now=NOW)

    async def approve():
        return await cycle.plan_approve(
            session, p, plan_id=plan.id, planned_start=date(2026, 10, 12), channel="document",
            decided_by_user_id=None, recorded_by_staff_id=uuid.uuid4(), evidence_ref="plan:x",
            proposal_snapshot={}, note=None, now=LATER,
        )  # fmt: skip

    with pytest.raises(ProposalError) as exc:
        await approve()
    assert exc.value.status == 409
    n = select(func.count()).select_from(ShopProposalApproval)
    assert await session.scalar(n.where(ShopProposalApproval.proposal_id == cid)) == 0
    assert p.status == "sent"
    await legacy_equals(session, sid, cid)
    await cycle.plan_add(session, p, plan_id=plan.id, now=NOW)
    approval = await approve()
    await legacy_equals(session, sid, cid)
    assert (p.status, p.lever_plan_id, p.planned_start) == ("approved", plan.id, date(2026, 10, 12))
    assert approval.shop_id == p.shop_id == sid  # GAP-approval-shop-id-pin, plan path


async def test_the_approval_row_is_pinned_to_the_proposals_shop(session):
    """GAP-approval-shop-id-pin, the client's decision path."""
    sid, (cid,) = await _board(session)
    p = await _p(session, cid)
    await cycle.send(session, p, now=NOW)
    approval = await _approve(session, p)
    stored = await session.get(ShopProposalApproval, approval.id)
    assert stored is not None and stored.shop_id == p.shop_id == sid
    assert stored.proposal_id == cid


async def test_a_move_the_table_does_not_name_is_refused_with_409(session):
    sid, (cid,) = await _board(session)
    p = await _p(session, cid)
    with pytest.raises(ProposalError):  # draft cannot join a plan
        await cycle.plan_add(session, p, plan_id=(await _plan(session, sid)).id, now=NOW)
    assert p.status == "draft"
    await legacy_equals(session, sid, cid)


async def test_the_plans_service_mirrors_a_plan_and_its_cards(session):
    sid, (cid,) = await _board(session)
    plan = await _plan(session, sid)
    card = ShopRecoPlanCard(id=uuid.uuid4(), shop_id=sid, plan_id=plan.id, proposal_id=cid,
                            chosen_version=1, inputs={}, prior_status="sent", position=1,
                            added_by={}, added_at=NOW)  # fmt: skip
    session.add(card)
    await plans.mirror(session, plan)
    row = await session.get(DecisionPlan, plan.id)
    pc = await session.get(DecisionPlanCard, card.id)
    assert row is not None and pc is not None
    assert (row.status, pc.card_id, pc.prior_status, pc.removed_at) == ("draft", cid, "sent", None)
    plan.status, plan.code, card.removed_at = "confirmed", "KH-9", LATER
    await plans.mirror(session, plan)
    await session.refresh(row)
    await session.refresh(pc)
    assert (row.status, row.code, pc.removed_at) == ("confirmed", "KH-9", LATER)


async def test_a_move_the_table_refuses_leaves_the_legacy_row_as_it_was(session):
    """The table is asked before ``_move``: a caller that widens ``from_states`` past the table
    gets a 409 and the legacy row (in memory too) keeps its status and stamps."""
    sid, (cid,) = await _board(session)
    p = await _p(session, cid)
    before = (p.status, p.updated_at, p.sent_at)
    with pytest.raises(ProposalError) as refused:
        await cycle.record_approval(
            session, p, decision="approved", channel="document", decided_at=NOW, now=LATER,
            recorded_by_staff_id=uuid.uuid4(), evidence_ref="synthetic",
            from_states=frozenset({"draft"}),
        )  # fmt: skip
    assert refused.value.status == 409
    # the 409 body's message (``refused``) keeps the API's wording, not the transition table's
    assert (refused.value.code, refused.value.detail) == (
        "proposal_bad_state",
        "cannot move a draft proposal to approved",
    )
    assert (p.status, p.updated_at, p.sent_at) == before == ("draft", NOW, None)
    n = select(func.count()).select_from(ShopProposalApproval)
    assert await session.scalar(n.where(ShopProposalApproval.proposal_id == cid)) == 0
    await legacy_equals(session, sid, cid)
