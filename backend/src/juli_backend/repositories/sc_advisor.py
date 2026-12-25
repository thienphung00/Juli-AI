"""The Seller Centre advisor tables (SCA-B1, migration 165): the ONE writer file of all five.

One-writer rule (C12): every INSERT / UPDATE / DELETE of ``sc_keyword_snapshots``,
``sc_competitor_products``, ``sc_competitor_matches``, ``sc_competitor_facts`` and
``sc_read_log`` lives in this file. ``services/ingest/sc_advisor.py`` (the Connector's posts and
the drift reports) and the sample shop (``services/sample_shop/sc_advisor.py``) call it; they
decide what to write, this file only writes it.

The tenant tables (``shop_id``) are written as the caller's role in the shop's scope (RLS
``shop_id = app_current_shop_id()``). The two shared tables (no ``shop_id``: public
marketplace data, D568) are Ops-only like ``market_listing_snapshots``: their statements run in
a short :func:`ops_role` block. Nothing here commits.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

from sqlalchemy import delete, func
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.ops_access import ops_role
from juli_backend.models.platform_data import ITEM_LEVEL_VARIATION
from juli_backend.models.sc_advisor import (
    ScCompetitorFact,
    ScCompetitorMatch,
    ScCompetitorProduct,
    ScKeywordSnapshot,
    ScReadLog,
)
from juli_backend.models.shopee_profit import PlatformItemSnapshot
from juli_backend.repositories._base import SessionRepo, ShopScopedRepo

#: Outcomes that count as "read" for the due list (spec §6.3): a refused or drifted read does not.
GOOD_OUTCOMES = ("ok", "empty")


def _insert(session: AsyncSession) -> Any:
    if session.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        return pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert

    return sqlite_insert


class ScKeywordSnapshotsRepo(ShopScopedRepo[ScKeywordSnapshot]):
    _model = ScKeywordSnapshot

    async def upsert_week(self, shop_id: uuid.UUID, values: Sequence[dict[str, Any]]) -> int:
        """Insert each keyword of one read; a row of the same shop, category, keyword and read
        week is updated by a read at least as new (restate (c)). Returns the rows given."""
        if not values:
            return 0
        insert = _insert(self._session)
        stmt = insert(ScKeywordSnapshot).values([{**v, "shop_id": shop_id} for v in values])
        stmt = stmt.on_conflict_do_update(
            index_elements=["shop_id", "l1_cat_id", "keyword", "read_week"],
            set_={
                c: stmt.excluded[c]
                for c in (
                    "l1_cat_name",
                    "rank",
                    "search_cnt",
                    "score",
                    "read_on",
                    "collected_at",
                    "raw_extra",
                    "source_version",
                    "updated_at",
                )
            },
            where=ScKeywordSnapshot.collected_at <= stmt.excluded.collected_at,
        )
        await self._session.execute(stmt)
        return len(values)

    async def for_week(self, shop_id: uuid.UUID, read_week: date) -> list[ScKeywordSnapshot]:
        return await self._all(
            self._scoped(shop_id, ScKeywordSnapshot.read_week == read_week).order_by(
                ScKeywordSnapshot.l1_cat_id, ScKeywordSnapshot.rank
            )
        )


class ScCompetitorMatchesRepo(ShopScopedRepo[ScCompetitorMatch]):
    _model = ScCompetitorMatch

    async def replace_week(
        self,
        shop_id: uuid.UUID,
        own_item_id: str,
        read_week: date,
        values: Sequence[dict[str, Any]],
    ) -> int:
        """The own product's matches of ``read_week`` become ``values`` (at most 5, the caller
        checked): a same-week re-read replaces the week's set, so the week never holds more."""
        week = self._scoped(
            shop_id,
            ScCompetitorMatch.own_item_id == own_item_id,
            ScCompetitorMatch.read_week == read_week,
        ).with_only_columns(ScCompetitorMatch.id)
        await self._session.execute(
            delete(ScCompetitorMatch).where(ScCompetitorMatch.id.in_(week.scalar_subquery()))
        )
        if values:
            insert = _insert(self._session)
            await self._session.execute(
                insert(ScCompetitorMatch).values(
                    [
                        {
                            **v,
                            "shop_id": shop_id,
                            "own_item_id": own_item_id,
                            "read_week": read_week,
                        }
                        for v in values
                    ]
                )
            )
        return len(values)


