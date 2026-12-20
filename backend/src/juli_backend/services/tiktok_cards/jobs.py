"""The TikTok card lifecycle's writes: Duyệt with a planned start, the start-time job, the write
retries, the daily step and an early execution (D418, D375, D387, D175 / D221, Q111).

**Duyệt** (:func:`on_approved`, called by ``services/agent/approval.py``): the plan goes into the
card's lifecycle block. An ``api`` card whose start is a later VN day is *parked*: its run waits
(``waiting_external``, reason ``scheduled_start``) and nothing is enqueued; a start today runs as
before. A verify-only (promotion) card is never parked: its run shows the Seller Center steps.

**The tick** (:func:`tick`, one shop at a time; the card step of the shop's chain, and hourly
``retry_only`` from the beat, steps 1-3 only, Q187):

1. a parked card whose VN start came is started: its run goes back to ``queued`` and is returned
   for the caller to enqueue after its commit (``executing``, try 1);
2. a card whose run ended with a failed write: the product is read back first (``ReadBack``,
   title / description / per-SKU price / cover, D420 F2); a change already on TikTok is
   ``executed`` (no retry); else the next try runs 30 minutes after the failure, up to 3 tries
   in all, then ``failed``. Right before each retry the product is read back again (F5): landed
   means executed and nothing is written. A read that cannot decide (a read error, no
   credential, an unreadable body, a write with nothing to compare) never re-writes: it is read
   again at the next tick, and after 3 such reads the card is ``failed`` with the reason
   ``unconfirmed`` (F3). A retry is a new run of the same card, so the CONFIRM step stays as it
   is. A run that ended without a failed write (declined, expired) ends the try: the card reads
   ``approved`` again and the daily rules take it from there;
3. an executed card (written, verified live, or found on TikTok) never keeps a pending start: a
   parked run, or an ``api`` card's queued run no worker has taken yet, is cancelled (never
   written twice, Q111 / D420 F4);
4. the daily rules (:func:`sweep`): quá hạn, the 7-day "không kết luận" close, the 14-day
   finished close. Markers only: nothing holds a product, nothing is cancelled except a closed
   card's parked run.

Idempotent: every step leaves a marker (``started_at``, ``handled_runs``, ``next_retry_at``,
``last_read_at``, ``overdue_since``, ``closed_at``) and a second run on the same moment changes
nothing. Every card is moved under its row lock (``store.lock_card``), which the external-change
hook and the seller's buttons take too (D420 F4).
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Protocol

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.models import ActionCard, ToolExecution, WorkflowRun
from juli_backend.services.shop_proposals import lifecycle
from juli_backend.services.shop_proposals.cycle import ProposalError
from juli_backend.services.tiktok_cards import facts as facts_module
from juli_backend.services.tiktok_cards import plan as plan_module
from juli_backend.services.tiktok_cards import store
from juli_backend.services.tiktok_cards.compare import LANDED, NOT_LANDED, UNDECIDABLE, VERDICTS

logger = logging.getLogger(__name__)

#: ``workflow_runs.external_wait_reason`` of a run parked until its card's VN start
SCHEDULED_REASON = "scheduled_start"
#: D418: up to 3 tries in all, 30 minutes apart
MAX_TRIES = 3
RETRY_AFTER = timedelta(minutes=30)
#: D420 F3: an undecidable read-back is read again at the next tick, at most this many times
MAX_UNDECIDABLE = 3
#: two ticks closer than this (beat jitter, a re-run) read an undecidable card once
REREAD_AFTER = timedelta(minutes=10)
FAILED_UNCONFIRMED = "unconfirmed"

_ACTIVE_RUN = frozenset({"queued", "running", "waiting_approval", "waiting_external"})
_STATUS_WAITING_EXTERNAL = "waiting_external"
_STATUS_QUEUED = "queued"
_STATUS_CANCELLED = "cancelled"


class ReadBack(Protocol):
    """Is the change of a failed write already on TikTok? (read-only, D418 (3), D420 F2/F3):
    ``compare.LANDED``, ``NOT_LANDED`` or ``UNDECIDABLE``."""

    async def verdict(
        self, session: AsyncSession, shop_id: uuid.UUID, execution: ToolExecution
    ) -> str: ...


# ------------------------------------------------------------------------------------ Duyệt


def is_parked(run: WorkflowRun) -> bool:
    return run.status == _STATUS_WAITING_EXTERNAL and run.external_wait_reason == SCHEDULED_REASON


def on_approved(
    card: ActionCard,
    run: WorkflowRun,
    *,
    approved_at: datetime,
    planned_start: date | None,
    lever_code: str | None,
) -> plan_module.Plan:
    """Store the plan on the approved card; park the run of an ``api`` card starting later.
    Raises ``ProposalError`` (422) for a start before today; the caller rolls back."""
    moment = lifecycle.utc_naive(approved_at)
    plan = plan_module.plan_for(moment, planned_start, lever_code)
    later = plan.start > lifecycle.vn_day(moment)
    if plan.method == plan_module.METHOD_API and later:
        run.status = _STATUS_WAITING_EXTERNAL
        run.external_wait_reason = SCHEDULED_REASON
        run.waiting_external_since = moment
    store.set_meta(
        card, plan_module.approval_patch(store.meta_of(card), plan, moment, started=not later)
    )
    return plan


def starts_now(status: str) -> bool:
    """The approve route enqueues the run only when it was not parked."""
    return status != _STATUS_WAITING_EXTERNAL


# ------------------------------------------------------------------------------------- tick


@dataclass
class TickResult:
    #: runs to enqueue (``run_agent_workflow``) after the caller's commit
    enqueue: list[uuid.UUID] = field(default_factory=list)
    started: int = 0
    retried: int = 0
    executed: int = 0
    failed: int = 0
    cancelled_runs: int = 0
    overdue: int = 0
    closed_inconclusive: int = 0
    closed_finished: int = 0
    closed_overdue: int = 0


def _life_patch(card: ActionCard, **changes: Any) -> None:
    life = plan_module.block(store.meta_of(card))
    for key, value in changes.items():
        if value is None:
            life.pop(key, None)
        else:
            life[key] = value
    store.set_meta(card, {plan_module.META_KEY: life})


def _iso(moment: datetime) -> str:
    return lifecycle.utc_naive(moment).isoformat()


def _cancel(run: WorkflowRun, now: datetime) -> None:
    run.status = _STATUS_CANCELLED
    run.completed_at = now


def _cancel_pending(runs: Sequence[WorkflowRun], method: str, now: datetime) -> int:
    """Q111 / D420 F4: an executed card's start that has not gone out is cancelled: a parked run,
    and an ``api`` card's queued run no worker has taken yet (the worker starts active runs
    only). A running write is left to finish."""
    cancelled = 0
    for run in runs:
        queued = method == plan_module.METHOD_API and run.status == _STATUS_QUEUED
        if is_parked(run) or queued:
            _cancel(run, now)
            cancelled += 1
    return cancelled


def _retry_run(card: ActionCard, last: WorkflowRun, now: datetime) -> WorkflowRun:
    """A new run of the same card: same workflow, subject, prompt pin and opening context."""
    from juli_backend.services.agent import run_context

    window = list((last.state or {}).get("conversation_window") or [])
    try:
        opening = json.loads(str(window[0].get("content") or "")) if window else {}
    except ValueError:
        opening = {}
    return WorkflowRun(
        shop_id=last.shop_id,
        product_id=last.product_id,
        action_card_id=card.id,
        workflow_key=last.workflow_key,
        subject_type=last.subject_type,
        subject_ref=last.subject_ref,
        state=run_context.initial_run_state(opening),
        status=_STATUS_QUEUED,
        prompt_version=last.prompt_version,
        prompt_sha256=last.prompt_sha256,
        # the reaper reads a never-started queued run's liveness from here (else created_at)
        started_at=now,
    )


async def _start(
    session: AsyncSession,
    card: ActionCard,
    runs: Sequence[WorkflowRun],
    now: datetime,
    result: TickResult,
    *,
    attempts: int,
) -> bool:
    parked = [r for r in runs if is_parked(r)]
    if parked:
        run = parked[-1]
        run.status = _STATUS_QUEUED
        run.waiting_external_since = None
        # see _retry_run: the parked run was inserted at Duyệt, days ago
        run.started_at = now
    else:
        run = _retry_run(card, runs[-1], now)
        try:
            async with session.begin_nested():
                session.add(run)
                await session.flush()
        except IntegrityError:
            # another run holds the product right now: the next tick tries again
            logger.info("tiktok_card_retry_blocked", extra={"card_id": str(card.id)})
            return False
        from juli_backend.services import lever_flows

        await lever_flows.register_flow(
            session, shop_id=card.shop_id, run_id=run.id, lever_code=store.lever_of(card)
        )
    result.enqueue.append(run.id)
    _life_patch(
        card,
        started_at=_iso(now),
        api_state=lifecycle.STATE_EXECUTING,
        api_state_since=_iso(now),
        attempts=attempts,
        next_retry_at=None,
    )
    return True


async def _read_back(
    session: AsyncSession,
    card: ActionCard,
    execution: ToolExecution,
    *,
    now: datetime,
    read_back: ReadBack,
    result: TickResult,
    handled: list[str] | None = None,
) -> str | None:
    """One read-back of a failed write (D420 F2 / F3). ``None``: an undecidable card was read
    less than ``REREAD_AFTER`` ago (nothing read). An undecidable verdict counts toward
    ``MAX_UNDECIDABLE``, then the card is ``failed`` (``unconfirmed``); a decided one clears
    the count. Never raises."""
    life = plan_module.block(store.meta_of(card))
    unconfirmed = int(life.get("unconfirmed_reads") or 0)
    last_read = life.get("last_read_at")
    if unconfirmed and last_read and now < datetime.fromisoformat(str(last_read)) + REREAD_AFTER:
        return None
    try:
        verdict = await read_back.verdict(session, card.shop_id, execution)
    except Exception as exc:  # a read-back port must not stop the shop's tick
        logger.warning("tiktok_card_read_back_failed", extra={"error_type": type(exc).__name__})
        verdict = UNDECIDABLE
    if verdict not in VERDICTS:
        verdict = UNDECIDABLE
    if verdict != UNDECIDABLE:
        _life_patch(card, unconfirmed_reads=None, last_read_at=None)
        return verdict
    unconfirmed += 1
    if unconfirmed < MAX_UNDECIDABLE:
        _life_patch(card, unconfirmed_reads=unconfirmed, last_read_at=_iso(now))
        return verdict
    _life_patch(
        card,
        handled_runs=handled,
        unconfirmed_reads=unconfirmed,
        last_read_at=_iso(now),
        next_retry_at=None,
        api_state=lifecycle.STATE_FAILED,
        api_state_since=_iso(now),
        failed_reason=FAILED_UNCONFIRMED,
    )
    result.failed += 1
    logger.warning(
        "tiktok_card_write_unconfirmed",
        extra={"card_id": str(card.id), "reason": FAILED_UNCONFIRMED},
    )
    return verdict


def _landed(card: ActionCard, execution: ToolExecution, result: TickResult, **changes: Any) -> None:
    _life_patch(
        card,
        executed_at=_iso(execution.updated_at),
        api_state=None,
        api_state_since=None,
        next_retry_at=None,
        **changes,
    )
    result.executed += 1


async def _api_step(
    session: AsyncSession,
    card: ActionCard,
    inputs: facts_module.CardInputs,
    runs: Sequence[WorkflowRun],
    failed_writes: dict[uuid.UUID, list[ToolExecution]],
    *,
    now: datetime,
    today: date,
    read_back: ReadBack,
    result: TickResult,
) -> None:
    life = plan_module.block(inputs.meta)
    if not runs:
        return
    if not life.get("started_at"):
        start, _ = plan_module.planned_window(inputs.meta, inputs.approved_at)
        reaped = runs[-1].external_wait_reason == SCHEDULED_REASON and runs[-1].status not in (
            _ACTIVE_RUN
        )
        if start is not None and start <= today and (any(is_parked(r) for r in runs) or reaped):
            if await _start(session, card, runs, now, result, attempts=1):
                result.started += 1
        return
    if life.get("api_state") == lifecycle.STATE_FAILED:
        return
    attempts = int(life.get("attempts") or 1)
    last = runs[-1]
    if life.get("next_retry_at"):
        if now < datetime.fromisoformat(str(life["next_retry_at"])):
            return
        fails = failed_writes.get(last.id)
        if fails:
            # F5: a fresh read right before the retry; landed = executed, nothing is written
            verdict = await _read_back(
                session, card, fails[-1], now=now, read_back=read_back, result=result
            )
            if verdict == LANDED:
                _landed(card, fails[-1], result)
                return
            if verdict != NOT_LANDED:
                return
        if await _start(session, card, runs, now, result, attempts=attempts + 1):
            result.retried += 1
        return
    handled = list(life.get("handled_runs") or [])
    if last.status in _ACTIVE_RUN or str(last.id) in handled:
        return
    fails = failed_writes.get(last.id)
    if not fails:
        # the try ended without a failed write (declined, expired, ...): back to approved
        handled.append(str(last.id))
        _life_patch(card, handled_runs=handled, api_state=None, api_state_since=None)
        return
    execution = fails[-1]
    verdict = await _read_back(
        session,
        card,
        execution,
        now=now,
        read_back=read_back,
        result=result,
        handled=[*handled, str(last.id)],
    )
    if verdict not in (LANDED, NOT_LANDED):
        # F3: undecidable (or read moments ago): never a re-write; the run stays unhandled and
        # the next tick reads it again (the card is failed after MAX_UNDECIDABLE such reads)
        return
    handled.append(str(last.id))
    if verdict == LANDED:
        _landed(card, execution, result, handled_runs=handled)
    elif attempts >= MAX_TRIES:
        _life_patch(
            card,
            handled_runs=handled,
            api_state=lifecycle.STATE_FAILED,
            api_state_since=_iso(now),
        )
        result.failed += 1
        logger.warning("tiktok_card_write_failed", extra={"card_id": str(card.id)})
    else:
        retry_at = lifecycle.utc_naive(execution.updated_at) + RETRY_AFTER
        _life_patch(card, handled_runs=handled, next_retry_at=_iso(retry_at))


async def _tick_card(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    *,
    now: datetime,
    today: date,
    read_back: ReadBack,
    result: TickResult,
) -> None:
    """One card's step under its row lock: its facts, runs and writes are read after the lock
    was granted, so a mark-executed that committed meanwhile is seen (D420 F4)."""
    card = await store.lock_card(session, shop_id, card_id)
    if card is None:
        return
    card_in = (await store.inputs_for(session, shop_id, [card]))[card.id]
    facts = facts_module.card_facts(card_in, today)
    if facts.closed_at is not None or facts.overdue_since is not None:
        return
    runs = (await store.runs_by_card(session, shop_id, [card.id])).get(card.id, [])
    if facts.status in ("executed", "measured"):
        # Q111: executed (also before its start): a pending start is never written
        result.cancelled_runs += _cancel_pending(runs, card_in.method, now)
        if plan_module.block(card_in.meta).get("api_state"):
            _life_patch(card, api_state=None, api_state_since=None, next_retry_at=None)
        return
    if card_in.method != plan_module.METHOD_API:
        return
    failed_writes = await store.writes_by_run(
        session, shop_id, [runs[-1].id] if runs else [], store.STATUS_FAILED
    )
    await _api_step(
        session,
        card,
        card_in,
        runs,
        failed_writes,
        now=now,
        today=today,
        read_back=read_back,
        result=result,
    )


def _moves(result: TickResult) -> tuple[int, ...]:
    return (
        len(result.enqueue),
        result.started,
        result.retried,
        result.executed,
        result.failed,
        result.cancelled_runs,
    )


async def tick(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    now: datetime,
    read_back: ReadBack,
    retry_only: bool = False,
) -> TickResult:
    """One shop's start-time job, write retries and daily rules. Flushes, never commits; the
    caller enqueues ``result.enqueue`` after its commit.

    ``retry_only`` (Q187, the hourly beat): the start-time writes and the write retries only,
    with the stored API fields of the cards it moved; the close rules and the other cards'
    fields run in the full tick, the card step of the shop's chain."""
    moment = lifecycle.utc_naive(now)
    today = lifecycle.vn_day(moment)
    result = TickResult()
    moved: list[uuid.UUID] = []
    card_ids = sorted(c.id for c in await store.lifecycle_cards(session, shop_id))
    for card_id in card_ids:
        before = _moves(result)
        await _tick_card(
            session, shop_id, card_id, now=moment, today=today, read_back=read_back, result=result
        )
        await session.flush()
        if _moves(result) != before:
            moved.append(card_id)
    if retry_only:
        if moved:
            await refresh_fields(session, shop_id, now=moment, card_ids=moved)
        return result
    counts = await sweep(session, shop_id, now=moment)
    result.overdue = counts.overdue
    result.closed_inconclusive = counts.closed_inconclusive
    result.closed_finished = counts.closed_finished
    result.closed_overdue = counts.closed_overdue
    await refresh_fields(session, shop_id, now=moment)
    return result


