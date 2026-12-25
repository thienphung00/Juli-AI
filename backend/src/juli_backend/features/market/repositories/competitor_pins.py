"""``shop_competitor_pins``: a shop's pins and removals on its competitor list (ETL-I2, D494).

Client lane, tenant-direct: the caller runs these statements inside the shop's scope
(``with_shop_scope``), as ``juli_app``; RLS (161 SELECT / INSERT, 163 UPDATE) keeps every
other shop out. It borrows the session and never commits (``repositories/_base.py``).

One row per (shop, platform, competitor shop, item); ``platform_item_id`` NULL is the whole
competitor shop. Setting the same competitor again changes that row's ``action`` in place
(pin <-> remove): the upsert targets 161's unique expression index on
``coalesce(platform_item_id, '')`` by inference, not by a constraint name (t1 verifier F6).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.features.market.models.market import (
    COMPETITOR_PIN,
    COMPETITOR_REMOVE,
    ShopCompetitorPin,
)
from juli_backend.repositories._base import ShopScopedRepo, utc_now_naive

#: The unique key of 161 (``uq_shop_competitor_pins_key``), in its index order.
_KEY = ("shop_id", "platform", "platform_shop_id", text("coalesce(platform_item_id, '')"))


@dataclass(frozen=True)
class CompetitorOverrides:
    """A shop's overrides for t3's competitor list: pins always stay, removals are left out."""

    pins: list[ShopCompetitorPin]
    removals: list[ShopCompetitorPin]


class CompetitorPinsRepo(ShopScopedRepo[ShopCompetitorPin]):
    _model = ShopCompetitorPin

    async def find(
        self,
        shop_id: uuid.UUID,
        *,
        platform: str,
        platform_shop_id: str,
        platform_item_id: str | None,
    ) -> ShopCompetitorPin | None:
        """The shop's entry for this competitor shop (or item), or ``None``."""
        item = (
            ShopCompetitorPin.platform_item_id.is_(None)
            if platform_item_id is None
            else ShopCompetitorPin.platform_item_id == platform_item_id
        )
        return await self._one_or_none(
            self._scoped(
                shop_id,
                ShopCompetitorPin.platform == platform,
                ShopCompetitorPin.platform_shop_id == platform_shop_id,
                item,
            )
        )

    async def set_action(
        self,
        *,
        shop_id: uuid.UUID,
        platform: str,
        platform_shop_id: str,
        platform_item_id: str | None,
        action: str,
        set_by: uuid.UUID | None,
    ) -> ShopCompetitorPin:
        """Pin or remove one competitor for one shop: insert, or flip the stored row in place."""
        if action not in (COMPETITOR_PIN, COMPETITOR_REMOVE):
            raise ValueError(f"unknown competitor action {action!r}")
        now = utc_now_naive()
        values = {
            "id": uuid.uuid4(),
            "shop_id": shop_id,
            "platform": platform,
            "platform_shop_id": platform_shop_id,
            "platform_item_id": platform_item_id,
            "action": action,
            "set_by": set_by,
            "created_at": now,
            "updated_at": now,
        }
        stmt = _insert(self._session)(ShopCompetitorPin).values(values)
        stmt = stmt.on_conflict_do_update(
            index_elements=list(_KEY),
            set_={"action": action, "set_by": set_by, "updated_at": now},
        )
        await self._session.execute(stmt)
        row = await self.find(
            shop_id,
            platform=platform,
            platform_shop_id=platform_shop_id,
            platform_item_id=platform_item_id,
        )
        if row is None:  # RLS hid the row it just wrote: the scope is not this shop
            raise LookupError("competitor pin not visible in this shop's scope")
        await self._session.refresh(row)
        return row

    async def competitor_overrides(
        self, shop_id: uuid.UUID, platform: str = "shopee"
    ) -> CompetitorOverrides:
        """The shop's pins and removals on one platform, oldest first (t3's input)."""
        rows = await self._all(
            self._scoped(shop_id, ShopCompetitorPin.platform == platform).order_by(
                ShopCompetitorPin.created_at, ShopCompetitorPin.id
            )
        )
        return CompetitorOverrides(
            pins=[r for r in rows if r.action == COMPETITOR_PIN],
            removals=[r for r in rows if r.action == COMPETITOR_REMOVE],
        )


def _insert(session: AsyncSession) -> Any:
    if session.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        return pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert

    return sqlite_insert


__all__ = ["CompetitorOverrides", "CompetitorPinsRepo"]
