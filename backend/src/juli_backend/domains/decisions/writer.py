"""The one writer of ``decision_cards``, ``decision_plans`` and ``decision_plan_cards`` (ETL-R5).

It writes those three tables and nothing else (D684 rule 5; t1's one-writer gate). The legacy
tables keep their own one writer until R6 drops them (W6): ``shop_proposals`` is written by
``services/shop_proposals/cycle.py``, the Shopee ``action_cards`` row by
``shopee_recommendations.store`` (and the result / stale writers), ``shop_reco_plans*`` by the
plans service. Each of those calls the function here for the same move, so the authoritative
row follows every legacy write (Q272's proof: ``test_legacy_hooks`` checks the two agree after
every move).

* :func:`create_card` -- a new card (``store.save_card``'s one call), never key-enforced.
* :func:`create_bottleneck_card` -- the bottleneck engine's new card: the ONLY path that writes
  ``key_enforced = true`` (D714), so the D690 key index binds it.
* :func:`refresh_bottleneck_card` / :func:`move_bottleneck_card` -- ETL-B5 card sync on an
  engine card (no legacy row): its numbers in place, and a named status move (send, withdraw
  with a reason) checked against ``states``.
* :func:`mirror_new` -- a card made outside the board (``cycle.create`` / ``revise``), as manual.
* :func:`transition` -- one named status move of ``states.TRANSITIONS``. It checks the move on
  the legacy row's status before the legacy writer moves it (an illegal one raises
  ``states.IllegalTransition``; ``cycle`` answers 409), then moves the card if it is mirrored.
* :func:`measure` -- ``executed`` -> ``measured`` with the legacy statement's own guard.
* :func:`set_fields` -- the non-status fields (queue place, start, code, plan).
* :func:`follow_meta` / :func:`mark` -- the card metadata (the typed marker columns are read
  from it); ``mark`` checks a lifecycle marker first.
* :func:`mirror_existing` / :func:`mirror_plan` -- the backfill's copy of a legacy card / plan;
  ``mirror_plan`` also keeps a mirrored plan in step with the plans service.

A card with no ``decision_cards`` row yet (its shop is not backfilled) is left to the backfill:
every function but the creators is then a no-op after its check, and the shop keeps the legacy
read (``reader.mirrored``). Everything runs on the caller's session under the shop's scope and
never commits. TikTok cards are not written here in W5 (D395 fence).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.domains.decisions import states
from juli_backend.models.decision_cards import DecisionCard, DecisionPlan, DecisionPlanCard
from juli_backend.models.models import ActionCard, Shop
from juli_backend.models.shop_proposals import ShopProposal
from juli_backend.models.shopee_plans import ShopRecoPlan, ShopRecoPlanCard

PLATFORM_SHOPEE = "shopee"
#: the card metadata's lifecycle block (``lifecycle.META_KEY``)
LIFECYCLE_KEY = "lifecycle"
#: the bottleneck card sync's block in an engine card's metadata (ETL-B5: its numbers and clock)
ENGINE_KEY = "engine"
#: fields :func:`set_fields` may move
MOVABLE_FIELDS: frozenset[str] = frozenset(
    {"product_queue", "planned_start", "code", "lever_plan_id", "sent_at", "supersedes_id"}
)
#: moves that also stamp ``sent_at`` (the legacy writer does the same)
_STAMPS_SENT = frozenset({"send", "reopen_expired"})


@dataclass
class NewCard:
    """What a new card is written with. ``origin`` is the legacy value (``None`` = engine)."""

    id: uuid.UUID
    shop_id: uuid.UUID
    cycle: str
    kind: str
    subject_type: str
    item_id: str | None
    subject_label: str
    change_after: dict[str, Any]
    reason: str
    metric: str | None
    origin: str | None
    now: datetime
    change_before: dict[str, Any] = field(default_factory=dict)
    code: str | None = None
    product_queue: int | None = None
    supersedes_id: uuid.UUID | None = None
    staff_id: uuid.UUID | None = None
    # the folded ``action_cards`` fields
    workflow_key: str | None = None
    priority: int = 0
    title: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


def metric_of(card: Mapping[str, Any]) -> str | None:
    """The registry metric id a card payload moves; ``none`` (no target metric) is None."""
    key = (card.get("metric") or {}).get("key") if isinstance(card.get("metric"), Mapping) else None
    return None if not key or key == "none" else str(key)[:64]


async def _business_id(session: AsyncSession, shop_id: uuid.UUID) -> uuid.UUID | None:
    return await session.scalar(select(Shop.business_id).where(Shop.id == shop_id))


async def _row(
    session: AsyncSession, shop_id: uuid.UUID, card_id: uuid.UUID
) -> DecisionCard | None:
    return await session.scalar(
        select(DecisionCard).where(DecisionCard.id == card_id, DecisionCard.shop_id == shop_id)
    )


def _typed_markers(row: DecisionCard) -> None:
    """The typed columns follow the metadata (one source: the card's ``meta``)."""
    meta = row.meta or {}
    life = meta.get(LIFECYCLE_KEY) or {}
    row.overdue_since = (
        date.fromisoformat(str(life["overdue_since"])) if life.get("overdue_since") else None
    )
    row.closed_at = (
        datetime.fromisoformat(str(life["closed_at"])) if life.get("closed_at") else None
    )
    row.closed_reason = str(life["closed_reason"]) if life.get("closed_reason") else None
    reason = (meta.get("withdrawn") or {}).get("reason_code")
    row.withdrawn_reason = str(reason)[:32] if reason else None


# ------------------------------------------------------------------------------ new cards


async def create_card(
    session: AsyncSession, new: NewCard, *, existing: ShopProposal | None = None
) -> DecisionCard:
    """A new board card's ``decision_cards`` row (``store.save_card`` writes its legacy rows).
    ``existing``: the proposal ADR-118's ``revise`` already created with this id (its row,
    from :func:`mirror_new`, takes the card's fields). Reco-engine, manual and Chat cards:
    never key-enforced (D714)."""
    return await _create(session, new, existing=existing, key_enforced=False)


async def create_bottleneck_card(session: AsyncSession, new: NewCard) -> DecisionCard:
    """The bottleneck engine's new card (S4's creation path, D714): key-enforced, so a second
    open card on its D690 key is refused by ``uq_decision_cards_open_engine_key``. Only an
    engine card with a metric qualifies (``ck_decision_cards_key_enforced``)."""
    if states.origin_of(new.origin) != states.ENGINE or new.metric is None:
        raise ValueError("a key-enforced card is an engine card with a metric")
    return await _create(session, new, existing=None, key_enforced=True)


def _bottleneck_row(row: DecisionCard | None, name: str) -> DecisionCard:
    """A card the bottleneck card sync may move: an open key-enforced engine card."""
    if row is None:
        raise LookupError("decision card not found")
    if not row.key_enforced or row.origin != states.ENGINE:
        raise states.IllegalTransition(f"{name}: not a bottleneck engine card")
    states.check_open(name, closed=row.closed_at is not None)
    return row


async def refresh_bottleneck_card(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    *,
    block: Mapping[str, Any],
    now: datetime,
) -> DecisionCard:
    """ETL-B5 rule 6: the engine card's numbers, updated in place (one card per key, never a
    second): ``block`` replaces the card's :data:`ENGINE_KEY` metadata whole. Status unchanged."""
    row = _bottleneck_row(await _row(session, shop_id, card_id), "refresh")
    meta = dict(row.meta or {})
    meta[ENGINE_KEY] = json.loads(json.dumps(dict(block), default=str))
    row.meta = meta
    row.updated_at = now
    return row


async def move_bottleneck_card(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    name: str,
    *,
    now: datetime,
    reason_code: str | None = None,
) -> str:
    """One named status move (``states.TRANSITIONS``) on an engine card that has no legacy row
    (card sync's: ``send``; ``withdraw`` with ``reason_code`` expired / resolved /
    window_changed; and the seller's moves). A withdrawn card records its reason as the Shopee
    expiry does (``meta.withdrawn``, typed ``withdrawn_reason``). Returns the new status."""
    row = _bottleneck_row(await _row(session, shop_id, card_id), name)
    dst = states.target(name, row.status)
    row.status = dst
    row.updated_at = now
    if name in _STAMPS_SENT:
        row.sent_at = now
    if dst == states.WITHDRAWN:
        meta = dict(row.meta or {})
        meta["withdrawn"] = {
            "reason_code": reason_code or "other",
            "note": None,
            "by": "system",
            "at": now.isoformat(),
        }
        row.meta = meta
        _typed_markers(row)
    return dst


async def _create(
    session: AsyncSession,
    new: NewCard,
    *,
    existing: ShopProposal | None,
    key_enforced: bool,
) -> DecisionCard:
    level = states.level_of(new.subject_type)
    origin = states.origin_of(new.origin)
    row = await _row(session, new.shop_id, new.id) if existing is not None else None
    if row is None:
        row = DecisionCard(
            id=new.id,
            shop_id=new.shop_id,
            business_id=await _business_id(session, new.shop_id),
            platform=PLATFORM_SHOPEE,
            key_enforced=key_enforced,
            created_at=new.now,
        )
        session.add(row)
    # an ``existing`` row came from :func:`mirror_new` (never enforced) and stays so
    row.level = level
    row.item_id = new.item_id if level == states.LEVEL_PRODUCT else None
    row.metric = new.metric
    row.origin = origin
    row.status = existing.status if existing is not None else states.DRAFT
    row.cycle = new.cycle
    row.kind = new.kind
    row.subject_type = new.subject_type
    row.subject_label = new.subject_label
    row.change_before = new.change_before
    row.change_after = new.change_after
    row.reason = new.reason
    row.revision = existing.revision if existing is not None else 1
    row.supersedes_id = existing.supersedes_id if existing is not None else new.supersedes_id
    row.proposed_by_staff_id = new.staff_id
    row.code = new.code
    # a revision keeps what ``revise`` gave its proposal (the queue place, start, sent time)
    row.product_queue = existing.product_queue if existing is not None else new.product_queue
    row.planned_start = existing.planned_start if existing is not None else None
    row.sent_at = existing.sent_at if existing is not None else None
    row.lever_plan_id = existing.lever_plan_id if existing is not None else None
    row.workflow_key = new.workflow_key
    row.priority = new.priority
    row.title = new.title
    row.meta = dict(new.meta)
    row.updated_at = new.now
    _typed_markers(row)
    return row


async def mirror_new(session: AsyncSession, proposal: ShopProposal) -> DecisionCard | None:
    """A card made outside the board (``cycle.create``, ``cycle.revise``'s successor): its row,
    as a manual card with no metric. A board revision's ``store.save_card`` then fills the
    card's fields (:func:`create_card` with ``existing``). TikTok: nothing (D395)."""
    if not states.mirrors(proposal.platform):
        return None
    if await _row(session, proposal.shop_id, proposal.id) is not None:
        return None
    return await mirror_existing(
        session,
        proposal,
        None,
        metric=None,
        origin=states.MANUAL,
        business_id=await _business_id(session, proposal.shop_id),
    )


# ------------------------------------------------------------------------------ moves


async def transition(
    session: AsyncSession,
    proposal: ShopProposal,
    name: str,
    *,
    src: str,
    now: datetime | None,
    to: str | None = None,
    fields: Mapping[str, Any] | None = None,
) -> str:
    """One named status move. ``src`` is the legacy row's status before its writer moves it:
    an illegal move raises :class:`states.IllegalTransition` and writes nothing. A mirrored
    card then takes the status (and ``fields``, :data:`MOVABLE_FIELDS`); ``now`` None leaves
    ``updated_at`` as the legacy writer does. Returns the target status."""
    dst = states.target(name, src, to=to)
    if not states.mirrors(proposal.platform):
        return dst
    row = await _row(session, proposal.shop_id, proposal.id)
    if row is None:
        return dst
    _check_fields(fields or {})
    row.status = dst
    for key, value in (fields or {}).items():
        setattr(row, key, value)
    if now is not None:
        row.updated_at = now
        if name in _STAMPS_SENT:
            row.sent_at = now
    return dst


async def measure(session: AsyncSession, card_id: uuid.UUID, *, now: datetime) -> None:
    """``executed`` -> ``measured``; a card in any other status is left alone (the legacy
    statement's own guard, ``cycle.measure``)."""
    await session.execute(
        update(DecisionCard)
        .where(DecisionCard.id == card_id, DecisionCard.status == states.EXECUTED)
        .values(status=states.MEASURED, updated_at=now)
    )


def _check_fields(fields: Mapping[str, Any]) -> None:
    unknown = set(fields) - MOVABLE_FIELDS
    if unknown:
        raise ValueError(f"not movable here: {sorted(unknown)}")


async def set_fields(
    session: AsyncSession, proposal: ShopProposal, *, now: datetime | None = None, **fields: Any
) -> DecisionCard | None:
    """The non-status fields the legacy writer just set (``now`` None: ``updated_at`` stays)."""
    _check_fields(fields)
    if not states.mirrors(proposal.platform):
        return None
    row = await _row(session, proposal.shop_id, proposal.id)
    if row is None:
        return None
    for key, value in fields.items():
        setattr(row, key, value)
    if now is not None:
        row.updated_at = now
    return row


async def follow_meta(
    session: AsyncSession, shop_id: uuid.UUID, card_id: uuid.UUID, meta: Mapping[str, Any]
) -> DecisionCard | None:
    """The card metadata as its ``action_cards`` writer just stored it (whole, not a patch);
    the typed marker columns are re-read from it."""
    row = await _row(session, shop_id, card_id)
    if row is None:
        return None
    # stored as the ``action_cards`` writer serialised it (``default=str``): the two stay equal
    row.meta = json.loads(json.dumps(dict(meta), default=str))
    _typed_markers(row)
    return row


async def mark(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    name: str,
    *,
    patch: Mapping[str, Any],
) -> DecisionCard | None:
    """A lifecycle marker (``states.MARKERS``: ``mark_overdue`` / ``replan`` / ``close``) on a
    mirrored card: checked against its status and markers, then the ``lifecycle`` metadata
    ``patch`` (``lifecycle.mark_overdue`` / ``mark_closed``) laid over its metadata."""
    row = await _row(session, shop_id, card_id)
    if row is None:
        return None
    states.check_marker(
        name, row.status, overdue=row.overdue_since is not None, closed=row.closed_at is not None
    )
    meta = dict(row.meta or {})
    meta.update(patch)
    row.meta = meta
    _typed_markers(row)
    return row


# ------------------------------------------------------------------------------- backfill


def meta_of(action: ActionCard | None) -> dict[str, Any]:
    if action is None or not action.metadata_json:
        return {}
    got = json.loads(action.metadata_json)
    return got if isinstance(got, dict) else {}


async def mirror_existing(
    session: AsyncSession,
    proposal: ShopProposal,
    action: ActionCard | None,
    *,
    metric: str | None,
    origin: str,
    business_id: uuid.UUID | None,
) -> DecisionCard:
    """The ``decision_cards`` row of a legacy card (the backfill): the same id, status, markers
    and fields; no legacy row changes. ``origin`` is already mapped (``states.origin_of``)."""
    meta = meta_of(action)
    row = DecisionCard(
        id=proposal.id,
        shop_id=proposal.shop_id,
        business_id=business_id,
        platform=proposal.platform,
        level=states.level_of(proposal.subject_type),
        item_id=proposal.item_id,
        metric=metric,
        origin=origin,
        key_enforced=False,  # D714: a backfilled card is never key-enforced
        status=proposal.status,
        cycle=proposal.cycle,
        kind=proposal.kind,
        subject_type=proposal.subject_type,
        subject_label=proposal.subject_label,
        change_before=dict(proposal.change_before or {}),
        change_after=dict(proposal.change_after or {}),
        reason=proposal.reason,
        planned_start=proposal.planned_start,
        revision=proposal.revision,
        supersedes_id=proposal.supersedes_id,
        lever_plan_id=proposal.lever_plan_id,
        proposed_by_staff_id=proposal.proposed_by_staff_id,
        sent_at=proposal.sent_at,
        code=proposal.code,
        product_queue=proposal.product_queue,
        workflow_key=None if action is None else action.workflow_key,
        priority=None if action is None else action.priority,
        title=None if action is None else action.title,
        meta=meta,
        created_at=proposal.created_at,
        updated_at=proposal.updated_at,
    )
    _typed_markers(row)
    session.add(row)
    return row


_PLAN_FIELDS = (
    "status",
    "code",
    "as_of",
    "window_days",
    "planned_date",
    "confirmed_by",
    "acknowledged_breaches",
    "cut_measurements",
    "aggregate",
    "created_at",
    "updated_at",
    "confirmed_at",
    "executed_at",
)
_PLAN_CARD_FIELDS = (
    "chosen_version",
    "prior_status",
    "position",
    "acknowledged_breaches",
    "added_at",
    "removed_at",
)


async def mirror_plan(
    session: AsyncSession,
    plan: ShopRecoPlan,
    cards: Sequence[ShopRecoPlanCard],
    *,
    business_id: uuid.UUID | None = None,
) -> DecisionPlan | None:
    """The ``decision_plans`` row of a legacy plan and its ``decision_plan_cards`` (the same
    ids; ``card_id`` = the legacy ``proposal_id``): created, or brought in step after the plans
    service wrote the plan. A plan holding a card that is not mirrored yet is left to the
    backfill (its shop is not backfilled)."""
    ids = [c.proposal_id for c in cards]
    if ids:
        mirrored = set(
            await session.scalars(select(DecisionCard.id).where(DecisionCard.id.in_(ids)))
        )
        if mirrored != set(ids):
            return None
    row = await session.get(DecisionPlan, plan.id)
    if row is None:
        row = DecisionPlan(
            id=plan.id,
            shop_id=plan.shop_id,
            business_id=business_id
            if business_id is not None
            else await _business_id(session, plan.shop_id),
        )
        session.add(row)
    for key in _PLAN_FIELDS:
        setattr(row, key, getattr(plan, key))
    row.product_windows = dict(plan.product_windows or {})
    row.created_by = dict(plan.created_by or {})
    await session.flush()
    for c in cards:
        card = await session.get(DecisionPlanCard, c.id)
        if card is None:
            card = DecisionPlanCard(
                id=c.id, shop_id=c.shop_id, business_id=row.business_id, plan_id=plan.id
            )
            session.add(card)
        card.card_id = c.proposal_id
        card.inputs = dict(c.inputs or {})
        card.added_by = dict(c.added_by or {})
        for key in _PLAN_CARD_FIELDS:
            setattr(card, key, getattr(c, key))
    return row