# ------------------------------------------------------------------------------ daily rules


@dataclass(frozen=True)
class SweepCounts:
    overdue: int = 0
    closed_inconclusive: int = 0
    closed_finished: int = 0
    closed_overdue: int = 0


def measuring_close_due(facts: lifecycle.CardFacts, today: date) -> bool:
    """Q123 (owner 2026-12-11): an executed card whose final result never came closes as
    ``khong_ket_luan`` 14 days after its measurement end (the D221 clock), sandbox cards included.
    A final result that lands later stays in its run's history; the card stays closed."""
    return (
        facts.closed_at is None
        and not facts.measured
        and facts.status == "executed"
        and facts.clock_day is not None
        and facts.measure_end is not None
        and today >= facts.measure_end + timedelta(days=lifecycle.FINISHED_CLOSE_DAYS)
    )


async def sweep(session: AsyncSession, shop_id: uuid.UUID, *, now: datetime) -> SweepCounts:
    """Quá hạn, the D387 7-day close, the D175 / D221 14-day close and the D524 overdue close
    (an approved card never executed, 14 days after the later of its approval and its planned
    start, Q185) of the shop's TikTok cards.
    A move the state machine forbids (an ``executing`` card) is skipped. Flushes."""
    moment = lifecycle.utc_naive(now)
    today = lifecycle.vn_day(moment)
    listed = await store.lifecycle_cards(session, shop_id)
    cards = await store.lock_cards(session, shop_id, [c.id for c in listed])
    inputs = await store.inputs_for(session, shop_id, cards)
    runs = await store.runs_by_card(session, shop_id, [c.id for c in cards])
    overdue = inconclusive = finished = expired = 0
    for card in cards:
        card_in = inputs[card.id]
        facts = facts_module.card_facts(card_in, today)
        action = lifecycle.close_reason_due(facts, today)
        no_final = action is None and measuring_close_due(facts, today)
        if no_final:
            action = lifecycle.CLOSED_INCONCLUSIVE
        if action is None and lifecycle.overdue_close_due(facts, moment):
            action = lifecycle.CLOSED_OVERDUE
        mark_overdue = False
        if action is None and lifecycle.overdue_due(facts, today):
            mark_overdue = True
        if action is None and not mark_overdue:
            continue
        method = plan_module.TRANSITION_METHOD[card_in.method]
        target = lifecycle.STATE_OVERDUE if mark_overdue else lifecycle.STATE_CLOSED
        try:
            if not no_final:  # Q123 is a TikTok rule outside the shared state machine
                lifecycle.check_transition(
                    method, lifecycle.derive(facts, today, method).state, target
                )
        except ProposalError as exc:
            logger.info(
                "tiktok_card_sweep_refused", extra={"card_id": str(card.id), "why": exc.detail}
            )
            continue
        meta = store.meta_of(card)
        if mark_overdue:
            store.set_meta(card, lifecycle.mark_overdue(meta, today))
            overdue += 1
            continue
        assert action is not None  # None only with mark_overdue, handled above
        store.set_meta(card, lifecycle.mark_closed(meta, action, moment))
        for run in runs.get(card.id, []):
            if is_parked(run):
                _cancel(run, moment)
        if action == lifecycle.CLOSED_INCONCLUSIVE:
            inconclusive += 1
        elif action == lifecycle.CLOSED_OVERDUE:
            expired += 1
        else:
            finished += 1
    await session.flush()
    return SweepCounts(overdue, inconclusive, finished, expired)


