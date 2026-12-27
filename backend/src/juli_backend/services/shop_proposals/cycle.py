"""The manual cycle's state machine (ADR-118): propose → approve → execute → verify.

Every function runs under the caller's shop scope (``with_shop_scope``): the four
tables are tenant-direct, so RLS keeps one shop's records out of another's. Nothing
here commits; the route commits after the audit row.

Status moves only forward:

- ``draft`` → ``sent`` (:func:`send`) or ``withdrawn``;
- ``sent`` → ``approved`` / ``rejected`` / ``changes_requested`` (:func:`record_approval`),
  ``withdrawn`` or ``superseded`` (:func:`revise`);
- ``changes_requested`` → ``superseded`` (:func:`revise`) or ``withdrawn``;
- ``approved`` → ``executed`` (:func:`record_execution`) or ``withdrawn``;
- ``executed`` → ``measured`` (:mod:`.measurement`, once a verdict is conclusive), or
  ``withdrawn`` by the owner's board reset only (``reason = "reset"``) while still measuring.

A sent proposal is never edited: :func:`revise` writes a new revision and supersedes the
old one, so every approval points at the exact text the client saw.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.domains.decisions import facade as decisions
from juli_backend.models.shop_proposals import (
    APPROVAL_CHANNELS,
    CHANNEL_IN_APP,
    DECISIONS,
    EXECUTION_CHANNELS,
    EXECUTOR_ROLES,
    KINDS,
    STATUS_APPROVED,
    STATUS_CHANGES_REQUESTED,
    STATUS_DRAFT,
    STATUS_EXECUTED,
    STATUS_MEASURED,
    STATUS_PLANNED,
    STATUS_REJECTED,
    STATUS_SENT,
    STATUS_SUPERSEDED,
    STATUS_WITHDRAWN,
    SUBJECT_ITEM,
    SUBJECT_TYPES,
    VERIFIED_HOW,
    ShopProposal,
    ShopProposalApproval,
    ShopProposalExecution,
    ShopProposalResult,
)
from juli_backend.repositories.shopee_analytics import PlatformItemsRepo

logger = logging.getLogger(__name__)

ERROR_NOT_FOUND = "proposal_not_found"
ERROR_BAD_STATE = "proposal_bad_state"
ERROR_INVALID = "proposal_invalid"
ERROR_UNKNOWN_ITEM = "proposal_unknown_item"

_WITHDRAWABLE = frozenset({STATUS_DRAFT, STATUS_SENT, STATUS_CHANGES_REQUESTED, STATUS_APPROVED})
#: The owner's "reset the board" (2026-11-16): the only reason that also takes a planned card or an
#: executed card whose measurement is still open off the board.
REASON_RESET = "reset"
_RESETTABLE = _WITHDRAWABLE | {STATUS_PLANNED, STATUS_EXECUTED}
_REVISABLE = frozenset({STATUS_SENT, STATUS_CHANGES_REQUESTED})


class ProposalError(Exception):
    """A refused cycle step; ``status`` is the HTTP status the route returns."""

    def __init__(self, code: str, status: int, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.status = status
        self.detail = detail


@dataclass(frozen=True)
class ProposalDraft:
    """What an operator writes; ``change_after`` and ``reason`` are seller-readable."""

    cycle: str
    kind: str
    subject_type: str
    subject_label: str
    change_after: dict[str, Any]
    reason: str
    item_id: str | None = None
    change_before: dict[str, Any] = field(default_factory=dict)
    planned_start: date | None = None
    lever_plan_id: uuid.UUID | None = None


#: the client's decision -> its ``domains.decisions`` transition
_DECISION_MOVE = {
    STATUS_APPROVED: "approve",
    STATUS_REJECTED: "reject",
    STATUS_CHANGES_REQUESTED: "request_change",
}


#: D738: the 409 message of a refused plan move (``plan_approve`` / ``plan_add`` / ``plan_remove``
#: / ``plan_detach`` / ``reopen_expired``); the demo plan screen shows it as is
PLAN_CHANGED_MESSAGE = "Kế hoạch đã thay đổi, vui lòng tải lại trang."


def _plan_refusal() -> ProposalError:
    """The 409 of a refused plan move (D738): the seller reloads; no transition token."""
    return ProposalError(ERROR_BAD_STATE, 409, PLAN_CHANGED_MESSAGE)


def _refusal(src: str, to: str) -> ProposalError:
    """The 409 of a refused move; its message is the API's (the route's ``refused`` body)."""
    return ProposalError(ERROR_BAD_STATE, 409, f"cannot move a {src} proposal to {to}")


def _check(name: str, src: str, to: str) -> None:
    """ETL-R5: the ``domains.decisions`` transition table is asked before ``_move`` touches the
    legacy row, so a move it refuses (409) leaves that row, in memory too, as it was. ``to`` is
    the legacy target status: the refusal reads as ``_move``'s."""
    try:
        decisions.states.target(name, src)
    except decisions.states.IllegalTransition as exc:
        raise _refusal(src, to) from exc


