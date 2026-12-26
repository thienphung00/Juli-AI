"""A fixture that sets a legacy card state directly (``p.status = ...``, ``update(ShopProposal)``)
also sets the card's ``decision_cards`` row (ETL-R5).

In the product every legacy move goes through its one writer, which calls
``domains.decisions`` for the same move, so the two rows never differ. A fixture that skips the
writer to build a state quickly leaves the decision row behind; once a shop's every card has its
row the surfaces read that row (``card_source``), so the fixture calls :func:`follow_legacy`
after its direct write and the shop is in the state the writers would have left. Test-only: the
product never copies a legacy row onto a decision row.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.decision_cards import DecisionCard
from juli_backend.models.shop_proposals import ShopProposal

#: the legacy columns a fixture sets directly, copied as they are
FIELDS = ("status", "product_queue", "lever_plan_id", "planned_start", "sent_at", "updated_at")


async def follow_legacy(session: AsyncSession, card_ids: Iterable[uuid.UUID]) -> None:
    """Copy each legacy card's directly-set columns onto its decision row (no row: nothing)."""
    ids = list(card_ids)
    await session.flush()
    for p in (await session.scalars(select(ShopProposal).where(ShopProposal.id.in_(ids)))).all():
        await session.refresh(p)
        row = await session.get(DecisionCard, p.id)
        if row is None:
            continue
        for name in FIELDS:
            setattr(row, name, getattr(p, name))
    await session.flush()


async def follow_shop(session: AsyncSession, shop_id: uuid.UUID) -> None:
    """:func:`follow_legacy` for every card of the shop."""
    ids = await session.scalars(select(ShopProposal.id).where(ShopProposal.shop_id == shop_id))
    await follow_legacy(session, list(ids))