# -------------------------------------------------------------------------- early execution


async def mark_executed(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    *,
    executed_at: datetime,
    now: datetime,
    source: str = "seller",
) -> None:
    """Q111 (owner 2026-12-10): the change was found on TikTok (or the seller marked it done)
    before the planned start: the card is executed at its real date (measurement day 0 = that
    date) and its pending start is cancelled: a parked run, and an ``api`` card's queued run no
    worker has taken yet (D420 F4). Under the card's row lock. A closed card is refused (409)."""
    if not await store.lifecycle_cards(session, shop_id, [card_id]):
        raise ProposalError("not_found", 404, str(card_id))
    card = await store.lock_card(session, shop_id, card_id)
    if card is None:
        raise ProposalError("not_found", 404, str(card_id))
    card_in = (await store.inputs_for(session, shop_id, [card]))[card.id]
    facts = facts_module.card_facts(card_in, lifecycle.vn_day(lifecycle.utc_naive(now)))
    if facts.closed_at is not None:
        raise ProposalError(lifecycle.ERROR_ILLEGAL, 409, "closed -> executed")
    if facts.status in ("executed", "measured"):
        # already executed (a write, or the promotion's begin date): keep it, refresh the read
        await refresh_fields(session, shop_id, now=now, card_ids=[card.id])
        return
    _life_patch(
        card,
        executed_at=_iso(executed_at),
        executed_source=source,
        api_state=None,
        api_state_since=None,
        next_retry_at=None,
    )
    runs = (await store.runs_by_card(session, shop_id, [card.id])).get(card.id, [])
    _cancel_pending(runs, card_in.method, lifecycle.utc_naive(now))
    await session.flush()
    await refresh_fields(session, shop_id, now=now, card_ids=[card.id])


