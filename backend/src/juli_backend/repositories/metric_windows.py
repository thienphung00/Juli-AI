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
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, exists, func, insert, or_, select, union

from juli_backend.models.metric_windows import MetricBaseline, MetricWindow
from juli_backend.models.shopee_metrics import (
    RESIDUAL_ITEM,
    ProductChannelMetricsDaily,
    ShopChannelMetricsDaily,
    ShopeeProductMetricsDaily,
    ShopeeShopMetricsDaily,
)
from juli_backend.repositories._base import ShopScopedRepo

#: = ``shopee_analytics.stored.ORDER_TYPE`` (checked by a test; L3 imports no L4 module)
GOLD_ORDER_TYPE = "confirmed"
#: the channel whose GMV and đơn the engine reads (ETL-B3; ``models.shopee_metrics.CHANNELS``)
AFFILIATE = "affiliate"
#: (GMV, đơn) of the affiliate channel on one day
ChannelDay = tuple[Decimal, int]
#: rows per INSERT and end days per ``IN (...)``: well under the driver's bind-parameter cap
CHUNK = 500


def _chunks(values: Sequence[Any]) -> Iterable[Sequence[Any]]:
    for i in range(0, len(values), CHUNK):
        yield values[i : i + CHUNK]


@dataclass(frozen=True)
class ChannelDays:
    """ETL-B3: the affiliate channel per day, of each product (``(item_id, day)``) and of the
    shop (``day``). A day is present when the channel table has any row for it (any channel):
    its affiliate figures are then known (0 without an affiliate cell, the table is sparse). A
    day absent here is unknown, never 0."""

    products: dict[tuple[str, date], ChannelDay]
    shop: dict[date, ChannelDay]


