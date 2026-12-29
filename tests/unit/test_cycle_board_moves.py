"""cycle.py is the one writer of shop_proposals (w5-r5 t1, CL-T5-single-writers, D708).

The Shopee board, the planned-changes import and the measurement used to set proposal columns
themselves; each move is now one ``shop_proposals.cycle`` function. These tests pin, per move,
exactly the columns the old inline code wrote (and that it wrote nothing else), so the move
changed no behaviour. The callers' own end-to-end tests (plan math, board sync, expiry, import,
measurement) are the pins on the call sites. SQLite substrate, synthetic fixtures only.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select

from juli_backend.models.shop_proposals import (
    STATUS_APPROVED,
    STATUS_DRAFT,
    STATUS_EXECUTED,
    STATUS_MEASURED,
    STATUS_PLANNED,
    STATUS_SENT,
    ShopProposal,
    ShopProposalApproval,
)
from juli_backend.services.shop_proposals import cycle
from tests.support.builders import make_tenant

NOW = datetime(2026, 12, 1, 3, 0)
LATER = NOW + timedelta(hours=2)
FIELDS = {
    "kind": "title",
    "subject_type": "item",
    "item_id": "1001",
    "subject_label": "Synthetic item",
    "change_before": {"title": "Old"},
    "change_after": {"title": "New"},
    "reason": "Synthetic reason.",
}
COLUMNS = (
    "status",
    "lever_plan_id",
    "planned_start",
    "sent_at",
    "updated_at",
    "code",
)


def _state(p: ShopProposal) -> dict[str, object]:
    return {c: getattr(p, c) for c in COLUMNS}


async def _card(session, *, status: str = STATUS_SENT) -> ShopProposal:
    _, shop = await make_tenant(session)
    p = cycle.add_card_draft(
        session,
        proposal_id=uuid.uuid4(),
        shop_id=shop.id,
        platform="shopee",
        cycle="2026-12 Đợt 1",
        fields=FIELDS,
        supersedes_id=None,
        code="C-1",
        product_queue=None,
        staff_id=None,
        now=NOW,
    )
    await session.flush()
    p.status = status
    return p


async def test_add_card_draft_writes_the_boards_draft_row(session):
    p = await _card(session, status=STATUS_DRAFT)
    row = await session.get(ShopProposal, p.id)
    assert row is not None
    assert (row.status, row.revision, row.platform, row.code) == (STATUS_DRAFT, 1, "shopee", "C-1")
    assert (row.kind, row.item_id, row.created_at, row.updated_at) == ("title", "1001", NOW, NOW)
    shop_wide = cycle.add_card_draft(
        session,
        proposal_id=uuid.uuid4(),
        shop_id=p.shop_id,
        platform="shopee",
        cycle="c",
        fields={**FIELDS, "subject_type": "shop"},
        supersedes_id=p.id,
        code="C-2",
        product_queue=3,
        staff_id=None,
        now=NOW,
    )
    assert shop_wide.item_id is None and shop_wide.supersedes_id == p.id
    assert shop_wide.product_queue == 3


async def test_plan_moves_write_exactly_what_the_plan_code_wrote(session):
    p = await _card(session)
    plan_id = uuid.uuid4()
    before = _state(p)
    await cycle.plan_add(session, p, plan_id=plan_id, now=LATER)
    assert _state(p) == {
        **before,
        "status": STATUS_PLANNED,
        "lever_plan_id": plan_id,
        "updated_at": LATER,
    }
    await cycle.plan_remove(session, p, prior_status=STATUS_SENT, now=LATER)
    assert _state(p) == {**before, "lever_plan_id": None, "updated_at": LATER}


async def test_plan_detach_restores_only_when_asked_and_never_stamps_updated_at(session):
    p = await _card(session)
    await cycle.plan_add(session, p, plan_id=uuid.uuid4(), now=NOW)
    await cycle.plan_detach(session, p, prior_status=None)  # the board reset keeps the status
    assert (p.status, p.lever_plan_id, p.updated_at) == (STATUS_PLANNED, None, NOW)
    await cycle.plan_attach_executed(session, p, plan_id=uuid.uuid4())
    await cycle.plan_detach(session, p, prior_status=STATUS_SENT)
    assert (p.status, p.lever_plan_id, p.updated_at) == (STATUS_SENT, None, NOW)


async def test_plan_attach_executed_files_the_card_without_moving_it(session):
    p = await _card(session, status=STATUS_EXECUTED)
    before = _state(p)
    plan_id = uuid.uuid4()
    await cycle.plan_attach_executed(session, p, plan_id=plan_id)
    assert _state(p) == {**before, "lever_plan_id": plan_id}


async def test_plan_approve_writes_the_approval_and_the_status_of_a_planned_card(session):
    """A planned card: the approval row and ``approved`` with the plan and its day. ETL-R5 t2
    closed GAP-plan-approve-no-guard: any other status is now refused (409), see below."""
    p = await _card(session, status=STATUS_PLANNED)
    plan_id = uuid.uuid4()
    snapshot = {"plan_code": "P-1"}
    approval = await cycle.plan_approve(
        session,
        p,
        plan_id=plan_id,
        planned_start=date(2026, 12, 5),
        channel="document",
        decided_by_user_id=None,
        recorded_by_staff_id=uuid.uuid4(),
        evidence_ref="plan:P-1",
        proposal_snapshot=snapshot,
        note=None,
        now=LATER,
    )
    assert (p.status, p.lever_plan_id, p.planned_start, p.updated_at) == (
        STATUS_APPROVED,
        plan_id,
        date(2026, 12, 5),
        LATER,
    )
    [row] = (await session.scalars(select(ShopProposalApproval))).all()
    assert row is approval
    assert (row.decision, row.channel, row.evidence_ref) == (
        STATUS_APPROVED,
        "document",
        "plan:P-1",
    )
    assert (row.decided_at, row.created_at, row.proposal_snapshot) == (LATER, LATER, snapshot)
    measured = await _card(session, status=STATUS_MEASURED)
    with pytest.raises(cycle.ProposalError) as refused:
        await cycle.plan_approve(
            session,
            measured,
            plan_id=plan_id,
            planned_start=date(2026, 12, 5),
            channel="in_app",
            decided_by_user_id=uuid.uuid4(),
            recorded_by_staff_id=None,
            evidence_ref=None,
            proposal_snapshot={},
            note="n",
            now=LATER + timedelta(days=9),
        )
    assert refused.value.status == 409
    assert measured.status == STATUS_MEASURED
    assert len((await session.scalars(select(ShopProposalApproval))).all()) == 1


async def test_reopen_replan_and_the_import_start_write_their_columns_only(session):
    p = await _card(session, status="withdrawn")
    before = _state(p)
    await cycle.reopen_expired(session, p, now=LATER)
    assert _state(p) == {**before, "status": STATUS_SENT, "sent_at": LATER, "updated_at": LATER}
    before = _state(p)
    await cycle.replan(session, p, start=date(2026, 12, 9), now=NOW)
    assert _state(p) == {**before, "planned_start": date(2026, 12, 9), "updated_at": NOW}
    before = _state(p)
    await cycle.set_import_start(session, p, date(2026, 12, 10))
    await cycle.assign_code(session, p, "C-9")
    assert _state(p) == {**before, "planned_start": date(2026, 12, 10), "code": "C-9"}


async def test_measure_moves_only_an_executed_card(session):
    executed = await _card(session, status=STATUS_EXECUTED)
    approved = await _card(session, status=STATUS_APPROVED)
    await session.flush()
    ids = (executed.id, approved.id)
    for proposal_id in ids:
        await cycle.measure(session, proposal_id, now=LATER)
    session.expire_all()
    statuses = [(await session.get(ShopProposal, i)).status for i in ids]
    assert statuses == [STATUS_MEASURED, STATUS_APPROVED]