# --------------------------------------------------------------------------------- API reads

#: the lifecycle block key the jobs store the API fields under (D419 L12: read, not computed)
FIELDS_KEY = "fields"
#: a card with no stored fields: ``lifecycle_sweep.NO_STATE`` (the Shopee shape) and no plan
NO_FIELDS: dict[str, Any] = {
    "state": None,
    "state_label": None,
    "state_since": None,
    "closed_at": None,
    "closed_reason": None,
    "can_replan": False,
    "planned_start": None,
    "planned_end": None,
    "write_method": None,
    "executed_at": None,
}


async def refresh_fields(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    now: datetime,
    card_ids: Sequence[uuid.UUID] | None = None,
) -> int:
    """Compute and store each card's API fields (``lifecycle.fields``); returns how many
    changed. The jobs and handlers call it after every move, the full tick for every card (a
    date-driven move, e.g. scheduled -> approved at the VN start, shows at the shop's next chain
    run or catch-up; a start the hourly beat wrote shows at once)."""
    listed = await store.lifecycle_cards(session, shop_id, card_ids)
    # the whole metadata block is rewritten: under the row lock, never over a newer move
    cards = await store.lock_cards(session, shop_id, [c.id for c in listed])
    inputs = await store.inputs_for(session, shop_id, cards)
    today = lifecycle.vn_day(lifecycle.utc_naive(now))
    changed = 0
    for card in cards:
        fields = facts_module.api_fields(inputs[card.id], today)
        if plan_module.block(store.meta_of(card)).get(FIELDS_KEY) != fields:
            _life_patch(card, **{FIELDS_KEY: fields})
            changed += 1
    await session.flush()
    return changed


