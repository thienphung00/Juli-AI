"""Reads of the one card table for the W5 surfaces (D708 ask 5): the Quyết định page, Ops
proposals and Chat cards. Every other reader stays on the legacy tables until W6.

A shop reads ``decision_cards`` only once it is **mirrored**: every ``shop_proposals`` row of
the shop has its ``decision_cards`` row (the ``decisions_backfill`` chain step copies the old
ones; the writer mirrors every new one). Until then the surface keeps its legacy read, so a
deploy before the backfill reaches a shop never shows it an empty board. A shop with a legacy
TikTok proposal (D395 fence: never mirrored in W5) stays on the legacy read.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from typing import Any

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.card_events import EVENT_PROPOSED, CardEvent
from juli_backend.models.decision_cards import DecisionCard
from juli_backend.models.shop_proposals import ShopProposal

#: newest first; cards made in one run share ``created_at`` (the legacy read left their order to
#: the heap), so the later code, then the id, breaks the tie
_NEWEST_FIRST = (
    DecisionCard.created_at.desc(),
    DecisionCard.code.desc().nulls_last(),
    DecisionCard.id,
)
#: ``withdrawn.reason_code`` of a card that expired unanswered (``store.EXPIRED_REASON``)
EXPIRED_REASON = "expired"


async def mirrored(session: AsyncSession, shop_id: uuid.UUID) -> bool:
    """Every legacy card of the shop has its ``decision_cards`` row."""
    missing = await session.scalar(
        select(ShopProposal.id)
        .where(
            ShopProposal.shop_id == shop_id,
            ~exists().where(DecisionCard.id == ShopProposal.id),
        )
        .limit(1)
    )
    return missing is None


async def shopee_cards(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    statuses: Sequence[str] | None = None,
    cycle: str | None = None,
) -> list[DecisionCard]:
    """The shop's Shopee recommendation cards, newest first: the rows that had an
    ``action_cards`` row (``workflow_key`` set), as ``store.list_cards`` joined on it."""
    stmt = select(DecisionCard).where(
        DecisionCard.shop_id == shop_id,
        DecisionCard.platform == "shopee",
        DecisionCard.workflow_key.is_not(None),
    )
    if statuses:
        stmt = stmt.where(DecisionCard.status.in_(list(statuses)))
    if cycle:
        stmt = stmt.where(DecisionCard.cycle == cycle)
    return list((await session.scalars(stmt.order_by(*_NEWEST_FIRST))).all())


async def cycle_cards(
    session: AsyncSession, shop_id: uuid.UUID, cycle: str | None = None
) -> list[DecisionCard]:
    """Every card of the shop (optionally one cycle), newest first (Ops proposals)."""
    stmt = select(DecisionCard).where(DecisionCard.shop_id == shop_id)
    if cycle:
        stmt = stmt.where(DecisionCard.cycle == cycle)
    return list((await session.scalars(stmt.order_by(*_NEWEST_FIRST))).all())


async def card(
    session: AsyncSession, shop_id: uuid.UUID, card_id: uuid.UUID
) -> DecisionCard | None:
    return await session.scalar(
        select(DecisionCard).where(DecisionCard.id == card_id, DecisionCard.shop_id == shop_id)
    )


async def card_by_code(session: AsyncSession, shop_id: uuid.UUID, code: str) -> DecisionCard | None:
    return await session.scalar(
        select(DecisionCard).where(DecisionCard.shop_id == shop_id, DecisionCard.code == code)
    )


async def proposed_payloads(
    session: AsyncSession, shop_id: uuid.UUID, card_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, dict[str, Any]]:
    """The frozen ``proposed`` payload of each card (``card_events``), as stored."""
    ids = list(card_ids)
    if not ids:
        return {}
    events = await session.scalars(
        select(CardEvent).where(
            CardEvent.shop_id == shop_id,
            CardEvent.event_type == EVENT_PROPOSED,
            CardEvent.card_id.in_(ids),
        )
    )
    return {e.card_id: dict(e.payload) for e in events.all() if e.card_id is not None}


async def expired_ids(session: AsyncSession, shop_id: uuid.UUID) -> set[str]:
    """Ids of the shop's Shopee cards that expired unanswered."""
    rows = await session.scalars(
        select(DecisionCard.id).where(
            DecisionCard.shop_id == shop_id,
            DecisionCard.workflow_key.is_not(None),
            DecisionCard.status == "withdrawn",
            DecisionCard.withdrawn_reason == EXPIRED_REASON,
        )
    )
    return {str(i) for i in rows.all()}