async def _decide(
    session: AsyncSession,
    proposal: ShopProposal,
    name: str,
    *,
    src: str,
    now: datetime | None,
    to: str | None = None,
    fields: Mapping[str, Any] | None = None,
) -> None:
    """ETL-R5: the ``domains.decisions`` move of this legacy move (its card row follows, D684
    rule 5). The transition table refuses a move it does not name: 409. Only the plan moves can
    be refused here (the others ask :func:`_check` first, with the same table), so the refusal is
    :func:`_plan_refusal`; the table's token goes to the log, never to the 409 body."""
    try:
        await decisions.writer.transition(
            session, proposal, name, src=src, now=now, to=to, fields=fields
        )
    except decisions.states.IllegalTransition as exc:
        logger.info(
            "proposal_move_refused",
            extra={"proposal_id": str(proposal.id), "transition": str(exc)},
        )
        raise _plan_refusal() from exc


def _check_draft(draft: ProposalDraft) -> None:
    if draft.kind not in KINDS:
        raise ProposalError(ERROR_INVALID, 422, f"kind must be one of {', '.join(KINDS)}")
    if draft.subject_type not in SUBJECT_TYPES:
        raise ProposalError(ERROR_INVALID, 422, "subject_type must be item, shop or campaign")
    if (draft.subject_type == SUBJECT_ITEM) != bool(draft.item_id):
        raise ProposalError(ERROR_INVALID, 422, "item_id is required for an item, and only then")
    if not draft.cycle.strip() or not draft.subject_label.strip() or not draft.reason.strip():
        raise ProposalError(ERROR_INVALID, 422, "cycle, subject_label and reason are required")
    if not draft.change_after:
        raise ProposalError(ERROR_INVALID, 422, "change_after is required")


async def _require_item(
    session: AsyncSession, shop_id: uuid.UUID, platform: str, item_id: str
) -> None:
    """An item proposal names an item the shop's own listing has: the export's ``platform_items``,
    or a TikTok shop's ``products`` (read through ``PlatformItemsRepo``)."""
    found = await PlatformItemsRepo(session).has_item(shop_id, item_id)
    if not found:
        raise ProposalError(ERROR_UNKNOWN_ITEM, 422, "item_id is not in the shop's items")


def _new(
    shop_id: uuid.UUID,
    platform: str,
    draft: ProposalDraft,
    *,
    staff_id: uuid.UUID | None,
    now: datetime,
    revision: int = 1,
    supersedes_id: uuid.UUID | None = None,
) -> ShopProposal:
    return ShopProposal(
        id=uuid.uuid4(),
        shop_id=shop_id,
        platform=platform,
        cycle=draft.cycle.strip(),
        kind=draft.kind,
        subject_type=draft.subject_type,
        item_id=draft.item_id,
        subject_label=draft.subject_label.strip(),
        change_before=draft.change_before,
        change_after=draft.change_after,
        reason=draft.reason.strip(),
        planned_start=draft.planned_start,
        status=STATUS_DRAFT,
        revision=revision,
        supersedes_id=supersedes_id,
        lever_plan_id=draft.lever_plan_id,
        proposed_by_staff_id=staff_id,
        created_at=now,
        updated_at=now,
    )


