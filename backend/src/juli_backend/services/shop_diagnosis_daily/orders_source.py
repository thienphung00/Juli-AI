"""Paid legacy TikTok order lines of a shop (fast track P64, D73.3) -- the sandbox QUICK SCAN only.

Since w4-r4 (CL-S2) the daily diagnosis job no longer reads this module: its sandbox report
comes from the gold product days (``gold_source``). What stays is the loader the onboarding
quick scan (``services/onboarding/quick_scan.py`` -> ``quick_scan_orders.rank_by_orders``)
still ranks a zero-analytics sandbox's products with. It sums ``OrderItem.line_total``, legacy
TikTok L1 money (D669): it sits on the R4 guard's shrink-only allowlist until the quick scan
(outside the cards / diagnosis paths) moves to gold as well.

Paid set: an order counts once it is paid and not cancelled / returned. Stored statuses are the
ETL's canonical ones (``etl.transform._canonical_order_status``: ``confirmed`` / ``shipped`` /
``delivered``; ``pending`` = TikTok ``UNPAID``) or, for rows written before that map, TikTok's own
(``AWAITING_SHIPMENT`` ... ``COMPLETED``; ``ON_HOLD`` is paid, inside the buyer's cancel window).
Compared case-insensitively. Per product and local (UTC+7) day of the order's TikTok create time.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.facts.order_status import PAID_STORED_STATUSES
from juli_backend.models.models import Order, OrderItem

#: Paid and not cancelled / returned (module doc), lower case.
PAID_ORDER_STATUSES: frozenset[str] = PAID_STORED_STATUSES
SHOP_UTC_OFFSET = timedelta(hours=7)


@dataclass(frozen=True)
class OrderLine:
    """One paid order line: the local day it was created, its product and amounts."""

    day: date
    order_id: str
    product_id: str
    quantity: int
    revenue: float


def _local_midnight_utc(day: date) -> datetime:
    """Midnight UTC+7 of ``day`` as the naive UTC the order columns store."""
    return datetime.combine(day, time.min) - SHOP_UTC_OFFSET


async def load_paid_order_lines(
    session: AsyncSession, shop_id: uuid.UUID, first: date, last: date
) -> list[OrderLine]:
    """Paid order lines of orders created on local days ``first..last`` (inclusive).

    The caller holds the shop's scope (``with_shop_scope``); the query also
    filters on ``shop_id`` structurally.
    """
    created = func.coalesce(Order.tiktok_created_at, Order.payment_time)
    stmt = (
        select(
            created,
            Order.tiktok_order_id,
            OrderItem.tiktok_product_id,
            OrderItem.quantity,
            OrderItem.line_total,
        )
        .join(OrderItem, OrderItem.order_id == Order.id)
        .where(
            Order.shop_id == shop_id,
            OrderItem.shop_id == shop_id,
            func.lower(Order.status).in_(sorted(PAID_ORDER_STATUSES)),
            created >= _local_midnight_utc(first),
            created < _local_midnight_utc(last + timedelta(days=1)),
            OrderItem.tiktok_product_id.is_not(None),
        )
    )
    lines: list[OrderLine] = []
    for at, order_id, product_id, quantity, line_total in (await session.execute(stmt)).all():
        if at is None or not product_id:
            continue
        lines.append(
            OrderLine(
                day=(at + SHOP_UTC_OFFSET).date(),
                order_id=str(order_id),
                product_id=str(product_id),
                quantity=int(quantity or 0),
                revenue=float(line_total or 0),
            )
        )
    return lines


__all__ = [
    "PAID_ORDER_STATUSES",
    "OrderLine",
    "load_paid_order_lines",
]
