"""D738: a plan move the transition table refuses answers 409 ``proposal_bad_state`` with one
seller-readable message (the demo plan screen shows it), never the table's token text.

The five plan moves (``plan_approve``, ``plan_add``, ``plan_remove``, ``plan_detach``,
``reopen_expired``) from a ``draft`` card: none of them names ``draft`` as a source. Each refusal
writes nothing (the card stays ``draft``). Synthetic shop, no client data.
"""

from __future__ import annotations

import uuid
from datetime import date

import pytest

from juli_backend.services.shop_proposals import ProposalError, cycle
from tests.domains.decisions.test_legacy_hooks import NOW, _board, _p

pytestmark = pytest.mark.anyio
WANT = ("proposal_bad_state", "Kế hoạch đã thay đổi, vui lòng tải lại trang.")


async def _refused(session, move) -> tuple[ProposalError, str]:
    """The move's refusal and the card's status after it (``pytest.raises`` here, asserted by
    each test)."""
    _sid, (cid,) = await _board(session)
    p = await _p(session, cid)
    with pytest.raises(ProposalError) as refused:
        await move(p)
    assert p.lever_plan_id is None
    return refused.value, p.status


def _seen(exc: ProposalError) -> tuple[int, str, str]:
    return exc.status, exc.code, exc.detail


WANT_409 = (409, *WANT)


async def test_plan_approve_of_a_draft_card_is_the_plan_changed_409(session):
    exc, status = await _refused(
        session,
        lambda p: cycle.plan_approve(
            session,
            p,
            plan_id=uuid.uuid4(),
            planned_start=date(2026, 10, 12),
            channel="document",
            decided_by_user_id=None,
            recorded_by_staff_id=uuid.uuid4(),
            evidence_ref="plan:x",
            proposal_snapshot={},
            note=None,
            now=NOW,
        ),
    )
    assert (_seen(exc), status) == (WANT_409, "draft")
    assert "->" not in str(exc)


async def test_plan_add_of_a_draft_card_is_the_plan_changed_409(session):
    exc, status = await _refused(
        session, lambda p: cycle.plan_add(session, p, plan_id=uuid.uuid4(), now=NOW)
    )
    assert (_seen(exc), status) == (WANT_409, "draft")
    assert "->" not in str(exc)


async def test_plan_remove_of_a_draft_card_is_the_plan_changed_409(session):
    exc, status = await _refused(
        session, lambda p: cycle.plan_remove(session, p, prior_status="sent", now=NOW)
    )
    assert (_seen(exc), status) == (WANT_409, "draft")
    assert "->" not in str(exc)


async def test_plan_detach_of_a_draft_card_is_the_plan_changed_409(session):
    exc, status = await _refused(
        session, lambda p: cycle.plan_detach(session, p, prior_status="sent")
    )
    assert (_seen(exc), status) == (WANT_409, "draft")
    assert "->" not in str(exc)


async def test_reopen_expired_of_a_draft_card_is_the_plan_changed_409(session):
    exc, status = await _refused(session, lambda p: cycle.reopen_expired(session, p, now=NOW))
    assert (_seen(exc), status) == (WANT_409, "draft")
    assert "->" not in str(exc)


def test_the_message_is_one_named_constant():
    assert cycle.PLAN_CHANGED_MESSAGE == WANT[1]
