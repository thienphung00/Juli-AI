"""Reads of the one card table for the W5 surfaces (D708 ask 5): the Quyết định page, Ops
proposals and Chat cards. Every other reader stays on the legacy tables until W6.

A shop reads ``decision_cards`` only once it is **mirrored**: its read switch
(``decision_read_switches``) is set, which only a complete backfill whose card counts per status
match the legacy ones does (GAP-decision-read-switch, Q278 answer A). Until then the surface
keeps its legacy read, so a deploy before the backfill reaches a shop never shows it a partial
board. A shop with a legacy TikTok proposal (D395 fence: never mirrored in W5) never matches,
so it stays on the legacy read.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.domains.decisions import states, writer
from juli_backend.models.card_events import EVENT_PROPOSED, CardEvent
from juli_backend.models.decision_cards import DecisionCard, DecisionReadSwitch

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
    """The shop reads ``decision_cards``: its read switch is set (GAP-decision-read-switch).

    Only a complete, count-matched backfill sets it (``backfill.backfill_shop``); whether the
    rows exist decides nothing (the hooks give a new card its row long before)."""
    found = await session.scalar(
        select(DecisionReadSwitch.shop_id).where(DecisionReadSwitch.shop_id == shop_id)
    )
    return found is not None


#: ``meta[ENGINE][SHADOW]`` true = a hidden (shadow) engine card (D690): card sync wrote it on a
#: shop whose owner switch (``shop_rules.bottleneck_engine_on``, D853) is off; NOT the ETL-R5 read
#: switch below. Never on a seller screen, in Chat or in Ops: every reader here but
#: :func:`open_keyed_cards` drops it (``_visible``), Chat's SQL filters it, and the backfill
#: comparison leaves engine cards out (``backfill``).
ENGINE = writer.ENGINE_KEY
SHADOW = "shadow"


def is_shadow(card: DecisionCard) -> bool:
    """Is ``card`` a hidden (shadow) engine card (D690)?"""
    block = (card.meta or {}).get(ENGINE)
    return isinstance(block, dict) and block.get(SHADOW) is True


def _visible(rows: Iterable[DecisionCard]) -> list[DecisionCard]:
    """``rows`` without the hidden (shadow) engine cards: every reader a screen, Chat or Ops
    reads goes through this (D853 (4)); only card sync's own :func:`open_keyed_cards` sees them."""
    return [r for r in rows if not is_shadow(r)]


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
        DecisionCard.platform.in_(states.mirrored_platforms()),
        DecisionCard.workflow_key.is_not(None),
    )
    if statuses:
        stmt = stmt.where(DecisionCard.status.in_(list(statuses)))
    if cycle:
        stmt = stmt.where(DecisionCard.cycle == cycle)
    return _visible((await session.scalars(stmt.order_by(*_NEWEST_FIRST))).all())


async def cycle_cards(
    session: AsyncSession, shop_id: uuid.UUID, cycle: str | None = None
) -> list[DecisionCard]:
    """Every card of the shop (optionally one cycle), newest first (Ops proposals); hidden
    (shadow) engine cards left out (D853 (4): the Ops list cannot mark them)."""
    stmt = select(DecisionCard).where(DecisionCard.shop_id == shop_id)
    if cycle:
        stmt = stmt.where(DecisionCard.cycle == cycle)
    return _visible((await session.scalars(stmt.order_by(*_NEWEST_FIRST))).all())


async def card(
    session: AsyncSession, shop_id: uuid.UUID, card_id: uuid.UUID
) -> DecisionCard | None:
    """One card by id; None for a hidden (shadow) engine card."""
    row = await session.scalar(
        select(DecisionCard).where(DecisionCard.id == card_id, DecisionCard.shop_id == shop_id)
    )
    return None if row is None or is_shadow(row) else row


async def card_by_code(session: AsyncSession, shop_id: uuid.UUID, code: str) -> DecisionCard | None:
    """One card by code (Chat); None for a hidden (shadow) engine card."""
    row = await session.scalar(
        select(DecisionCard).where(DecisionCard.shop_id == shop_id, DecisionCard.code == code)
    )
    return None if row is None or is_shadow(row) else row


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
        select(DecisionCard).where(
            DecisionCard.shop_id == shop_id,
            DecisionCard.workflow_key.is_not(None),
            DecisionCard.status == "withdrawn",
            DecisionCard.withdrawn_reason == EXPIRED_REASON,
        )
    )
    return {str(r.id) for r in _visible(rows.all())}


async def open_keyed_cards(
    session: AsyncSession, shop_id: uuid.UUID, platform: str
) -> list[DecisionCard]:
    """The shop's open cards of one platform, every origin, with or without a metric: the
    bottleneck card sync's view of its engine cards and of the keys other cards hold (rule 6,
    rule 9, D690 (C): an old bottleneck card whose kind has no target metric, e.g.
    ``ads_purpose``, still holds the bottleneck it answered). Shadow cards included."""
    rows = await session.scalars(
        select(DecisionCard)
        .where(
            DecisionCard.shop_id == shop_id,
            DecisionCard.platform == platform,
            DecisionCard.status.in_(states.OPEN_STATUSES),
            DecisionCard.closed_at.is_(None),
        )
        .order_by(DecisionCard.created_at, DecisionCard.id)
    )
    return list(rows.all())
