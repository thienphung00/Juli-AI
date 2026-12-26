"""D375 / D387 / D175 / D221: the daily lifecycle step of the Shopee cards, and the card facts the
API reads its ``state`` fields from.

Each run, per shop (``daily_generation.run_shop``, its own SAVEPOINT):

* an approved card whose planned window ended without an execution is marked quá hạn
  (``overdue_since``): its product is free again, its history stays, nothing is cancelled;
* a card still unconfirmed 7 days after its window ended closes as "Không kết luận" (D387);
* a measured card closes 14 days after its measurement ended (D175 / D221);
* an approved card never executed closes as ``overdue`` by the shared
  :func:`lifecycle.overdue_close_due` (Q194, as the TikTok cards), unless a Connector fill job
  of it is still open (queued / opened / filled / saved): it closes on the sweep after.

Idempotent: a marked or closed card is never marked again. :func:`preview` counts the same
without writing (the coordinator's dry run, ``dryrun_job.py``).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.domains.decisions import facade as decisions
from juli_backend.models.shop_proposals import STATUS_APPROVED, STATUS_EXECUTED, STATUS_MEASURED
from juli_backend.models.shopee_fill import OPEN_STATUSES, ShopeeFillJob
from juli_backend.services.shop_proposals import lifecycle
from juli_backend.services.shop_proposals.cycle import ProposalError

logger = logging.getLogger(__name__)

#: the statuses the lifecycle reads (draft / sent / withdrawn cards are outside it)
LIFECYCLE_STATUSES = (STATUS_APPROVED, STATUS_EXECUTED, STATUS_MEASURED)


#: the action of an overdue close; ``lifecycle.CLOSED_OVERDUE`` is the same string as the quá hạn
#: state (``STATE_OVERDUE``), so the sweep keeps the two apart by this internal name
_CLOSE_OVERDUE = "close_overdue"


@dataclass(frozen=True)
class SweepCounts:
    overdue: int = 0
    closed_inconclusive: int = 0
    closed_finished: int = 0
    closed_overdue: int = 0

    @property
    def closed(self) -> int:
        return self.closed_inconclusive + self.closed_finished + self.closed_overdue


def _parse_dt(raw: Any) -> datetime | None:
    if not raw:
        return None
    return lifecycle.utc_naive(datetime.fromisoformat(str(raw)))


def _parse_day(raw: Any) -> date | None:
    return date.fromisoformat(str(raw)[:10]) if raw else None


def facts_of(
    p: Any,
    card: dict[str, Any],
    meta: dict[str, Any],
    *,
    clock_day: date | None,
    measurement: dict[str, Any] | None,
) -> lifecycle.CardFacts:
    """One card's lifecycle facts from its proposal row, payload, metadata, confirmed clock day
    and change-set measurement (``service.measurement_states``)."""
    life = lifecycle.facts_meta(meta)
    m = measurement or {}
    return lifecycle.CardFacts(
        status=p.status,
        planned_start=p.planned_start,
        planned_end=life.get("planned_end"),
        plan_days=card.get("plan_days") or meta.get("plan_days"),
        approved_at=_parse_dt(meta.get("approved_at")),
        executed_at=_parse_dt(meta.get("executed_at")),
        clock_day=clock_day,
        measured=bool(m.get("window_closed")),
        measure_end=_parse_day(m.get("ends_on")),
        overdue_since=life.get("overdue_since"),
        closed_at=life.get("closed_at"),
        closed_reason=life.get("closed_reason"),
        api_state=life.get("api_state"),
        api_state_since=life.get("api_state_since"),
    )


async def card_facts(
    session: AsyncSession,
    shop_id: uuid.UUID,
    rows: Sequence[tuple[Any, dict[str, Any]]],
    *,
    metas: Mapping[uuid.UUID, dict[str, Any]] | None = None,
) -> dict[uuid.UUID, tuple[lifecycle.CardFacts, dict[str, Any]]]:
    """Facts (and raw metadata) for the lifecycle cards among ``rows`` (``store.list_cards``).
    ``metas``: the rows' metadata when the caller read it with them (ETL-R5 card source)."""
    from juli_backend.services.shopee_recommendations import service, store, verification

    mine = [(p, c) for p, c in rows if p.status in LIFECYCLE_STATUSES]
    if not mine:
        return {}
    executed = [p.id for p, _ in mine if p.status != STATUS_APPROVED]
    clocks = await verification.clocks(session, shop_id, executed) if executed else {}
    measured = await service.measurement_states(session, shop_id, executed)
    if metas is None:
        metas = await store.card_metas(session, shop_id, [p.id for p, _ in mine])  # one query (G7)
    out: dict[uuid.UUID, tuple[lifecycle.CardFacts, dict[str, Any]]] = {}
    for p, card in mine:
        meta = metas.get(p.id, {})
        clock = clocks.get(p.id)
        out[p.id] = (
            facts_of(
                p,
                card,
                meta,
                clock_day=None if clock is None else clock.day,
                measurement=measured.get(str(p.id)),
            ),
            meta,
        )
    return out


