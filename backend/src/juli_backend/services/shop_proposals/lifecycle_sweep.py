"""D375 / D387 / D175 / D221: the daily lifecycle step of the Shopee cards, and the card facts the
API reads its ``state`` fields from.

Each run, per shop (``daily_generation.run_shop``, its own SAVEPOINT):

* an approved card whose planned window ended without an execution is marked quá hạn
  (``overdue_since``): its product is free again, its history stays, nothing is cancelled;
* a card still unconfirmed 7 days after its window ended closes as "Không kết luận" (D387);
* a measured card closes 14 days after its measurement ended (D175 / D221).

Idempotent: a marked or closed card is never marked again. :func:`preview` counts the same
without writing (the coordinator's dry run, ``dryrun_job.py``).
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.shop_proposals import STATUS_APPROVED, STATUS_EXECUTED, STATUS_MEASURED
from juli_backend.services.shop_proposals import lifecycle

#: the statuses the lifecycle reads (draft / sent / withdrawn cards are outside it)
LIFECYCLE_STATUSES = (STATUS_APPROVED, STATUS_EXECUTED, STATUS_MEASURED)


@dataclass(frozen=True)
class SweepCounts:
    overdue: int = 0
    closed_inconclusive: int = 0
    closed_finished: int = 0

    @property
    def closed(self) -> int:
        return self.closed_inconclusive + self.closed_finished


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
) -> dict[uuid.UUID, tuple[lifecycle.CardFacts, dict[str, Any]]]:
    """Facts (and raw metadata) for the lifecycle cards among ``rows`` (``store.list_cards``)."""
    from juli_backend.services.shopee_recommendations import service, store, verification

    mine = [(p, c) for p, c in rows if p.status in LIFECYCLE_STATUSES]
    if not mine:
        return {}
    executed = [p.id for p, _ in mine if p.status != STATUS_APPROVED]
    clocks = await verification.clocks(session, shop_id, executed) if executed else {}
    measured = await service.measurement_states(session, shop_id, executed)
    out: dict[uuid.UUID, tuple[lifecycle.CardFacts, dict[str, Any]]] = {}
    for p, card in mine:
        meta = await store.card_meta(session, shop_id, p.id)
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


async def _due(
    session: AsyncSession, shop_id: uuid.UUID, today: date
) -> list[tuple[uuid.UUID, dict[str, Any], str]]:
    """``(card id, meta, action)`` for each card the rules move today; action is ``overdue`` or a
    closed reason."""
    from juli_backend.services.shopee_recommendations import store

    rows = await store.list_cards(session, shop_id, statuses=list(LIFECYCLE_STATUSES))
    due: list[tuple[uuid.UUID, dict[str, Any], str]] = []
    for cid, (facts, meta) in (await card_facts(session, shop_id, rows)).items():
        reason = lifecycle.close_reason_due(facts, today)
        if reason is not None:
            due.append((cid, meta, reason))
        elif lifecycle.overdue_due(facts, today):
            due.append((cid, meta, lifecycle.STATE_OVERDUE))
    return due


def _count(actions: Sequence[str]) -> SweepCounts:
    return SweepCounts(
        overdue=sum(a == lifecycle.STATE_OVERDUE for a in actions),
        closed_inconclusive=sum(a == lifecycle.CLOSED_INCONCLUSIVE for a in actions),
        closed_finished=sum(a == lifecycle.CLOSED_FINISHED for a in actions),
    )


async def preview(session: AsyncSession, shop_id: uuid.UUID, *, now: datetime) -> SweepCounts:
    """Count-only dry run: what :func:`sweep` would mark and close now. Writes nothing."""
    today = lifecycle.vn_day(lifecycle.utc_naive(now))
    return _count([a for _, _, a in await _due(session, shop_id, today)])


async def sweep(session: AsyncSession, shop_id: uuid.UUID, *, now: datetime) -> SweepCounts:
    """Mark quá hạn and close the due cards; flushes, never commits. Idempotent."""
    from juli_backend.services.shopee_recommendations import store

    moment = lifecycle.utc_naive(now)
    today = lifecycle.vn_day(moment)
    due = await _due(session, shop_id, today)
    for cid, meta, action in due:
        if action == lifecycle.STATE_OVERDUE:
            patch = lifecycle.mark_overdue(meta, today)
        else:
            patch = lifecycle.mark_closed(meta, action, moment)
        await store.set_meta(session, shop_id, cid, patch)
    await session.flush()
    return _count([a for _, _, a in due])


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