async def stored_fields(
    session: AsyncSession, shop_id: uuid.UUID, card_ids: Sequence[uuid.UUID] | None = None
) -> dict[uuid.UUID, dict[str, Any]]:
    """The stored API fields of the shop's TikTok cards: one query, nothing computed (L12).
    A card the jobs have not reached yet (a legacy card with no stored fields) is listed with
    the no-state shape (D420 F7)."""
    out: dict[uuid.UUID, dict[str, Any]] = {}
    for card in await store.lifecycle_cards(session, shop_id, card_ids):
        fields = plan_module.block(store.meta_of(card)).get(FIELDS_KEY)
        row = dict(fields) if isinstance(fields, dict) else dict(NO_FIELDS)
        row.setdefault(facts_module.OUTSIDE_KEY, [])
        out[card.id] = row
    return out


async def run_ids_by_card(
    session: AsyncSession, shop_id: uuid.UUID, card_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[uuid.UUID]]:
    """Each card's run ids, oldest first (one query)."""
    runs = await store.runs_by_card(session, shop_id, card_ids)
    return {cid: [r.id for r in rs] for cid, rs in runs.items()}


async def fields_by_card(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    now: datetime,
    card_ids: Sequence[uuid.UUID] | None = None,
) -> dict[uuid.UUID, dict[str, Any]]:
    """The lifecycle fields of the shop's TikTok cards (``card_ids`` = only those)."""
    cards = await store.lifecycle_cards(session, shop_id, card_ids)
    inputs = await store.inputs_for(session, shop_id, cards)
    today = lifecycle.vn_day(lifecycle.utc_naive(now))
    return {cid: facts_module.api_fields(card_in, today) for cid, card_in in inputs.items()}


