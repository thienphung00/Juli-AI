"""Where the W5 surfaces read a Shopee card from (ETL-R5, D708 ask 5).

The Quyết định page (``service.list_cards`` / ``card_detail``), Ops (the same routes and
``ops_proposals``) and Chat (``analytics_agent``) read through here. A shop that is mirrored
(``domains.decisions.reader.mirrored``) reads ``decision_cards``; any other keeps the legacy
read of ``store`` (``shop_proposals`` + ``action_cards``). Both give the same contract as
``store.list_cards`` / ``card_payload`` / ``card_meta(s)`` / ``expired_card_ids``: a row with the
proposal's attribute names (``id``, ``status``, ``item_id``, ``product_queue``, ``code`` ...)
and the frozen payload with its stored results laid over.

Rows from here are for reading. A write goes through ``domains.decisions.writer``.
"""

from __future__ import annotations

import copy
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.domains.decisions import facade as decisions_facade
from juli_backend.services.shopee_recommendations import result_store, store


@dataclass(frozen=True)
class Source:
    """One shop's card source, decided once per request."""

    shop_id: uuid.UUID
    decisions: bool

    async def list_cards(
        self,
        session: AsyncSession,
        *,
        statuses: Sequence[str] | None = None,
        cycle: str | None = None,
    ) -> list[tuple[Any, dict[str, Any]]]:
        if not self.decisions:
            return await store.list_cards(session, self.shop_id, statuses=statuses, cycle=cycle)
        rows = await decisions_facade.reader.shopee_cards(
            session, self.shop_id, statuses=statuses, cycle=cycle
        )
        payloads = await decisions_facade.reader.proposed_payloads(
            session, self.shop_id, [r.id for r in rows]
        )
        return [
            (r, result_store.apply(copy.deepcopy(payloads[r.id]), dict(r.meta or {})))
            for r in rows
            if r.id in payloads
        ]

    async def row(self, session: AsyncSession, card_id: uuid.UUID) -> Any | None:
        if not self.decisions:
            from sqlalchemy import select

            from juli_backend.models.shop_proposals import ShopProposal

            return await session.scalar(
                select(ShopProposal).where(
                    ShopProposal.id == card_id, ShopProposal.shop_id == self.shop_id
                )
            )
        return await decisions_facade.reader.card(session, self.shop_id, card_id)

    async def card_payload(
        self, session: AsyncSession, card_id: uuid.UUID
    ) -> dict[str, Any] | None:
        if not self.decisions:
            return await store.card_payload(session, self.shop_id, card_id)
        row = await decisions_facade.reader.card(session, self.shop_id, card_id)
        payloads = await decisions_facade.reader.proposed_payloads(session, self.shop_id, [card_id])
        if row is None or card_id not in payloads:
            return None
        return result_store.apply(copy.deepcopy(payloads[card_id]), dict(row.meta or {}))

    async def card_meta(self, session: AsyncSession, card_id: uuid.UUID) -> dict[str, Any]:
        if not self.decisions:
            return await store.card_meta(session, self.shop_id, card_id)
        row = await decisions_facade.reader.card(session, self.shop_id, card_id)
        return {} if row is None else dict(row.meta or {})

    async def card_metas(
        self, session: AsyncSession, rows: Iterable[Any]
    ) -> dict[uuid.UUID, dict[str, Any]]:
        """``card_meta`` of rows this source returned (no query on the decisions read)."""
        got = list(rows)
        if not self.decisions:
            return await store.card_metas(session, self.shop_id, [r.id for r in got])
        return {r.id: dict(r.meta or {}) for r in got}

    async def expired_card_ids(self, session: AsyncSession) -> set[str]:
        if not self.decisions:
            return await store.expired_card_ids(session, self.shop_id)
        return await decisions_facade.reader.expired_ids(session, self.shop_id)


async def source(session: AsyncSession, shop_id: uuid.UUID) -> Source:
    return Source(
        shop_id=shop_id, decisions=await decisions_facade.reader.mirrored(session, shop_id)
    )