async def create(
    session: AsyncSession,
    shop_id: uuid.UUID,
    platform: str,
    draft: ProposalDraft,
    *,
    staff_id: uuid.UUID | None,
    now: datetime,
) -> ShopProposal:
    """A new ``draft`` proposal."""
    _check_draft(draft)
    if draft.item_id is not None:
        await _require_item(session, shop_id, platform, draft.item_id)
    proposal = _new(shop_id, platform, draft, staff_id=staff_id, now=now)
    session.add(proposal)
    await session.flush()
    await decisions.writer.mirror_new(session, proposal)
    await session.flush()
    return proposal


async def get(session: AsyncSession, shop_id: uuid.UUID, proposal_id: uuid.UUID) -> ShopProposal:
    proposal = await session.scalar(
        select(ShopProposal).where(ShopProposal.id == proposal_id, ShopProposal.shop_id == shop_id)
    )
    if proposal is None:
        raise ProposalError(ERROR_NOT_FOUND, 404)
    return proposal


def _move(proposal: ShopProposal, allowed: frozenset[str], to: str, now: datetime) -> None:
    if proposal.status not in allowed:
        raise _refusal(proposal.status, to)
    proposal.status = to
    proposal.updated_at = now


async def send(session: AsyncSession, proposal: ShopProposal, *, now: datetime) -> ShopProposal:
    """``draft`` → ``sent``: from here the text is frozen."""
    src = proposal.status
    _check("send", src, STATUS_SENT)
    _move(proposal, frozenset({STATUS_DRAFT}), STATUS_SENT, now)
    proposal.sent_at = now
    await _decide(session, proposal, "send", src=src, now=now)
    await session.flush()
    return proposal


async def withdraw(
    session: AsyncSession, proposal: ShopProposal, *, now: datetime, reason: str | None = None
) -> ShopProposal:
    """An open proposal closes as ``withdrawn``; only ``reason = "reset"`` takes a planned or an
    executed one too (the caller checks the executed one's measurement is still open)."""
    src = proposal.status
    name = "reset" if reason == REASON_RESET else "withdraw"
    _check(name, src, STATUS_WITHDRAWN)
    _move(proposal, _RESETTABLE if reason == REASON_RESET else _WITHDRAWABLE, STATUS_WITHDRAWN, now)
    await _decide(session, proposal, name, src=src, now=now)
    await session.flush()
    return proposal


async def revise(
    session: AsyncSession,
    proposal: ShopProposal,
    draft: ProposalDraft,
    *,
    staff_id: uuid.UUID | None,
    now: datetime,
) -> ShopProposal:
    """A sent (or sent-back) proposal changes: the old one is superseded, a new draft starts."""
    _check_draft(draft)
    if draft.item_id is not None:
        await _require_item(session, proposal.shop_id, proposal.platform, draft.item_id)
    src = proposal.status
    _check("revise", src, STATUS_SUPERSEDED)
    _move(proposal, _REVISABLE, STATUS_SUPERSEDED, now)
    await _decide(session, proposal, "revise", src=src, now=now)
    successor = _new(
        proposal.shop_id,
        proposal.platform,
        draft,
        staff_id=staff_id,
        now=now,
        revision=proposal.revision + 1,
        supersedes_id=proposal.id,
    )
    session.add(successor)
    await session.flush()
    await decisions.writer.mirror_new(session, successor)
    await session.flush()
    return successor


def snapshot(proposal: ShopProposal) -> dict[str, Any]:
    """The text the client decides on, stored verbatim with the decision."""
    return {
        "id": str(proposal.id),
        "revision": proposal.revision,
        "cycle": proposal.cycle,
        "kind": proposal.kind,
        "subject_type": proposal.subject_type,
        "item_id": proposal.item_id,
        "subject_label": proposal.subject_label,
        "change_before": proposal.change_before,
        "change_after": proposal.change_after,
        "reason": proposal.reason,
        "planned_start": proposal.planned_start.isoformat() if proposal.planned_start else None,
    }