def method_of(card: dict[str, Any]) -> str:
    """The card's write method (``kinds.write_method`` of its change kind)."""
    from juli_backend.services.shopee_recommendations import kinds

    kind = card.get("change_kind")
    return kinds.write_method(str(kind)) if kind else lifecycle.METHOD_CONNECTOR_NON_NATIVE


async def guard(
    session: AsyncSession,
    shop_id: uuid.UUID,
    p: Any,
    card: dict[str, Any],
    target: str,
    *,
    now: datetime,
) -> str:
    """G2: refuse a move the state machine forbids (409 ``lifecycle_illegal_transition``) before a
    service path moves the card. Returns the card's current state."""
    today = lifecycle.vn_day(lifecycle.utc_naive(now))
    entry = (await card_facts(session, shop_id, [(p, card)])).get(p.id)
    method = method_of(card)
    current = p.status if entry is None else lifecycle.derive(entry[0], today, method).state
    lifecycle.check_transition(method, current, target)
    return current


async def _cards_with_open_fill(
    session: AsyncSession, shop_id: uuid.UUID, card_ids: Sequence[uuid.UUID]
) -> set[uuid.UUID]:
    """The cards among ``card_ids`` that still have a Connector fill job queued or running
    (``shopee_fill.OPEN_STATUSES``; a running fill is never cut short by a close, L10)."""
    if not card_ids:
        return set()
    rows = await session.scalars(
        select(ShopeeFillJob.proposal_id)
        .where(
            ShopeeFillJob.shop_id == shop_id,
            ShopeeFillJob.proposal_id.in_(list(card_ids)),
            ShopeeFillJob.status.in_(OPEN_STATUSES),
        )
        .distinct()
    )
    return set(rows.all())


async def _due(
    session: AsyncSession, shop_id: uuid.UUID, now: datetime
) -> list[tuple[uuid.UUID, dict[str, Any], str]]:
    """``(card id, meta, action)`` for each card the rules move today; action is ``overdue`` or a
    closed reason. A move the state machine forbids is skipped (and logged), never written."""
    from juli_backend.services.shopee_recommendations import store

    rows = await store.list_cards(session, shop_id, statuses=list(LIFECYCLE_STATUSES))
    cards = {p.id: card for p, card in rows}
    due: list[tuple[uuid.UUID, dict[str, Any], str]] = []
    today = lifecycle.vn_day(now)
    all_facts = await card_facts(session, shop_id, rows)
    maybe = [cid for cid, (f, _) in all_facts.items() if lifecycle.overdue_close_due(f, now)]
    filling = await _cards_with_open_fill(session, shop_id, maybe)  # one query, only if due
    for cid, (facts, meta) in all_facts.items():
        action = lifecycle.close_reason_due(facts, today)
        if action is None and cid in maybe and cid not in filling:
            action = _CLOSE_OVERDUE
        if action is None and lifecycle.overdue_due(facts, today):
            action = lifecycle.STATE_OVERDUE
        if action is None:
            continue
        method = method_of(cards[cid])
        target = action if action == lifecycle.STATE_OVERDUE else lifecycle.STATE_CLOSED
        try:
            lifecycle.check_transition(method, lifecycle.derive(facts, today, method).state, target)
        except ProposalError as exc:
            logger.warning(
                "lifecycle_sweep_refused", extra={"card_id": str(cid), "why": exc.detail}
            )
            continue
        due.append((cid, meta, action))
    return due


