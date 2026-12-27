"""``market_product_groups`` read by item id (SCA-U1, D671 Q1): the groups an item sits in.

The market price block drops a Cạnh Tranh match whose product group is already in its pool;
the group of an item is read from the gold rows that list it in ``sellers[].items``. Public
lane, no ``shop_id``: the repository extends :class:`SessionRepo` and the caller runs it under
``ops_role`` (the gold tables are Ops-only, migration 166). It borrows the session and never
commits. The one writer of the table is ``features/market/services/market_gold.py``.

The item filter runs in SQL so a lookup reads only the groups that hold one of the ids, not a
whole window of groups: ``jsonb_array_elements`` on Postgres, ``json_each`` on SQLite (tests).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection
from datetime import date

from sqlalchemy import bindparam, select, text
from sqlalchemy.sql.elements import TextClause

from juli_backend.features.market.models.market import MarketProductGroup
from juli_backend.repositories._base import SessionRepo

_HOLDS_ITEM_PG = (
    "EXISTS (SELECT 1 FROM jsonb_array_elements(market_product_groups.sellers) AS s(seller), "
    "jsonb_array_elements_text(COALESCE(s.seller -> 'items', '[]'::jsonb)) AS i(item) "
    "WHERE i.item IN :ids)"
)
_HOLDS_ITEM_SQLITE = (
    "EXISTS (SELECT 1 FROM json_each(market_product_groups.sellers) AS s, "
    "json_each(s.value, '$.items') AS i WHERE i.value IN :ids)"
)


class MarketGroupsReadRepo(SessionRepo):
    def _holds_item(self) -> TextClause:
        is_pg = self._session.get_bind().dialect.name == "postgresql"
        clause = text(_HOLDS_ITEM_PG if is_pg else _HOLDS_ITEM_SQLITE)
        return clause.bindparams(bindparam("ids", expanding=True))

    async def group_keys_by_item(
        self, item_ids: Collection[str], *, platform: str, since: date
    ) -> dict[str, frozenset[str]]:
        """``{item id: the group keys it sits in}`` over the groups of days >= ``since`` (one
        query). An id in no group is absent."""
        wanted = {str(i) for i in item_ids}
        if not wanted:
            return {}
        stmt = (
            select(MarketProductGroup.group_key, MarketProductGroup.sellers)
            .where(
                MarketProductGroup.platform == platform,
                MarketProductGroup.day >= since,
                self._holds_item(),
            )
            .params(ids=sorted(wanted))
        )
        found: dict[str, set[str]] = defaultdict(set)
        for group_key, sellers in (await self._session.execute(stmt)).all():
            for seller in sellers or []:
                for item in seller.get("items") or []:
                    if str(item) in wanted:
                        found[str(item)].add(group_key)
        return {item: frozenset(keys) for item, keys in found.items()}


__all__ = ["MarketGroupsReadRepo"]