class MetricWindowsRepo(ShopScopedRepo[MetricWindow]):
    _model = MetricWindow

    # Statements that are not ``select(self._model)`` (the gold day reads, the baselines, the
    # bulk DELETEs) carry a literal ``Model.shop_id == shop_id`` filter; each method is listed in
    # ``tests/unit/test_code_standard_exemplars.py`` (SANCTIONED_HAND_WRITTEN_FILTERS).

    # -- gold day rows ------------------------------------------------------------------------

    async def gold_bounds(self, shop_id: uuid.UUID) -> tuple[date, date] | None:
        """The shop's first and newest gold day (shop or product row), ``None`` without any."""
        shop_stmt = select(
            func.min(ShopeeShopMetricsDaily.day), func.max(ShopeeShopMetricsDaily.day)
        ).where(
            ShopeeShopMetricsDaily.shop_id == shop_id,
            ShopeeShopMetricsDaily.order_type == GOLD_ORDER_TYPE,
        )
        prod_stmt = select(
            func.min(ShopeeProductMetricsDaily.day), func.max(ShopeeProductMetricsDaily.day)
        ).where(
            ShopeeProductMetricsDaily.shop_id == shop_id,
            ShopeeProductMetricsDaily.order_type == GOLD_ORDER_TYPE,
        )
        bounds = [(await self._session.execute(stmt)).one() for stmt in (shop_stmt, prod_stmt)]
        firsts = [first for first, _ in bounds if first is not None]
        lasts = [last for _, last in bounds if last is not None]
        return (min(firsts), max(lasts)) if firsts and lasts else None

    async def first_order_days(self, shop_id: uuid.UUID) -> dict[str | None, date]:
        """The first gold day with order data of the shop row (key ``None``) and of each item:
        a window starting before it is partial (``bottleneck_engine.adapters.is_partial``)."""
        out: dict[str | None, date] = {}
        first_shop = (
            await self._session.execute(
                select(func.min(ShopeeShopMetricsDaily.day)).where(
                    ShopeeShopMetricsDaily.shop_id == shop_id,
                    ShopeeShopMetricsDaily.order_type == GOLD_ORDER_TYPE,
                    ShopeeShopMetricsDaily.orders.is_not(None),
                )
            )
        ).scalar_one()
        if first_shop is not None:
            out[None] = first_shop
        stmt = (
            select(ShopeeProductMetricsDaily.item_id, func.min(ShopeeProductMetricsDaily.day))
            .where(
                ShopeeProductMetricsDaily.shop_id == shop_id,
                ShopeeProductMetricsDaily.order_type == GOLD_ORDER_TYPE,
                ShopeeProductMetricsDaily.orders.is_not(None),
            )
            .group_by(ShopeeProductMetricsDaily.item_id)
        )
        for item_id, first in (await self._session.execute(stmt)).all():
            out[item_id] = first
        return out

    async def gold_rows(
        self, shop_id: uuid.UUID, start: date, end: date
    ) -> tuple[list[ShopeeShopMetricsDaily], list[ShopeeProductMetricsDaily]]:
        """The shop's gold day rows (shop, then product) from ``start`` to ``end``."""
        shop_stmt = select(ShopeeShopMetricsDaily).where(
            ShopeeShopMetricsDaily.shop_id == shop_id,
            ShopeeShopMetricsDaily.order_type == GOLD_ORDER_TYPE,
            ShopeeShopMetricsDaily.day >= start,
            ShopeeShopMetricsDaily.day <= end,
        )
        prod_stmt = select(ShopeeProductMetricsDaily).where(
            ShopeeProductMetricsDaily.shop_id == shop_id,
            ShopeeProductMetricsDaily.order_type == GOLD_ORDER_TYPE,
            ShopeeProductMetricsDaily.day >= start,
            ShopeeProductMetricsDaily.day <= end,
        )
        shop_rows = list((await self._session.execute(shop_stmt)).scalars().all())
        prod_rows = list((await self._session.execute(prod_stmt)).scalars().all())
        return shop_rows, prod_rows

    async def units_by_item(
        self, shop_id: uuid.UUID, start: date, end: date
    ) -> dict[str, tuple[int, Decimal]]:
        """ETL-I2 (D753): per product, the registry's summable ``units`` and ``gmv`` of its gold
        day rows from ``start`` to ``end`` (one grouped query; the ``__residual__`` row is not a
        product)."""
        prod = ShopeeProductMetricsDaily
        stmt = (
            select(prod.item_id, func.sum(prod.units), func.sum(prod.gmv))
            .where(
                prod.shop_id == shop_id,
                prod.order_type == GOLD_ORDER_TYPE,
                prod.day >= start,
                prod.day <= end,
                prod.item_id != RESIDUAL_ITEM,
            )
            .group_by(prod.item_id)
        )
        rows = (await self._session.execute(stmt)).all()
        return {str(item): (int(units or 0), Decimal(str(gmv or 0))) for item, units, gmv in rows}

    async def funnel_days(
        self, shop_id: uuid.UUID, item_ids: Sequence[str], start: date, end: date
    ) -> list[dict[str, Any]]:
        """ETL-B5 t5 (D846): the gold funnel columns (``views``, ``clicks``, ``orders``, ``gmv``)
        per day of these products from ``start`` to ``end``, in ONE statement (the engine's (a)
        candidates of one run, a handful of items: no chunking, so never a second statement).
        Served by ``ix_product_metrics_daily_item``. No item asked: no statement."""
        if not item_ids:
            return []
        stmt = select(
            ShopeeProductMetricsDaily.item_id,
            ShopeeProductMetricsDaily.day,
            ShopeeProductMetricsDaily.views,
            ShopeeProductMetricsDaily.clicks,
            ShopeeProductMetricsDaily.orders,
            ShopeeProductMetricsDaily.gmv,
        ).where(
            ShopeeProductMetricsDaily.shop_id == shop_id,
            ShopeeProductMetricsDaily.order_type == GOLD_ORDER_TYPE,
            ShopeeProductMetricsDaily.item_id.in_(sorted(set(item_ids))),
            ShopeeProductMetricsDaily.day >= start,
            ShopeeProductMetricsDaily.day <= end,
        )
        return [dict(r._mapping) for r in (await self._session.execute(stmt)).all()]

    async def channel_days(self, shop_id: uuid.UUID, start: date, end: date) -> ChannelDays:
        """ETL-B3: the affiliate GMV and đơn per day from the channel tables (silver, never order
        lines), summed over the discount cells; one query per table."""
        prod_stmt = select(
            ProductChannelMetricsDaily.item_id,
            ProductChannelMetricsDaily.day,
            ProductChannelMetricsDaily.channel,
            ProductChannelMetricsDaily.gmv,
            ProductChannelMetricsDaily.orders,
        ).where(
            ProductChannelMetricsDaily.shop_id == shop_id,
            ProductChannelMetricsDaily.day >= start,
            ProductChannelMetricsDaily.day <= end,
        )
        shop_stmt = select(
            ShopChannelMetricsDaily.day,
            ShopChannelMetricsDaily.channel,
            ShopChannelMetricsDaily.gmv,
            ShopChannelMetricsDaily.orders,
        ).where(
            ShopChannelMetricsDaily.shop_id == shop_id,
            ShopChannelMetricsDaily.day >= start,
            ShopChannelMetricsDaily.day <= end,
        )
        products: dict[tuple[str, date], ChannelDay] = {}
        for item_id, day, channel, gmv, orders in (await self._session.execute(prod_stmt)).all():
            products[(item_id, day)] = _add_cell(products.get((item_id, day)), channel, gmv, orders)
        shop: dict[date, ChannelDay] = {}
        for day, channel, gmv, orders in (await self._session.execute(shop_stmt)).all():
            shop[day] = _add_cell(shop.get(day), channel, gmv, orders)
        return ChannelDays(products, shop)

    async def rebuilt_days_since(self, shop_id: uuid.UUID, since: datetime) -> list[date]:
        """The gold days (re)built at or after ``since`` (the catch-up's changed days)."""
        stmt = union(
            select(ShopeeShopMetricsDaily.day).where(
                ShopeeShopMetricsDaily.shop_id == shop_id,
                ShopeeShopMetricsDaily.order_type == GOLD_ORDER_TYPE,
                ShopeeShopMetricsDaily.built_at >= since,
            ),
            select(ShopeeProductMetricsDaily.day).where(
                ShopeeProductMetricsDaily.shop_id == shop_id,
                ShopeeProductMetricsDaily.order_type == GOLD_ORDER_TYPE,
                ShopeeProductMetricsDaily.built_at >= since,
            ),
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
                    MetricWindow.shop_id == shop_id,
                    MetricWindow.window_days == window_days,
                    MetricWindow.end_day.in_(chunk),
                )
            )
        return await self._insert(MetricWindow, shop_id, window_days, rows)

    async def newest_end_days(self, shop_id: uuid.UUID, window_days: int, count: int) -> list[date]:
        """ETL-B4: the ``count`` newest end days holding a stored window of this size, newest
        first (the bottleneck step's end day and the deploy backfill's)."""
        stmt = (
            select(MetricWindow.end_day)
            .where(MetricWindow.shop_id == shop_id, MetricWindow.window_days == window_days)
            .distinct()
            .order_by(MetricWindow.end_day.desc())
            .limit(count)
        )
        return list((await self._session.execute(stmt)).scalars().all())

    async def has_other_stamp(self, shop_id: uuid.UUID, stamp: str) -> bool:
        """The shop has a window row stamped other than ``stamp`` (an older windows version, or
        none): one indexed EXISTS on the shop's key prefix."""
        stmt = select(
            exists().where(
                MetricWindow.shop_id == shop_id,
                or_(
                    MetricWindow.derivation_version.is_(None),
                    MetricWindow.derivation_version != stamp,
                ),
            )
        )
        return bool((await self._session.execute(stmt)).scalar())

    # -- baselines ------------------------------------------------------------------------------

    async def baselines(
        self, shop_id: uuid.UUID, window_days: int, end_day: date
    ) -> list[MetricBaseline]:
        stmt = select(MetricBaseline).where(
            MetricBaseline.shop_id == shop_id,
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
                    MetricBaseline.shop_id == shop_id,
                    MetricBaseline.window_days == window_days,
                    MetricBaseline.end_day.in_(chunk),
                )
            )
        return await self._insert(MetricBaseline, shop_id, window_days, rows)

    async def clear_shop(self, shop_id: uuid.UUID) -> None:
        """Every window and baseline of the shop (the full rebuild starts here)."""
        await self._session.execute(delete(MetricBaseline).where(MetricBaseline.shop_id == shop_id))
        await self._session.execute(delete(MetricWindow).where(MetricWindow.shop_id == shop_id))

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


def _add_cell(
    held: ChannelDay | None, channel: str, gmv: Decimal | None, orders: int | None
) -> ChannelDay:
    """One channel cell added to a day: any cell makes the day known; only affiliate counts."""
    total_gmv, total_orders = held or (Decimal(0), 0)
    if channel == AFFILIATE:
        total_gmv += Decimal(gmv or 0)
        total_orders += int(orders or 0)
    return total_gmv, total_orders


__all__ = ["AFFILIATE", "CHUNK", "GOLD_ORDER_TYPE", "ChannelDays", "MetricWindowsRepo"]
