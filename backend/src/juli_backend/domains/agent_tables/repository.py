"""ETL-G4: the one writer of the five agent tables (module metrics, L3; migration 170).

Thin, per ``repositories/_base.py``: it borrows the caller's session, never commits, and every
read and write is scoped to one shop (a literal ``Model.shop_id == shop_id`` on each statement:
four of the five tables are not the repository's ``_model``, and a bulk DELETE is not
``select(self._model)``). What a row holds is decided by ``compute``; this module reads the
stored rows of some days and replaces a day's rows (DELETE + INSERT: ``juli_app`` has no UPDATE
on these tables).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from typing import Any

from sqlalchemy import delete, insert, select

from juli_backend.domains.agent_tables.compute import (
    BASKET_MIX,
    ORDER_VALUE_BANDS,
    PACK_PRICES,
    PRODUCT_PAIRS,
    SALES_BY_HOUR,
)
from juli_backend.models.agent_tables import (
    BasketMixDaily,
    OrderValueBandDaily,
    PackPriceDaily,
    ProductPairDaily,
    SalesByHourDaily,
)
from juli_backend.models.platform_kernel import Shop
from juli_backend.repositories._base import ShopScopedRepo

#: rows per INSERT and days per ``IN (...)``: well under the driver's bind-parameter cap
CHUNK = 500
#: (model, table) of every agent table: the one list the reads and the writes walk (the grants
#: test resolves ``_replace``'s ``delete(model)`` through it)
WRITTEN = (
    (BasketMixDaily, BASKET_MIX),
    (OrderValueBandDaily, ORDER_VALUE_BANDS),
    (ProductPairDaily, PRODUCT_PAIRS),
    (SalesByHourDaily, SALES_BY_HOUR),
    (PackPriceDaily, PACK_PRICES),
)
MODELS: Mapping[str, type[Any]] = {table: model for model, table in WRITTEN}
#: the columns a write stamps by itself (a rewrite compares everything else, the version too)
META_COLUMNS = frozenset({"id", "shop_id", "built_at"})


def _chunks(values: Sequence[Any]) -> Iterable[Sequence[Any]]:
    for i in range(0, len(values), CHUNK):
        yield values[i : i + CHUNK]


def figures(model: type[Any], row: Any) -> dict[str, Any]:
    """A stored row's values without the write metadata (what a rewrite would change)."""
    return {
        c.name: getattr(row, c.name) for c in model.__table__.columns if c.name not in META_COLUMNS
    }


class AgentTablesRepo(ShopScopedRepo[BasketMixDaily]):
    _model = BasketMixDaily

    async def business_of(self, shop_id: uuid.UUID) -> uuid.UUID | None:
        """The shop's business, copied onto every row at write time (rule 5, D467)."""
        stmt = select(Shop.business_id).where(Shop.id == shop_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def stored(
        self, table: str, shop_id: uuid.UUID, days: Sequence[date]
    ) -> dict[date, list[dict[str, Any]]]:
        """The stored figures of one table for these days, by day."""
        model = MODELS[table]
        out: dict[date, list[dict[str, Any]]] = {}
        for chunk in _chunks(sorted(set(days))):
            stmt = select(model).where(model.shop_id == shop_id, model.day.in_(chunk))
            for row in (await self._session.execute(stmt)).scalars().all():
                out.setdefault(row.day, []).append(figures(model, row))
        return out

    async def replace_days(
        self,
        shop_id: uuid.UUID,
        table: str,
        days: Sequence[date],
        rows: Sequence[Mapping[str, Any]],
    ) -> int:
        """Delete the table's rows of these days and insert ``rows`` (each carries its ``day``).
        Returns the rows written."""
        if table == BASKET_MIX:
            return await self._replace(BasketMixDaily, shop_id, days, rows)
        if table == ORDER_VALUE_BANDS:
            return await self._replace(OrderValueBandDaily, shop_id, days, rows)
        if table == PRODUCT_PAIRS:
            return await self._replace(ProductPairDaily, shop_id, days, rows)
        if table == SALES_BY_HOUR:
            return await self._replace(SalesByHourDaily, shop_id, days, rows)
        if table == PACK_PRICES:
            return await self._replace(PackPriceDaily, shop_id, days, rows)
        raise KeyError(table)

    async def clear_shop(self, shop_id: uuid.UUID) -> None:
        """Every agent-table row of the shop (the full rebuild starts here)."""
        await self._session.execute(delete(BasketMixDaily).where(BasketMixDaily.shop_id == shop_id))
        await self._session.execute(
            delete(OrderValueBandDaily).where(OrderValueBandDaily.shop_id == shop_id)
        )
        await self._session.execute(
            delete(ProductPairDaily).where(ProductPairDaily.shop_id == shop_id)
        )
        await self._session.execute(
            delete(SalesByHourDaily).where(SalesByHourDaily.shop_id == shop_id)
        )
        await self._session.execute(delete(PackPriceDaily).where(PackPriceDaily.shop_id == shop_id))

    async def _replace(
        self,
        model: type[Any],
        shop_id: uuid.UUID,
        days: Sequence[date],
        rows: Sequence[Mapping[str, Any]],
    ) -> int:
        for chunk in _chunks(sorted(set(days))):
            await self._session.execute(
                delete(model).where(model.shop_id == shop_id, model.day.in_(chunk))
            )
        values = [{**r, "id": uuid.uuid4(), "shop_id": shop_id} for r in rows]
        for part in _chunks(values):
            await self._session.execute(insert(model), list(part))
        return len(values)


__all__ = ["CHUNK", "MODELS", "WRITTEN", "AgentTablesRepo", "figures"]