async def guard_run(
    session: AsyncSession, shop_id: uuid.UUID, run: WorkflowRun, target: str, *, now: datetime
) -> None:
    """Refuse a seller step on a run whose card may not move to ``target`` (409
    ``lifecycle_illegal_transition``, the Shopee routes' shape). Q111: an open card may be
    executed early (scheduled, approved, overdue); a closed card never moves. A run with no
    TikTok lifecycle card passes."""
    if run.action_card_id is None:
        return
    if not await store.lifecycle_cards(session, shop_id, [run.action_card_id]):
        return
    card = await store.lock_card(session, shop_id, run.action_card_id)
    if card is None:
        return
    card_in = (await store.inputs_for(session, shop_id, [card]))[card.id]
    today = lifecycle.vn_day(lifecycle.utc_naive(now))
    current = facts_module.state(card_in, today).state
    if current == lifecycle.STATE_CLOSED:
        method = plan_module.TRANSITION_METHOD[card_in.method]
        lifecycle.check_transition(method, current, target)


async def executed_day(session: AsyncSession, shop_id: uuid.UUID, run_id: uuid.UUID) -> date | None:
    """Measurement day 0 of a run whose card was executed without a Juli write (the change was
    found on TikTok, Q111 / D419): the VN day of ``lifecycle.executed_at``; ``None`` otherwise."""
    run = await session.get(WorkflowRun, run_id)
    if run is None or run.shop_id != shop_id or run.action_card_id is None:
        return None
    cards = await store.lifecycle_cards(session, shop_id, [run.action_card_id])
    raw = plan_module.block(store.meta_of(cards[0])).get("executed_at") if cards else None
    return lifecycle.vn_day(datetime.fromisoformat(str(raw))) if raw else None
