"""Gold-derived KPIs for the sandbox shop (fast track P64, D73.3; w4-r4 CL-S2).

TikTok Analytics (A-34) answers all zeros for a sandbox shop, so its ADR-108 report showed GMV 0
/ 0 đơn although the shop has real orders. For a shop read through its own ``sandbox_write``
credential (D73.2a) whose A-34 product-days are all zero, the daily job builds the report's GMV,
SKU orders, AOV and per-product ranking from the shop's stored gold product days instead, and
marks the stored report ``metrics_source = "orders"`` (the value the UI and ``refresh`` read).

Until w4-r4 the job summed the legacy TikTok order lines itself (``orders_source``, D669: L1
money). It now reads the gold days the materializer builds from the canonical order lines, through
``shopee_analytics.stored.load_gold_days`` (ETL-R4): per product and day, ``gmv`` = the kept paid
lines (``line_gmv``: paid, a cancelled / returned order out), ``sku_orders`` = their orders
(``line_orders``), ``items_sold`` = the stored units, scaled to the shop headline like the
dashboard's product table (D681). Which days count (D682, "0 inside history"): a day between the
shop's first and last stored gold day (a shop row with order data) is a real day, a day without a
sale there is 0; a day before the first or after the last is left out, so a newest day not built
yet never reads 0. A 30-day window with no such day at all gets the standard A-34 report
(``history_covers``). The funnel stays empty -- no impression, click or add-to-cart is derived,
so CTR / CTOR stay ``None`` and every traffic channel reads zero. A real (non-sandbox) shop never
takes this path.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.money import ZERO
from juli_backend.models.models import Product
from juli_backend.services.shop_diagnosis.channels import Channel, read_counts
from juli_backend.services.shop_diagnosis.snapshot import Snapshot
from juli_backend.services.shopee_analytics import stored

#: The value stored on the report (``report["metrics_source"]``); kept as it was (UI, refresh).
METRICS_SOURCE_ORDERS = "orders"
METRICS_SOURCE_ANALYTICS = "analytics"


@dataclass(frozen=True)
class ProductDay:
    """One product's gold day: its kept paid sales."""

    day: date
    product_id: str
    gmv: float
    orders: int
    units: int


@dataclass(frozen=True)
class GoldWindow:
    """The gold product days with a sale, and the shop days with order data (D682)."""

    days: tuple[ProductDay, ...]
    data_days: frozenset[date]
    #: the shop's first gold day with order data before the window (``None``: none)
    first_before: date | None = None
    #: the shop GMV of each day with order data, from the same read (D681)
    shop_gmv: Mapping[date, Decimal | None] = field(default_factory=dict)

    def history(self, window: Iterable[date]) -> list[date]:
        """The days of ``window`` inside the shop's gold history (:func:`history_days`)."""
        known = set(self.data_days)
        if self.first_before is not None:
            known.add(self.first_before)
        return history_days(window, known)

    def shop_days(self, window: Iterable[date]) -> dict[date, dict[str, Decimal | None]]:
        """The shop's day components over the D682 history of ``window`` (D681, D720).

        A day with order data states its gold GMV; a day inside the history without one is a real
        0; a day outside the history is absent; a shop without history has no day at all.
        """
        return {
            d: (
                {"gmv": self.shop_gmv[d], "orders": ZERO}
                if d in self.data_days
                else {"gmv": ZERO, "orders": ZERO}
            )
            for d in self.history(window)
        }


async def load_gold_window(
    session: AsyncSession,
    shop_id: uuid.UUID,
    first: date,
    last: date,
    *,
    products: bool = True,
) -> GoldWindow:
    """The shop's gold product days ``first..last`` with a sale (kept paid lines) and its gold
    shop days with order data.

    The caller holds the shop's scope (``with_shop_scope``); the reader filters on ``shop_id``.
    """
    gold = await stored.load_gold_days(session, shop_id, first, last, products=products)
    # D682: the history may start before the window (a sandbox's rows are few)
    before = await stored.load_gold_days(
        session, shop_id, date.min, first - timedelta(days=1), products=False
    )
    days = tuple(
        ProductDay(d, item, float(p.line_gmv), int(p.line_orders), int(p.units))
        for item, by_day in sorted(gold.products.items())
        for d, p in sorted(by_day.items())
        if p.line_orders or p.line_gmv
    )
    return GoldWindow(
        days,
        gold.data_days,
        min(before.data_days, default=None),
        {d: day.gmv for d, day in gold.shop.items()},
    )


