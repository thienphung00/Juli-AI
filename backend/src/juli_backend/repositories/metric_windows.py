"""ETL-B18: the one writer of ``metric_windows`` and ``metric_baselines`` (module metrics, L3).

Thin, per ``_base.py``: it borrows the caller's session, never commits, and every read and
write is scoped to one shop. What a window or a baseline holds is decided by the caller
(``jobs/metric_windows``: the sums by ``services.metrics.window_sum``, the baselines by the
engine's ``floors.floor_of``); this module reads the gold day rows the windows are built from
and replaces the rows of a set of end days.

Gold basis ``order_type = 'confirmed'`` (:data:`GOLD_ORDER_TYPE`), the only order type the gold
day tables hold and what the screens read.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime
from typing import Any

from sqlalchemy import Select, delete, func, insert, select, union

from juli_backend.models.metric_windows import MetricBaseline, MetricWindow
from juli_backend.models.shopee_metrics import ShopeeProductMetricsDaily, ShopeeShopMetricsDaily
from juli_backend.repositories._base import ShopScopedRepo

#: = ``shopee_analytics.stored.ORDER_TYPE`` (checked by a test; L3 imports no L4 module)
GOLD_ORDER_TYPE = "confirmed"
#: rows per INSERT and end days per ``IN (...)``: well under the driver's bind-parameter cap
CHUNK = 500

_GOLD = (ShopeeShopMetricsDaily, ShopeeProductMetricsDaily)


def _chunks(values: Sequence[Any]) -> Iterable[Sequence[Any]]:
    for i in range(0, len(values), CHUNK):
        yield values[i : i + CHUNK]


class MetricWindowsRepo(ShopScopedRepo[MetricWindow]):
    _model = MetricWindow

    @staticmethod
    def _of_shop(model: type[Any], shop_id: uuid.UUID) -> Any:
        """The shop filter of every statement here, reads and deletes alike (a DELETE names its
        model literally, so the grants scan can resolve its table)."""
        return model.shop_id == shop_id

    @classmethod
    def _scoped_to(cls, model: type[Any], shop_id: uuid.UUID, *criteria: Any) -> Select[Any]:
        """:meth:`ShopScopedRepo._scoped` for the other tables this repository reads or writes
        (the baselines and the gold day rows): the shop filter is still structural."""
        return select(model).where(cls._of_shop(model, shop_id), *criteria)

    # -- gold day rows ------------------------------------------------------------------------

    async def gold_bounds(self, shop_id: uuid.UUID) -> tuple[date, date] | None:
        """The shop's first and newest gold day (shop or product row), ``None`` without any."""
        lo, hi = None, None
        for model in _GOLD:
            stmt = select(func.min(model.day), func.max(model.day)).where(
                model.shop_id == shop_id, model.order_type == GOLD_ORDER_TYPE
            )
            first, last = (await self._session.execute(stmt)).one()
            if first is not None:
                lo = first if lo is None else min(lo, first)
                hi = last if hi is None else max(hi, last)
        return None if lo is None or hi is None else (lo, hi)

    async def first_order_days(self, shop_id: uuid.UUID) -> dict[str | None, date]:
        """The first gold day with order data of the shop row (key ``None``) and of each item:
        a window starting before it is partial (``bottleneck_engine.adapters.is_partial``)."""
        shop = ShopeeShopMetricsDaily
        prod = ShopeeProductMetricsDaily
        out: dict[str | None, date] = {}
        first_shop = (
            await self._session.execute(
                select(func.min(shop.day)).where(
                    shop.shop_id == shop_id,
                    shop.order_type == GOLD_ORDER_TYPE,
                    shop.orders.is_not(None),
                )
            )
        ).scalar_one()
        if first_shop is not None:
            out[None] = first_shop
        stmt = (
            select(prod.item_id, func.min(prod.day))
            .where(
                prod.shop_id == shop_id,
                prod.order_type == GOLD_ORDER_TYPE,
                prod.orders.is_not(None),
            )
            .group_by(prod.item_id)
        )
        for item_id, first in (await self._session.execute(stmt)).all():
            out[item_id] = first
        return out

    async def gold_rows(
        self, shop_id: uuid.UUID, start: date, end: date
    ) -> tuple[list[ShopeeShopMetricsDaily], list[ShopeeProductMetricsDaily]]:
        """The shop's gold day rows (shop, then product) from ``start`` to ``end``."""
        out: list[list[Any]] = []
        for model in _GOLD:
            stmt = self._scoped_to(
                model,
                shop_id,
                model.order_type == GOLD_ORDER_TYPE,
                model.day >= start,
                model.day <= end,
            )
            out.append(list((await self._session.execute(stmt)).scalars().all()))
        return out[0], out[1]

    async def rebuilt_days_since(self, shop_id: uuid.UUID, since: datetime) -> list[date]:
        """The gold days (re)built at or after ``since`` (the catch-up's changed days)."""
        stmt = union(
            *(
                select(model.day).where(
                    model.shop_id == shop_id,
                    model.order_type == GOLD_ORDER_TYPE,
                    model.built_at >= since,
                )
                for model in _GOLD
            )
        )
        return sorted((await self._session.execute(stmt)).scalars().all())

    # -- windows --------------------------------------------------------------------------------

    async def windows(
        self, shop_id: uuid.UUID, window_days: int, end_days: Sequence[date]
    ) -> list[MetricWindow]:
        """The stored windows of these end days, every item: the key read (one index range per
        chunk of end days)."""
        out: list[MetricWindow] = []
        for chunk in _chunks(sorted(set(end_days))):
            out += await self._all(
                self._scoped(
                    shop_id,
                    MetricWindow.window_days == window_days,
                    MetricWindow.end_day.in_(chunk),
                )
            )
        return out

    async def windows_between(
        self, shop_id: uuid.UUID, window_days: int, start: date, end: date
    ) -> list[MetricWindow]:
        return await self._all(
            self._scoped(
                shop_id,
                MetricWindow.window_days == window_days,
                MetricWindow.end_day >= start,
                MetricWindow.end_day <= end,
            )
        )

    async def replace_windows(
        self,
        shop_id: uuid.UUID,
        window_days: int,
        end_days: Sequence[date],
        rows: Sequence[Mapping[str, Any]],
    ) -> int:
        """Delete the stored windows of these end days and insert ``rows`` (each carries
        ``item_id``, ``end_day`` and the sums). Returns the rows written."""
        for chunk in _chunks(sorted(set(end_days))):
            await self._session.execute(
                delete(MetricWindow).where(
                    self._of_shop(MetricWindow, shop_id),
                    MetricWindow.window_days == window_days,
                    MetricWindow.end_day.in_(chunk),
                )
            )
        return await self._insert(MetricWindow, shop_id, window_days, rows)

    # -- baselines ------------------------------------------------------------------------------

    async def baselines(
        self, shop_id: uuid.UUID, window_days: int, end_day: date
    ) -> list[MetricBaseline]:
        stmt = self._scoped_to(
            MetricBaseline,
            shop_id,
            MetricBaseline.window_days == window_days,
            MetricBaseline.end_day == end_day,
        )
        return list((await self._session.execute(stmt)).scalars().all())

    async def replace_baselines(
        self,
        shop_id: uuid.UUID,
        window_days: int,
        end_days: Sequence[date],
        rows: Sequence[Mapping[str, Any]],
    ) -> int:
        for chunk in _chunks(sorted(set(end_days))):
            await self._session.execute(
                delete(MetricBaseline).where(
                    self._of_shop(MetricBaseline, shop_id),
                    MetricBaseline.window_days == window_days,
                    MetricBaseline.end_day.in_(chunk),
                )
            )
        return await self._insert(MetricBaseline, shop_id, window_days, rows)

    async def clear_shop(self, shop_id: uuid.UUID) -> None:
        """Every window and baseline of the shop (the full rebuild starts here)."""
        await self._session.execute(
            delete(MetricBaseline).where(self._of_shop(MetricBaseline, shop_id))
        )
        await self._session.execute(
            delete(MetricWindow).where(self._of_shop(MetricWindow, shop_id))
        )

    # -- helpers --------------------------------------------------------------------------------

    async def _insert(
        self,
        model: type[Any],
        shop_id: uuid.UUID,
        window_days: int,
        rows: Sequence[Mapping[str, Any]],
    ) -> int:
        values = [
            {**r, "id": uuid.uuid4(), "shop_id": shop_id, "window_days": window_days} for r in rows
        ]
        for chunk in _chunks(values):
            await self._session.execute(insert(model), list(chunk))
        return len(values)


__all__ = ["CHUNK", "GOLD_ORDER_TYPE", "MetricWindowsRepo"]