class ScReadLogRepo(ShopScopedRepo[ScReadLog]):
    _model = ScReadLog

    async def add_many(self, shop_id: uuid.UUID, values: Sequence[dict[str, Any]]) -> int:
        """Append one log row per read (append-only: never updated or deleted)."""
        if not values:
            return 0
        insert = _insert(self._session)
        await self._session.execute(
            insert(ScReadLog).values(
                [{"id": uuid.uuid4(), **v, "shop_id": shop_id} for v in values]
            )
        )
        return len(values)

    async def last_good_reads(
        self, shop_id: uuid.UUID
    ) -> dict[tuple[str, str | None, str], datetime]:
        """``{(dataset, own item id or None, outcome): newest read_at}`` over the ``ok`` /
        ``empty`` reads. One query for both datasets (the due list's only read of this table)."""
        stmt = (
            self._scoped(shop_id, ScReadLog.outcome.in_(GOOD_OUTCOMES))
            .with_only_columns(
                ScReadLog.dataset,
                ScReadLog.own_item_id,
                ScReadLog.outcome,
                func.max(ScReadLog.read_at),
            )
            .group_by(ScReadLog.dataset, ScReadLog.own_item_id, ScReadLog.outcome)
        )
        rows = (await self._session.execute(stmt)).all()
        return {(dataset, item, outcome): at for dataset, item, outcome, at in rows}

    async def has_read_at(self, shop_id: uuid.UUID, dataset: str, read_at: datetime) -> bool:
        return await self._exists(
            self._scoped(shop_id, ScReadLog.dataset == dataset, ScReadLog.read_at == read_at)
        )


class ScCompetitorsRepo(SessionRepo):
    """The two shared (public lane) tables; every statement runs as ``juli_ops``."""

    async def upsert_products(self, values: Sequence[dict[str, Any]]) -> None:
        """Insert each listing once; rewrite it only when its ``detail_hash`` changed (D565). A
        field the new read lacks never clears a stored one."""
        if not values:
            return
        insert = _insert(self._session)
        stmt = insert(ScCompetitorProduct).values(list(values))
        stmt = stmt.on_conflict_do_update(
            index_elements=["competitor_shop_id", "competitor_item_id"],
            set_={
                "title": func.coalesce(stmt.excluded.title, ScCompetitorProduct.title),
                "image_hash": func.coalesce(
                    stmt.excluded.image_hash, ScCompetitorProduct.image_hash
                ),
                "detail_hash": stmt.excluded.detail_hash,
                "last_changed_on": stmt.excluded.last_changed_on,
                "updated_at": stmt.excluded.updated_at,
            },
            where=ScCompetitorProduct.detail_hash != stmt.excluded.detail_hash,
        )
        async with ops_role(self._session):
            await self._session.execute(stmt)

    async def add_facts(self, values: Sequence[dict[str, Any]]) -> None:
        """One fact row per listing and read day; the day's first read is kept."""
        if not values:
            return
        insert = _insert(self._session)
        stmt = (
            insert(ScCompetitorFact)
            .values(list(values))
            .on_conflict_do_nothing(
                index_elements=["competitor_shop_id", "competitor_item_id", "collected_on"]
            )
        )
        async with ops_role(self._session):
            await self._session.execute(stmt)


class ScOwnItemsRepo(ShopScopedRepo[PlatformItemSnapshot]):
    """Read only: the shop's own Shopee items as their newest item-level snapshot says."""

    _model = PlatformItemSnapshot

    async def newest_item_snapshots(
        self, shop_id: uuid.UUID, seen_since: datetime
    ) -> list[tuple[str, datetime, str | None, list[str]]]:
        """``(item_id, captured_at, status, category_path)`` of each item-level snapshot seen
        (captured or confirmed) since ``seen_since``, newest capture first per item. One query."""
        seen = func.coalesce(
            PlatformItemSnapshot.last_confirmed_at, PlatformItemSnapshot.captured_at
        )
        stmt = (
            self._scoped(
                shop_id,
                PlatformItemSnapshot.platform == "shopee",
                PlatformItemSnapshot.variation_id == ITEM_LEVEL_VARIATION,
                seen >= seen_since,
            )
            .with_only_columns(
                PlatformItemSnapshot.item_id,
                PlatformItemSnapshot.captured_at,
                PlatformItemSnapshot.status,
                PlatformItemSnapshot.category_path,
            )
            .order_by(PlatformItemSnapshot.item_id, PlatformItemSnapshot.captured_at.desc())
        )
        rows = (await self._session.execute(stmt)).all()
        return [(i, at, status, list(path or [])) for i, at, status, path in rows]


__all__ = [
    "GOOD_OUTCOMES",
    "ScCompetitorMatchesRepo",
    "ScCompetitorsRepo",
    "ScKeywordSnapshotsRepo",
    "ScOwnItemsRepo",
    "ScReadLogRepo",
]