async def load_product_days(
    session: AsyncSession, shop_id: uuid.UUID, first: date, last: date
) -> list[ProductDay]:
    """The gold product days of :func:`load_gold_window`."""
    return list((await load_gold_window(session, shop_id, first, last)).days)


def history_days(window: Iterable[date], data_days: Iterable[date]) -> list[date]:
    """The days of ``window`` from the first to the last gold data day (D682)."""
    known = list(data_days)
    if not known:
        return []
    first, last = min(known), max(known)
    return [d for d in window if first <= d <= last]


def history_covers(days: Iterable[date], *windows: Iterable[date]) -> bool:
    """True when each window holds at least one of ``days`` (the report needs both)."""
    present = set(days)
    return all(present.intersection(w) for w in windows)


async def product_titles(
    session: AsyncSession, shop_id: uuid.UUID, product_ids: Iterable[str]
) -> dict[str, str]:
    """The catalog title per TikTok product id (A-34 gives none for a sandbox)."""
    wanted = sorted(set(product_ids))
    if not wanted:
        return {}
    rows = await session.execute(
        select(Product.tiktok_product_id, Product.title, Product.name).where(
            Product.shop_id == shop_id, Product.tiktok_product_id.in_(wanted)
        )
    )
    return {str(pid): str(title or name or "") for pid, title, name in rows.all()}


def analytics_all_zero(daily: Mapping[date, list[dict]]) -> bool:
    """True when no A-34 product-day carries a click, an impression, an order or GMV."""
    for rows in daily.values():
        for row in rows:
            total = read_counts(row, Channel.TOTAL)
            if total.impressions or total.clicks or total.gmv or total.sku_orders:
                return False
    return True


def daily_rows_from_gold(days: Iterable[ProductDay]) -> dict[date, list[dict[str, Any]]]:
    """A-34-shaped ``total_performance`` rows per day, from the gold product days only.

    Only the shop-total block is filled (GMV, SKU orders, orders, items sold); every traffic field
    and every channel block is absent, so they read as zero.
    """
    out: dict[date, list[dict[str, Any]]] = {}
    for p in sorted(days, key=lambda x: (x.day, x.product_id)):
        out.setdefault(p.day, []).append(
            {
                "id": p.product_id,
                "total_performance": {
                    "gmv": {"amount": f"{p.gmv:.2f}"},
                    "sku_orders": p.orders,
                    "orders": p.orders,
                    "items_sold": p.units,
                },
            }
        )
    return out


def snapshot_from_gold(
    snapshot: Snapshot, days: Iterable[ProductDay], titles: Mapping[str, str], window: list[date]
) -> Snapshot:
    """``snapshot`` with its daily rows replaced by the gold-derived ones.

    Every day of ``window`` is present (a day without a sale is a real zero); the caller passes
    the history days (:func:`history_days`, D682). Catalog titles fill products the snapshot has
    no Get Product payload for.
    """
    by_day = daily_rows_from_gold(days)
    products = dict(snapshot.products)
    for product_id, title in titles.items():
        if title and product_id not in products:
            products[product_id] = {"id": product_id, "title": title}
    return replace(
        snapshot,
        daily={day: by_day.get(day, []) for day in window},
        products=products,
    )


__all__ = [
    "METRICS_SOURCE_ANALYTICS",
    "METRICS_SOURCE_ORDERS",
    "GoldWindow",
    "ProductDay",
    "analytics_all_zero",
    "daily_rows_from_gold",
    "history_covers",
    "history_days",
    "load_gold_window",
    "load_product_days",
    "product_titles",
    "snapshot_from_gold",
]
