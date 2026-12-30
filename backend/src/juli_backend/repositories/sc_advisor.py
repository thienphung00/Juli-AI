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

Readers of the shared tables (SCA-M1, D671): :meth:`ScCompetitorsRepo.fact_read_days` and
:meth:`ScCompetitorsRepo.newest_facts` serve the market gold writer. They read only the two
shared tables, never ``sc_competitor_matches`` (per shop): gold has no shop (D568), so what it
reads must not depend on which shop's chain runs.

Readers for the market price block (SCA-U1, D671 Q2): :meth:`ScCompetitorMatchesRepo.newest_week`
reads one own product's matches of its newest read week in the shop's scope (the caller's role:
RLS), and :meth:`ScCompetitorsRepo.newest_facts_for` the newest fact and title of those listings
(``ops_role``). One query each.

Reader for Chat (SCA-U2, C15): :meth:`ScKeywordSnapshotsRepo.newest_read` reads the shop's
keyword rows of its newest read week (one query, the shop's scope).
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import delete, func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.ops_access import ops_role
from juli_backend.models.sc_advisor import (
    ScCompetitorFact,
    ScCompetitorMatch,
    ScCompetitorProduct,
    ScKeywordSnapshot,
    ScReadLog,
)
from juli_backend.repositories._base import SessionRepo, ShopScopedRepo

#: Outcomes that count as "read" for the due list (spec §6.3): a refused or drifted read does not.
GOOD_OUTCOMES = ("ok", "empty")


def _insert(session: AsyncSession) -> Any:
    if session.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        return pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert

    return sqlite_insert


@dataclass(frozen=True)
class CompetitorFact:
    """One competitor listing's newest read fact in a window, with its stored title. Prices in
    micro-units as read (``core.money.micro_to_vnd`` converts at the reader)."""

    shop_id: str
    item_id: str
    collected_on: date
    title: str | None
    price: int | None
    price_min: int | None
    price_max: int | None
    units_sold: int | None
    created_at: datetime


def detail_hash(title: str | None, image: str | None) -> str:
    """A listing's details as one hash (D565: the listing is rewritten only when it changes)."""
    canonical = json.dumps({"title": title, "image": image}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


class ScKeywordSnapshotsRepo(ShopScopedRepo[ScKeywordSnapshot]):
    _model = ScKeywordSnapshot

    async def replace_week(
        self,
        shop_id: uuid.UUID,
        read_week: date,
        read_at: datetime,
        values: Sequence[dict[str, Any]],
    ) -> int:
        """One Top Từ Khóa read becomes the shop's keyword set of ``read_week`` (restate (c)). A
        read carries the shop's whole category set (its top 3), so the week's older rows are all
        deleted, categories absent from this read included: a week never holds more than one
        read's 90 rows (C18), even when the top categories change mid-week. A week that already
        holds a NEWER read is left alone (a late, stale post). Returns the rows written."""
        if not values:
            return 0
        newer = self._scoped(
            shop_id,
            ScKeywordSnapshot.read_week == read_week,
            ScKeywordSnapshot.collected_at > read_at,
        )
        if await self._exists(newer):
            return 0
        kept = list(values)
        week = self._scoped(shop_id, ScKeywordSnapshot.read_week == read_week).with_only_columns(
            ScKeywordSnapshot.id
        )
        await self._session.execute(
            delete(ScKeywordSnapshot).where(ScKeywordSnapshot.id.in_(week.scalar_subquery()))
        )
        insert = _insert(self._session)
        stmt = insert(ScKeywordSnapshot).values([{**v, "shop_id": shop_id} for v in kept])
        # a keyword twice in one read keeps its last row (the delete above cleared the week)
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
        return len(kept)

    async def for_week(self, shop_id: uuid.UUID, read_week: date) -> list[ScKeywordSnapshot]:
        return await self._all(
            self._scoped(shop_id, ScKeywordSnapshot.read_week == read_week).order_by(
                ScKeywordSnapshot.l1_cat_id, ScKeywordSnapshot.rank
            )
        )

    async def newest_read(self, shop_id: uuid.UUID) -> list[ScKeywordSnapshot]:
        """The shop's keyword rows of its newest read week, per category in ``rank`` order (one
        query; none = ``[]``). Scoped to the shop (and RLS); an older week is never returned
        (SCA-U2, C15)."""
        newest = (
            self._scoped(shop_id)
            .with_only_columns(func.max(ScKeywordSnapshot.read_week))
            .scalar_subquery()
        )
        return await self._all(
            self._scoped(shop_id, ScKeywordSnapshot.read_week == newest).order_by(
                ScKeywordSnapshot.l1_cat_id,
                ScKeywordSnapshot.rank,
                ScKeywordSnapshot.keyword,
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

    async def newest_week(self, shop_id: uuid.UUID, own_item_id: str) -> list[ScCompetitorMatch]:
        """The own product's matches of its newest read week, best rank first (one query; none
        = ``[]``). Read as the caller's role in the shop's scope: the table is per shop (RLS),
        so only this shop's matches can come back (SCA-U1, D671 Q2)."""
        own = ScCompetitorMatch.own_item_id == own_item_id
        newest = (
            self._scoped(shop_id, own)
            .with_only_columns(func.max(ScCompetitorMatch.read_week))
            .scalar_subquery()
        )
        return await self._all(
            self._scoped(shop_id, own, ScCompetitorMatch.read_week == newest).order_by(
                ScCompetitorMatch.rank, ScCompetitorMatch.competitor_item_id
            )
        )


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

    async def newest_outcome(
        self, shop_id: uuid.UUID, dataset: str, own_item_id: str | None
    ) -> str | None:
        """The outcome of the shop's newest read of ``dataset`` for ``own_item_id`` (any
        outcome), or ``None`` when no read is logged (one query; SCA-U1, U1-A4)."""
        stmt = (
            self._scoped(
                shop_id, ScReadLog.dataset == dataset, ScReadLog.own_item_id == own_item_id
            )
            .with_only_columns(ScReadLog.outcome)
            .order_by(ScReadLog.read_at.desc(), ScReadLog.created_at.desc())
            .limit(1)
        )
        return await self._session.scalar(stmt)

    async def has_read_at(self, shop_id: uuid.UUID, dataset: str, read_at: datetime) -> bool:
        return await self._exists(
            self._scoped(shop_id, ScReadLog.dataset == dataset, ScReadLog.read_at == read_at)
        )


class ScCompetitorsRepo(SessionRepo):
    """The two shared (public lane) tables; every statement runs as ``juli_ops``."""

    async def upsert_products(self, values: Sequence[dict[str, Any]]) -> None:
        """Insert each listing once; rewrite it only when its details changed (D565). A field the
        new read lacks never clears a stored one: the read is merged with the stored listing
        first and the hash is taken over the merged details, so ``detail_hash`` always matches
        the stored title and image (one read of the stored rows, then one upsert)."""
        if not values:
            return
        keys = [(v["competitor_shop_id"], v["competitor_item_id"]) for v in values]
        async with ops_role(self._session):
            stored = {
                (shop, item): (title, image)
                for shop, item, title, image in (
                    await self._session.execute(
                        select(
                            ScCompetitorProduct.competitor_shop_id,
                            ScCompetitorProduct.competitor_item_id,
                            ScCompetitorProduct.title,
                            ScCompetitorProduct.image_hash,
                        ).where(
                            tuple_(
                                ScCompetitorProduct.competitor_shop_id,
                                ScCompetitorProduct.competitor_item_id,
                            ).in_(keys)
                        )
                    )
                ).all()
            }
            merged = []
            for v, key in zip(values, keys, strict=True):
                old_title, old_image = stored.get(key, (None, None))
                title = v["title"] if v["title"] is not None else old_title
                image = v["image_hash"] if v["image_hash"] is not None else old_image
                merged.append(
                    {
                        **v,
                        "title": title,
                        "image_hash": image,
                        "detail_hash": detail_hash(title, image),
                    }
                )
            insert = _insert(self._session)
            stmt = insert(ScCompetitorProduct).values(merged)
            stmt = stmt.on_conflict_do_update(
                index_elements=["competitor_shop_id", "competitor_item_id"],
                set_={
                    c: stmt.excluded[c]
                    for c in ("title", "image_hash", "detail_hash", "last_changed_on", "updated_at")
                },
                where=ScCompetitorProduct.detail_hash != stmt.excluded.detail_hash,
            )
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

    async def fact_read_days(self, since: date, until: date) -> dict[date, datetime]:
        """``{read day: newest created_at}`` of the facts read in [since, until] (one query)."""
        stmt = (
            select(ScCompetitorFact.collected_on, func.max(ScCompetitorFact.created_at))
            .where(
                ScCompetitorFact.collected_on >= since,
                ScCompetitorFact.collected_on <= until,
            )
            .group_by(ScCompetitorFact.collected_on)
        )
        async with ops_role(self._session):
            rows = (await self._session.execute(stmt)).all()
        return {day: created for day, created in rows if created is not None}

    async def newest_facts(self, start: date, end: date) -> list[CompetitorFact]:
        """The newest fact per competitor listing read in [start, end], with the listing's
        title (none stored = ``None``), sorted by (shop id, item id)."""
        fact, product = ScCompetitorFact, ScCompetitorProduct
        stmt = (
            select(fact, product.title)
            .outerjoin(
                product,
                (product.competitor_shop_id == fact.competitor_shop_id)
                & (product.competitor_item_id == fact.competitor_item_id),
            )
            .where(fact.collected_on >= start, fact.collected_on <= end)
        )
        async with ops_role(self._session):
            rows = (await self._session.execute(stmt)).all()
        newest: dict[tuple[str, str], CompetitorFact] = {}
        for row, title in rows:
            key = (row.competitor_shop_id, row.competitor_item_id)
            held = newest.get(key)
            if held is None or (row.collected_on, row.created_at) > (
                held.collected_on,
                held.created_at,
            ):
                newest[key] = _fact(row, title)
        return [newest[k] for k in sorted(newest)]

    async def newest_facts_for(
        self, keys: Sequence[tuple[str, str]], *, until: date
    ) -> dict[tuple[str, str], CompetitorFact]:
        """``{(shop id, item id): its newest fact read on or before until}`` with the listing's
        title, for the given listings only (one query; SCA-U1). A listing with no fact is
        absent."""
        if not keys:
            return {}
        fact, product = ScCompetitorFact, ScCompetitorProduct
        stmt = (
            select(fact, product.title)
            .outerjoin(
                product,
                (product.competitor_shop_id == fact.competitor_shop_id)
                & (product.competitor_item_id == fact.competitor_item_id),
            )
            .where(
                tuple_(fact.competitor_shop_id, fact.competitor_item_id).in_(
                    list(dict.fromkeys(keys))
                ),
                fact.collected_on <= until,
            )
        )
        async with ops_role(self._session):
            rows = (await self._session.execute(stmt)).all()
        newest: dict[tuple[str, str], CompetitorFact] = {}
        for row, title in rows:
            key = (row.competitor_shop_id, row.competitor_item_id)
            held = newest.get(key)
            if held is None or (row.collected_on, row.created_at) > (
                held.collected_on,
                held.created_at,
            ):
                newest[key] = _fact(row, title)
        return newest


def _fact(row: ScCompetitorFact, title: str | None) -> CompetitorFact:
    return CompetitorFact(
        shop_id=row.competitor_shop_id,
        item_id=row.competitor_item_id,
        collected_on=row.collected_on,
        title=title,
        price=row.price,
        price_min=row.price_min,
        price_max=row.price_max,
        units_sold=row.units_sold,
        created_at=row.created_at,
    )


__all__ = [
    "GOOD_OUTCOMES",
    "CompetitorFact",
    "ScCompetitorMatchesRepo",
    "ScCompetitorsRepo",
    "ScKeywordSnapshotsRepo",
    "ScReadLogRepo",
]
