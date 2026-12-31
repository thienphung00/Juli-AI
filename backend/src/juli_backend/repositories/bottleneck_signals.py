"""ETL-B4: the one writer of ``bottleneck_signals`` (module cards, L4).

Thin, per ``_base.py``: it borrows the caller's session, never commits, and every read and
write is scoped to one shop. What a row holds is decided by the caller
(``jobs/bottleneck_signals``: the rows are ``run_engine``'s output, nothing recomputed); this
module replaces the rows of one (shop, window, end day) and reads them back.

Readers (ETL-B5): :meth:`BottleneckSignalsRepo.latest_judged` (the newest judged end day of a
window) and :meth:`BottleneckSignalsRepo.signals` (its ranked signal rows), behind the one read
service ``services/bottleneck_signals``.

- :meth:`BottleneckSignalsRepo.replace` is the ONLY write path to the table (a test scans the
  tree for a second): DELETE the key's rows, then INSERT the new set, in the caller's
  transaction. A Postgres transaction-scoped advisory lock on the key serialises two writers of
  the same key (the chain step and the deploy backfill on the newest end day), so the second
  one's DELETE sees the first one's committed rows instead of failing on the unique key.
- No UPDATE path (no UPDATE grant or policy, migration 172).
- ``unless_version``: the deploy backfill's re-check of the stamp under the lock (verify F3).
- The row set the caller passes includes its one ``judged`` marker row, so the marker is written
  and replaced in the same DELETE + INSERT as the rest.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from sqlalchemy import delete, insert, text

from juli_backend.models.bottleneck_signals import STATUS_JUDGED, STATUS_SIGNAL, BottleneckSignal
from juli_backend.repositories._base import ShopScopedRepo

#: the advisory-lock name of one (shop, window, end day) (``hashtext`` of it)
LOCK_PREFIX = "bottleneck_signals:"
#: rows per INSERT: well under the driver's bind-parameter cap
CHUNK = 500


class BottleneckSignalsRepo(ShopScopedRepo[BottleneckSignal]):
    _model = BottleneckSignal

    # ``replace``'s DELETE carries a literal ``BottleneckSignal.shop_id == shop_id`` filter (a
    # bulk DELETE is not ``select(self._model)``); it is listed in
    # ``tests/unit/test_code_standard_exemplars.py`` (SANCTIONED_HAND_WRITTEN_FILTERS).

    async def rows(
        self, shop_id: uuid.UUID, window_days: int, end_day: date
    ) -> list[BottleneckSignal]:
        """The stored rows of one (shop, window, end day), signals by rank first."""
        stmt = self._scoped(
            shop_id,
            BottleneckSignal.window_days == window_days,
            BottleneckSignal.end_day == end_day,
        ).order_by(
            BottleneckSignal.rank.is_(None),
            BottleneckSignal.rank,
            BottleneckSignal.level,
            BottleneckSignal.item_id,
            BottleneckSignal.metric,
        )
        return await self._all(stmt)

    async def latest_judged(self, shop_id: uuid.UUID, window_days: int) -> BottleneckSignal | None:
        """The ``judged`` marker of the newest end day written for (shop, window), or ``None``
        when the step never judged it (ETL-B5: the readers' "not judged" state). An end day with
        rows but no marker is not judged and never chosen."""
        stmt = (
            self._scoped(
                shop_id,
                BottleneckSignal.window_days == window_days,
                BottleneckSignal.status == STATUS_JUDGED,
            )
            .order_by(BottleneckSignal.end_day.desc())
            .limit(1)
        )
        return await self._one_or_none(stmt)

    async def signals(
        self,
        shop_id: uuid.UUID,
        window_days: int,
        end_day: date,
        *,
        level: str | None = None,
        item_id: str | None = None,
    ) -> list[BottleneckSignal]:
        """The ``signal`` rows of one (shop, window, end day) in the engine's rank order,
        optionally of one level and / or one item (``SHOP_ITEM`` for the shop level)."""
        criteria = [
            BottleneckSignal.window_days == window_days,
            BottleneckSignal.end_day == end_day,
            BottleneckSignal.status == STATUS_SIGNAL,
        ]
        if level is not None:
            criteria.append(BottleneckSignal.level == level)
        if item_id is not None:
            criteria.append(BottleneckSignal.item_id == item_id)
        stmt = self._scoped(shop_id, *criteria).order_by(
            BottleneckSignal.rank, BottleneckSignal.level, BottleneckSignal.item_id
        )
        return await self._all(stmt)

    async def has_version(
        self, shop_id: uuid.UUID, window_days: int, end_day: date, engine_version: str
    ) -> bool:
        """The key holds a row this engine version wrote (the backfill's stamp)."""
        return await self._exists(
            self._scoped(
                shop_id,
                BottleneckSignal.window_days == window_days,
                BottleneckSignal.end_day == end_day,
                BottleneckSignal.engine_version == engine_version,
            )
        )

    async def replace(
        self,
        shop_id: uuid.UUID,
        window_days: int,
        end_day: date,
        rows: Sequence[Mapping[str, Any]],
        *,
        unless_version: str | None = None,
    ) -> int | None:
        """Delete the rows of (shop, window, end day) and insert ``rows`` (no commit). Returns
        the rows written, or ``None`` when ``unless_version`` is given and the key already
        holds a row of it: checked under the key's lock, in this transaction, so a writer that
        committed between the caller's earlier check and this call is never overwritten."""
        await self._lock(shop_id, window_days, end_day)
        if unless_version is not None and await self.has_version(
            shop_id, window_days, end_day, unless_version
        ):
            return None
        await self._session.execute(
            delete(BottleneckSignal).where(
                BottleneckSignal.shop_id == shop_id,
                BottleneckSignal.window_days == window_days,
                BottleneckSignal.end_day == end_day,
            )
        )
        values = [
            {
                **r,
                "id": uuid.uuid4(),
                "shop_id": shop_id,
                "window_days": window_days,
                "end_day": end_day,
            }
            for r in rows
        ]
        for i in range(0, len(values), CHUNK):
            await self._session.execute(insert(BottleneckSignal), values[i : i + CHUNK])
        return len(values)

    async def _lock(self, shop_id: uuid.UUID, window_days: int, end_day: date) -> None:
        """Hold the key's lock until the transaction ends (Postgres; SQLite has one writer)."""
        if self._session.get_bind().dialect.name != "postgresql":
            return
        key = f"{LOCK_PREFIX}{shop_id}:{window_days}:{end_day.isoformat()}"
        await self._session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": key})


__all__ = ["CHUNK", "LOCK_PREFIX", "BottleneckSignalsRepo"]