async def record_approval(
    session: AsyncSession,
    proposal: ShopProposal,
    *,
    decision: str,
    channel: str,
    decided_at: datetime,
    now: datetime,
    decided_by_user_id: uuid.UUID | None = None,
    recorded_by_staff_id: uuid.UUID | None = None,
    evidence_ref: str | None = None,
    note: str | None = None,
    snapshot_extra: dict[str, Any] | None = None,
    from_states: frozenset[str] = frozenset({STATUS_SENT}),
) -> ShopProposalApproval:
    """The client's decision on a ``sent`` proposal (``from_states`` widens that).

    In the app the client's own user id decides; from an email or a document an operator
    records it and names where the evidence is kept (``evidence_ref``, a pointer, never
    the content).
    """
    if decision not in DECISIONS or channel not in APPROVAL_CHANNELS:
        raise ProposalError(ERROR_INVALID, 422, "unknown decision or channel")
    if channel == CHANNEL_IN_APP and decided_by_user_id is None:
        raise ProposalError(ERROR_INVALID, 422, "an in-app decision needs the client's user")
    if channel != CHANNEL_IN_APP and (
        recorded_by_staff_id is None or not (evidence_ref or "").strip()
    ):
        raise ProposalError(ERROR_INVALID, 422, "a recorded decision needs evidence_ref")
    if decided_at > now:
        raise ProposalError(ERROR_INVALID, 422, "decided_at is in the future")
    src = proposal.status
    _check(_DECISION_MOVE[decision], src, decision)
    _move(proposal, from_states, decision, now)
    await _decide(session, proposal, _DECISION_MOVE[decision], src=src, now=now)
    approval = ShopProposalApproval(
        id=uuid.uuid4(),
        shop_id=proposal.shop_id,
        proposal_id=proposal.id,
        decision=decision,
        channel=channel,
        decided_by_user_id=decided_by_user_id,
        recorded_by_staff_id=recorded_by_staff_id,
        evidence_ref=(evidence_ref or "").strip() or None,
        proposal_snapshot={**snapshot(proposal), **(snapshot_extra or {})},
        note=note,
        decided_at=decided_at,
        created_at=now,
    )
    session.add(approval)
    await session.flush()
    return approval


async def record_execution(
    session: AsyncSession,
    proposal: ShopProposal,
    *,
    executed_at: datetime,
    executor_role: str,
    channel: str,
    now: datetime,
    executed_by_user_id: uuid.UUID | None = None,
    recorded_by_staff_id: uuid.UUID | None = None,
    recorded_by_user_id: uuid.UUID | None = None,
    evidence_ref: str | None = None,
) -> ShopProposalExecution:
    """The change was made on the shop (by hand today): ``approved`` → ``executed``."""
    if executor_role not in EXECUTOR_ROLES or channel not in EXECUTION_CHANNELS:
        raise ProposalError(ERROR_INVALID, 422, "unknown executor_role or channel")
    if recorded_by_staff_id is None and recorded_by_user_id is None:
        raise ProposalError(ERROR_INVALID, 422, "an execution needs who recorded it")
    if executed_at > now:
        raise ProposalError(ERROR_INVALID, 422, "executed_at is in the future")
    src = proposal.status
    _check("execute", src, STATUS_EXECUTED)
    _move(proposal, frozenset({STATUS_APPROVED}), STATUS_EXECUTED, now)
    await _decide(session, proposal, "execute", src=src, now=now)
    execution = ShopProposalExecution(
        id=uuid.uuid4(),
        shop_id=proposal.shop_id,
        proposal_id=proposal.id,
        executed_at=executed_at,
        executor_role=executor_role,
        executed_by_user_id=executed_by_user_id,
        recorded_by_staff_id=recorded_by_staff_id,
        recorded_by_user_id=recorded_by_user_id,
        channel=channel,
        evidence_ref=(evidence_ref or "").strip() or None,
        created_at=now,
    )
    session.add(execution)
    await session.flush()
    return execution