def _count(actions: Sequence[str]) -> SweepCounts:
    return SweepCounts(
        overdue=sum(a == lifecycle.STATE_OVERDUE for a in actions),
        closed_inconclusive=sum(a == lifecycle.CLOSED_INCONCLUSIVE for a in actions),
        closed_finished=sum(a == lifecycle.CLOSED_FINISHED for a in actions),
        closed_overdue=sum(a == _CLOSE_OVERDUE for a in actions),
    )


async def preview(session: AsyncSession, shop_id: uuid.UUID, *, now: datetime) -> SweepCounts:
    """Count-only dry run: what :func:`sweep` would mark and close now. Writes nothing."""
    moment = lifecycle.utc_naive(now)
    return _count([a for _, _, a in await _due(session, shop_id, moment)])


async def sweep(session: AsyncSession, shop_id: uuid.UUID, *, now: datetime) -> SweepCounts:
    """Mark quá hạn and close the due cards; flushes, never commits. Idempotent. A close cancels
    the card's queued fill jobs (a running fill finishes, L10); a quá hạn card's jobs only wait
    (``fill_queue._servable_card_jobs``), so a re-plan serves them again."""
    from juli_backend.services.shopee_recommendations import fill_queue, store

    moment = lifecycle.utc_naive(now)
    today = lifecycle.vn_day(moment)
    due = await _due(session, shop_id, moment)
    done: list[str] = []
    for cid, meta, action in due:
        if action == lifecycle.STATE_OVERDUE:
            marker, patch = "mark_overdue", lifecycle.mark_overdue(meta, today)
        else:
            reason = lifecycle.CLOSED_OVERDUE if action == _CLOSE_OVERDUE else action
            marker, patch = "close", lifecycle.mark_closed(meta, reason, moment)
        # ETL-R5: the marker move on the decision row first (``states.MARKERS``); a refusal
        # skips the card as a refused lifecycle move does, and writes nothing
        try:
            await decisions.writer.mark(session, shop_id, cid, marker, patch=patch)
        except decisions.states.IllegalTransition as exc:
            logger.warning("lifecycle_sweep_refused", extra={"card_id": str(cid), "why": str(exc)})
            continue
        if marker == "close":
            await fill_queue.cancel_queued_jobs(session, shop_id, cid, now=moment)
        await store.set_meta(session, shop_id, cid, patch)
        done.append(action)
    await session.flush()
    return _count(done)


#: the L11 fields of a card outside the lifecycle (draft, sent, withdrawn, expired, ...)
NO_STATE: dict[str, Any] = {
    "state": None,
    "state_label": None,
    "state_since": None,
    "closed_at": None,
    "closed_reason": None,
    "can_replan": False,
}


def api_fields(
    entry: tuple[lifecycle.CardFacts, dict[str, Any]] | None, today: date, kind: str | None
) -> dict[str, Any]:
    """L11: ``state``, ``state_label``, ``state_since``, ``closed_at``, ``closed_reason``,
    ``can_replan`` of one card (``entry`` from :func:`card_facts`; ``None`` = outside it)."""
    if entry is None:
        return dict(NO_STATE)
    from juli_backend.services.shopee_recommendations import kinds

    facts = entry[0]
    method = kinds.write_method(kind) if kind else lifecycle.METHOD_CONNECTOR_NON_NATIVE
    return lifecycle.derive(facts, today, method).fields(facts)
