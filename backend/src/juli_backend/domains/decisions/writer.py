"""The one writer of ``decision_cards``, ``decision_plans`` and ``decision_plan_cards`` (ETL-R5).

Until R6 drops them (W6), this module also writes the legacy mirror rows of every card it
writes (Q272): ``shop_proposals`` (the change and its status) and the Shopee ``action_cards``
row (status ``shopee_reco``, the card metadata). A caller makes ONE call per card write; the
mirror follows the authoritative ``decision_cards`` row and never leads it
(``test_writer_mirror`` checks the legacy rows equal the authoritative row after every
transition).

* :func:`create_card` -- a new card (``store.save_card``), not key-enforced.
* :func:`create_bottleneck_card` -- the bottleneck engine's new card: the ONLY path that writes
  ``key_enforced = true`` (D714), so the D690 key index binds it.
* :func:`transition` -- one named status move of ``states.TRANSITIONS``.
* :func:`mark` -- the lifecycle markers (``mark_overdue`` / ``replan`` / ``close``).
* :func:`set_meta` -- a card-metadata patch; the typed marker columns are read from it.
* :func:`set_fields` -- the non-status fields later writers move (queue place, start, code).
* :func:`mirror_existing` / :func:`mirror_plan` -- the backfill's copy of a legacy card / plan.

Everything runs on the caller's session under the shop's scope and never commits. TikTok cards
are not written here in W5 (D395 fence): ``platform`` is always ``shopee``.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.domains.decisions import states
from juli_backend.models.decision_cards import DecisionCard, DecisionPlan, DecisionPlanCard
from juli_backend.models.models import ActionCard, Shop
from juli_backend.models.shop_proposals import ShopProposal
from juli_backend.models.shopee_plans import ShopRecoPlan, ShopRecoPlanCard

#: ``action_cards.status`` of a Shopee card (``store.CARD_STATUS``)
LEGACY_CARD_STATUS = "shopee_reco"
PLATFORM_SHOPEE = "shopee"
#: the card metadata's lifecycle block (``lifecycle.META_KEY``)
LIFECYCLE_KEY = "lifecycle"
#: fields :func:`set_fields` may move, each mirrored onto ``shop_proposals``
MOVABLE_FIELDS: frozenset[str] = frozenset(
    {"product_queue", "planned_start", "code", "lever_plan_id", "sent_at", "supersedes_id"}
)


class CardNotFound(LookupError):
    pass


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
    action_subject_type: str = "shop"
    action_subject_id: str = ""
    priority: int = 0
    title: str = ""
    description: str = ""
    recommendation_payload: str = "{}"
    meta: dict[str, Any] = field(default_factory=dict)


def metric_of(card: Mapping[str, Any]) -> str | None:
    """The registry metric id a card payload moves; ``none`` (no target metric) is None."""
    key = (card.get("metric") or {}).get("key") if isinstance(card.get("metric"), Mapping) else None
    return None if not key or key == "none" else str(key)[:64]


async def _business_id(session: AsyncSession, shop_id: uuid.UUID) -> uuid.UUID | None:
    return await session.scalar(select(Shop.business_id).where(Shop.id == shop_id))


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


async def create_card(
    session: AsyncSession, new: NewCard, *, existing: ShopProposal | None = None
) -> DecisionCard:
    """Write a new ``draft`` card: the ``decision_cards`` row and its legacy mirror (the
    ``action_cards`` row; the ``shop_proposals`` row unless ``existing`` -- the proposal
    ADR-118's ``revise`` already created with this id -- takes the code). Reco-engine,
    manual and Chat cards: never key-enforced (D714)."""
    return await _create(session, new, existing=existing, key_enforced=False)


async def create_bottleneck_card(session: AsyncSession, new: NewCard) -> DecisionCard:
    """The bottleneck engine's new card (S4's creation path, D714): key-enforced, so a second
    open card on its D690 key is refused by ``uq_decision_cards_open_engine_key``. Only an
    engine card with a metric qualifies (``ck_decision_cards_key_enforced``)."""
    if states.origin_of(new.origin) != states.ENGINE or new.metric is None:
        raise ValueError("a key-enforced card is an engine card with a metric")
    return await _create(session, new, existing=None, key_enforced=True)


async def _create(
    session: AsyncSession,
    new: NewCard,
    *,
    existing: ShopProposal | None,
    key_enforced: bool,
) -> DecisionCard:
    level = states.level_of(new.subject_type)
    item = new.item_id if level == states.LEVEL_PRODUCT else None
    row = DecisionCard(
        id=new.id,
        shop_id=new.shop_id,
        business_id=await _business_id(session, new.shop_id),
        platform=PLATFORM_SHOPEE,
        level=level,
        item_id=item,
        metric=new.metric,
        origin=states.origin_of(new.origin),
        key_enforced=key_enforced,
        status=existing.status if existing is not None else states.DRAFT,
        cycle=new.cycle,
        kind=new.kind,
        subject_type=new.subject_type,
        subject_label=new.subject_label,
        change_before=new.change_before,
        change_after=new.change_after,
        reason=new.reason,
        revision=existing.revision if existing is not None else 1,
        supersedes_id=existing.supersedes_id if existing is not None else new.supersedes_id,
        proposed_by_staff_id=new.staff_id,
        code=new.code,
        # a revision keeps what ``revise`` gave its proposal (the queue place, start, sent time)
        product_queue=existing.product_queue if existing is not None else new.product_queue,
        planned_start=existing.planned_start if existing is not None else None,
        sent_at=existing.sent_at if existing is not None else None,
        lever_plan_id=existing.lever_plan_id if existing is not None else None,
        workflow_key=new.workflow_key,
        priority=new.priority,
        title=new.title,
        meta=dict(new.meta),
        created_at=new.now,
        updated_at=new.now,
    )
    _typed_markers(row)
    session.add(row)
    session.add(
        ActionCard(
            id=new.id,
            shop_id=new.shop_id,
            workflow_key=new.workflow_key,
            subject_type=new.action_subject_type,
            subject_id=new.action_subject_id,
            revision=1,
            priority=new.priority,
            severity="info",
            title=new.title,
            description=new.description,
            recommendation_payload=new.recommendation_payload,
            status=LEGACY_CARD_STATUS,
            metadata_json=json.dumps(new.meta),
            computed_at=new.now,
        )
    )
    if existing is not None:
        existing.code = new.code
    else:
        session.add(
            ShopProposal(
                id=new.id,
                shop_id=new.shop_id,
                platform=PLATFORM_SHOPEE,
                cycle=new.cycle,
                kind=new.kind,
                subject_type=new.subject_type,
                item_id=item,
                subject_label=new.subject_label,
                change_before=new.change_before,
                change_after=new.change_after,
                reason=new.reason,
                status=states.DRAFT,
                revision=1,
                supersedes_id=new.supersedes_id,
                code=new.code,
                product_queue=new.product_queue,
                proposed_by_staff_id=new.staff_id,
                created_at=new.now,
                updated_at=new.now,
            )
        )
    return row


async def _load(
    session: AsyncSession, shop_id: uuid.UUID, card_id: uuid.UUID
) -> tuple[DecisionCard, ShopProposal | None, ActionCard | None]:
    row = await session.scalar(
        select(DecisionCard).where(DecisionCard.id == card_id, DecisionCard.shop_id == shop_id)
    )
    if row is None:
        raise CardNotFound(str(card_id))
    proposal = await session.scalar(
        select(ShopProposal).where(ShopProposal.id == card_id, ShopProposal.shop_id == shop_id)
    )
    action = await session.scalar(
        select(ActionCard).where(ActionCard.id == card_id, ActionCard.shop_id == shop_id)
    )
    return row, proposal, action


async def transition(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    name: str,
    *,
    now: datetime,
    to: str | None = None,
) -> DecisionCard:
    """One named status move; an illegal one raises :class:`states.IllegalTransition` and
    writes nothing. The ``shop_proposals`` mirror takes the same status."""
    row, proposal, _ = await _load(session, shop_id, card_id)
    states.check_open(name, closed=row.closed_at is not None)
    dst = states.target(name, row.status, to=to)
    row.status = dst
    row.updated_at = now
    if name == "send":
        row.sent_at = now
    if proposal is not None:
        proposal.status = dst
        proposal.updated_at = now
        if name == "send":
            proposal.sent_at = now
    await session.flush()
    return row


async def set_meta(
    session: AsyncSession, shop_id: uuid.UUID, card_id: uuid.UUID, patch: Mapping[str, Any]
) -> DecisionCard:
    """Patch the card metadata (top-level keys, as ``store.set_meta``) on the card and its
    ``action_cards`` mirror; the typed marker columns are re-read from it."""
    row, _, action = await _load(session, shop_id, card_id)
    meta = dict(row.meta or {})
    meta.update(patch)
    row.meta = meta
    _typed_markers(row)
    if action is not None:
        action.metadata_json = json.dumps(meta)
    await session.flush()
    return row


async def mark(
    session: AsyncSession,
    shop_id: uuid.UUID,
    card_id: uuid.UUID,
    name: str,
    *,
    patch: Mapping[str, Any],
) -> DecisionCard:
    """A lifecycle marker move (``states.MARKERS``): checked against the card's status and
    markers, then written as the ``lifecycle`` metadata ``patch`` the caller built with
    ``lifecycle.mark_overdue`` / ``replan_patch`` / ``mark_closed``."""
    row, _, _ = await _load(session, shop_id, card_id)
    states.check_marker(
        name, row.status, overdue=row.overdue_since is not None, closed=row.closed_at is not None
    )
    return await set_meta(session, shop_id, card_id, patch)


async def set_fields(
    session: AsyncSession, shop_id: uuid.UUID, card_id: uuid.UUID, *, now: datetime, **fields: Any
) -> DecisionCard:
    unknown = set(fields) - MOVABLE_FIELDS
    if unknown:
        raise ValueError(f"not movable here: {sorted(unknown)}")
    row, proposal, _ = await _load(session, shop_id, card_id)
    for name, value in fields.items():
        setattr(row, name, value)
        if proposal is not None:
            setattr(proposal, name, value)
    row.updated_at = now
    if proposal is not None:
        proposal.updated_at = now
    await session.flush()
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


async def mirror_plan(
    session: AsyncSession,
    plan: ShopRecoPlan,
    cards: list[ShopRecoPlanCard],
    *,
    business_id: uuid.UUID | None,
) -> DecisionPlan:
    """The ``decision_plans`` row of a legacy plan and its ``decision_plan_cards`` (the same
    ids; ``card_id`` = the legacy ``proposal_id``, already mirrored)."""
    row = DecisionPlan(
        id=plan.id,
        shop_id=plan.shop_id,
        business_id=business_id,
        status=plan.status,
        code=plan.code,
        as_of=plan.as_of,
        window_days=plan.window_days,
        product_windows=dict(plan.product_windows or {}),
        planned_date=plan.planned_date,
        created_by=dict(plan.created_by or {}),
        confirmed_by=plan.confirmed_by,
        acknowledged_breaches=plan.acknowledged_breaches,
        cut_measurements=plan.cut_measurements,
        aggregate=plan.aggregate,
        created_at=plan.created_at,
        updated_at=plan.updated_at,
        confirmed_at=plan.confirmed_at,
        executed_at=plan.executed_at,
    )
    session.add(row)
    await session.flush()
    for c in cards:
        session.add(
            DecisionPlanCard(
                id=c.id,
                shop_id=c.shop_id,
                business_id=business_id,
                plan_id=plan.id,
                card_id=c.proposal_id,
                chosen_version=c.chosen_version,
                inputs=dict(c.inputs or {}),
                prior_status=c.prior_status,
                position=c.position,
                added_by=dict(c.added_by or {}),
                acknowledged_breaches=c.acknowledged_breaches,
                added_at=c.added_at,
                removed_at=c.removed_at,
            )
        )
    return row