async def verify_execution(
    session: AsyncSession,
    shop_id: uuid.UUID,
    execution_id: uuid.UUID,
    *,
    verified_how: str,
    verified_state: dict[str, Any],
    verified_at: datetime,
) -> ShopProposalExecution:
    """The new state was read back (next export, sub-account read); once only."""
    if verified_how not in VERIFIED_HOW:
        raise ProposalError(ERROR_INVALID, 422, "unknown verified_how")
    execution = await session.scalar(
        select(ShopProposalExecution).where(
            ShopProposalExecution.id == execution_id, ShopProposalExecution.shop_id == shop_id
        )
    )
    if execution is None:
        raise ProposalError(ERROR_NOT_FOUND, 404)
    if execution.verified_at is not None:
        raise ProposalError(ERROR_BAD_STATE, 409, "already verified")
    execution.verified_at = verified_at
    execution.verified_how = verified_how
    execution.verified_state = verified_state
    await session.flush()
    return execution


async def list_cycle(
    session: AsyncSession,
    shop_id: uuid.UUID,
    cycle: str | None = None,
    *,
    rows: Sequence[Any] | None = None,
) -> list[dict[str, Any]]:
    """Every proposal (optionally one cycle) with its approvals and executions, newest first.
    ``rows``: the cards already read (ETL-R5: ``decision_cards`` rows of a mirrored shop, the
    same attribute names), newest first."""
    if rows is None:
        query = select(ShopProposal).where(ShopProposal.shop_id == shop_id)
        if cycle:
            query = query.where(ShopProposal.cycle == cycle)
        rows = list((await session.scalars(query.order_by(ShopProposal.created_at.desc()))).all())
    proposals = list(rows)
    ids = [p.id for p in proposals]
    approvals: dict[uuid.UUID, list[ShopProposalApproval]] = {}
    executions: dict[uuid.UUID, list[ShopProposalExecution]] = {}
    results: dict[uuid.UUID, dict[str, dict[str, Any]]] = {}
    if ids:
        r = ShopProposalResult
        # Newest row per metric wins (append-only table); Ops-only, a seller route omits it.
        for res in await session.execute(
            select(
                r.proposal_id,
                r.metric,
                r.verdict,
                r.value,
                r.comparison,
                r.band,
                r.pre_from,
                r.pre_to,
                r.post_from,
                r.post_to,
                r.data_through,
                r.computed_at,
            )
            .where(r.proposal_id.in_(ids))
            .order_by(r.computed_at)
        ):
            results.setdefault(res.proposal_id, {})[res.metric] = {
                "metric": res.metric,
                "verdict": res.verdict,
                "value": float(res.value) if res.value is not None else None,
                "comparison": float(res.comparison) if res.comparison is not None else None,
                "band": float(res.band) if res.band is not None else None,
                "pre_from": _day(res.pre_from),
                "pre_to": _day(res.pre_to),
                "post_from": _day(res.post_from),
                "post_to": _day(res.post_to),
                "data_through": _day(res.data_through),
                "computed_at": _iso(res.computed_at),
            }
        for a in await session.scalars(
            select(ShopProposalApproval)
            .where(ShopProposalApproval.proposal_id.in_(ids))
            .order_by(ShopProposalApproval.decided_at)
        ):
            approvals.setdefault(a.proposal_id, []).append(a)
        for e in await session.scalars(
            select(ShopProposalExecution)
            .where(ShopProposalExecution.proposal_id.in_(ids))
            .order_by(ShopProposalExecution.executed_at)
        ):
            executions.setdefault(e.proposal_id, []).append(e)
    return [
        {
            **snapshot(p),
            "status": p.status,
            "platform": p.platform,
            "supersedes_id": str(p.supersedes_id) if p.supersedes_id else None,
            "sent_at": _iso(p.sent_at),
            "created_at": _iso(p.created_at),
            "results": list(results.get(p.id, {}).values()),
            "approvals": [
                {
                    "id": str(a.id),
                    "decision": a.decision,
                    "channel": a.channel,
                    "evidence_ref": a.evidence_ref,
                    "note": a.note,
                    "decided_at": _iso(a.decided_at),
                }
                for a in approvals.get(p.id, [])
            ],
            "executions": [
                {
                    "id": str(e.id),
                    "executed_at": _iso(e.executed_at),
                    "executor_role": e.executor_role,
                    "channel": e.channel,
                    "evidence_ref": e.evidence_ref,
                    "verified_at": _iso(e.verified_at),
                    "verified_how": e.verified_how,
                }
                for e in executions.get(p.id, [])
            ],
        }
        for p in proposals
    ]


def _day(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() + "Z" if value is not None else None


# ------------------------------------------------ the board's moves (w5-r5 t1, D684 rule 5)
# cycle.py is the one writer of shop_proposals and shop_proposal_approvals: the Shopee board,
# the planned-changes import and the measurement call these instead of setting columns
# themselves. Each keeps its caller's old behaviour exactly (no check added or dropped), and
# each transition is one function, so a transition hook attaches once per move.


def add_card_draft(
    session: AsyncSession,
    *,
    proposal_id: uuid.UUID,
    shop_id: uuid.UUID,
    platform: str,
    cycle: str,
    fields: Mapping[str, Any],
    supersedes_id: uuid.UUID | None,
    code: str,
    product_queue: int | None,
    staff_id: uuid.UUID | None,
    now: datetime,
) -> ShopProposal:
    """A new board card's ``draft`` proposal (``shopee_recommendations.store.save_card``); the
    caller flushes it with the card. ``fields`` is ``store.proposal_fields``' output."""
    proposal = ShopProposal(
        id=proposal_id,
        shop_id=shop_id,
        platform=platform,
        cycle=cycle,
        kind=fields["kind"],
        subject_type=fields["subject_type"],
        item_id=fields["item_id"] if fields["subject_type"] == SUBJECT_ITEM else None,
        subject_label=fields["subject_label"],
        change_before=fields["change_before"],
        change_after=fields["change_after"],
        reason=fields["reason"],
        status=STATUS_DRAFT,
        revision=1,
        supersedes_id=supersedes_id,
        code=code,
        product_queue=product_queue,
        proposed_by_staff_id=staff_id,
        created_at=now,
        updated_at=now,
    )
    session.add(proposal)
    return proposal


async def assign_code(session: AsyncSession, proposal: ShopProposal, code: str) -> None:
    """The card's code (P91 D-5): on save, and for the proposals that predate migration 116."""
    proposal.code = code
    await decisions.writer.set_fields(session, proposal, code=code)


async def set_import_start(session: AsyncSession, proposal: ShopProposal, start: date) -> None:
    """The seller's import file names the start of a card it just created."""
    proposal.planned_start = start
    await decisions.writer.set_fields(session, proposal, planned_start=start)


async def plan_add(
    session: AsyncSession, proposal: ShopProposal, *, plan_id: uuid.UUID, now: datetime
) -> None:
    """The card joins a draft plan: ``planned`` (its status before is kept on the plan row)."""
    await _decide(
        session,
        proposal,
        "plan_add",
        src=proposal.status,
        now=now,
        fields={"lever_plan_id": plan_id},
    )
    proposal.status = STATUS_PLANNED
    proposal.lever_plan_id = plan_id
    proposal.updated_at = now


async def plan_remove(
    session: AsyncSession, proposal: ShopProposal, *, prior_status: str, now: datetime
) -> None:
    """The card leaves its draft plan and gets back the status it had when it joined."""
    await _decide(
        session,
        proposal,
        "plan_remove",
        src=proposal.status,
        to=prior_status,
        now=now,
        fields={"lever_plan_id": None},
    )
    proposal.status = prior_status
    proposal.lever_plan_id = None
    proposal.updated_at = now


async def plan_detach(
    session: AsyncSession, proposal: ShopProposal, *, prior_status: str | None
) -> None:
    """The card leaves its plan before it is withdrawn. ``prior_status`` is restored when given
    (``None``: the owner's board reset keeps the status). ``updated_at`` is left to the caller's
    following move, as before."""
    if prior_status is not None:
        await _decide(
            session,
            proposal,
            "plan_remove",
            src=proposal.status,
            to=prior_status,
            now=None,
            fields={"lever_plan_id": None},
        )
        proposal.status = prior_status
    else:
        await decisions.writer.set_fields(session, proposal, lever_plan_id=None)
    proposal.lever_plan_id = None


async def plan_attach_executed(
    session: AsyncSession, proposal: ShopProposal, *, plan_id: uuid.UUID
) -> None:
    """An already executed card is filed under its executed plan; the status does not move."""
    proposal.lever_plan_id = plan_id
    await decisions.writer.set_fields(session, proposal, lever_plan_id=plan_id)


async def plan_approve(
    session: AsyncSession,
    proposal: ShopProposal,
    *,
    plan_id: uuid.UUID,
    planned_start: date,
    channel: str,
    decided_by_user_id: uuid.UUID | None,
    recorded_by_staff_id: uuid.UUID | None,
    evidence_ref: str | None,
    proposal_snapshot: dict[str, Any],
    note: str | None,
    now: datetime,
) -> ShopProposalApproval:
    """A confirmed plan approves its card: the approval row, then ``approved`` with the plan and
    its start day. The card must be ``planned`` (ETL-R5: the ``plan_approve`` transition, which
    closes GAP-plan-approve-no-guard; anything else is a 409 and writes nothing)."""
    await _decide(
        session,
        proposal,
        "plan_approve",
        src=proposal.status,
        now=now,
        fields={"lever_plan_id": plan_id, "planned_start": planned_start},
    )
    approval = ShopProposalApproval(
        id=uuid.uuid4(),
        shop_id=proposal.shop_id,
        proposal_id=proposal.id,
        decision=STATUS_APPROVED,
        channel=channel,
        decided_by_user_id=decided_by_user_id,
        recorded_by_staff_id=recorded_by_staff_id,
        evidence_ref=evidence_ref,
        proposal_snapshot=proposal_snapshot,
        note=note,
        decided_at=now,
        created_at=now,
    )
    session.add(approval)
    proposal.status = STATUS_APPROVED
    proposal.lever_plan_id = plan_id
    proposal.planned_start = planned_start
    proposal.updated_at = now
    await session.flush()
    return approval


async def reopen_expired(session: AsyncSession, proposal: ShopProposal, *, now: datetime) -> None:
    """A card that expired unanswered is ``sent`` again from ``now`` (b1201d-fix1 D3); the
    caller checked it expired."""
    await _decide(session, proposal, "reopen_expired", src=proposal.status, now=now)
    proposal.status = STATUS_SENT
    proposal.sent_at = now
    proposal.updated_at = now


async def replan(
    session: AsyncSession, proposal: ShopProposal, *, start: date, now: datetime
) -> None:
    """A quá hạn card gets a new start day (D375 / L2); the caller holds the checks (the
    ``replan`` marker itself is the metadata patch, ``decisions.writer.mark``)."""
    proposal.planned_start = start
    proposal.updated_at = now
    await decisions.writer.set_fields(session, proposal, planned_start=start, now=now)


async def measure(session: AsyncSession, proposal_id: uuid.UUID, *, now: datetime) -> None:
    """``executed`` → ``measured`` once a verdict is conclusive; a card in any other status is
    left alone (the statement's own guard)."""
    await session.execute(
        update(ShopProposal)
        .where(ShopProposal.id == proposal_id, ShopProposal.status == STATUS_EXECUTED)
        .values(status=STATUS_MEASURED, updated_at=now)
    )
    await decisions.writer.measure(session, proposal_id, now=now)
