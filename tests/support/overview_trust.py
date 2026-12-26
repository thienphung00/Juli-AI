"""D712/D713: stored Connector shop totals (``shop_overview``) rows for the unknown-day marker
(``read_days.untrusted_overview_days``) and its consumers. A post is written straight to the raw
payload and metric tables (no gateway), so a test can give the rows a version other than their
payload's: what an identical 0.3.54 re-read leaves behind (the gateway stamps its version on the
rows, the raw payload keeps the old one). Synthetic shop data only."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.ingest import IngestRawPayload, PlatformDailyMetric

ORDER_TYPES = ("placed", "confirmed", "paid")


def _settled(day: date) -> datetime:
    """A capture three days after ``day`` (the day has settled)."""
    return datetime.combine(day, datetime.min.time()) + timedelta(days=3, hours=3)


def one_day_extension_post(
    session: AsyncSession,
    *,
    shop_id: uuid.UUID,
    day: date,
    version: str = "0.3.53",
    gmv: Decimal | int = 1000,
    orders: Decimal | int = 1,
    row_version: str | None = None,
    period_start: date | None = None,
    period_end: date | None = None,
    order_types: tuple[str, ...] = ORDER_TYPES,
    platform: str = "shopee",
) -> uuid.UUID:
    """Add (no flush) one Connector ``shop_overview`` post and its rows for ``day``, one row per
    order type. The post spans ``period_start``..``period_end`` (default: ``day`` alone, a
    one-day post); ``version`` is the post's Connector version and ``row_version`` the rows'
    (default: the same). Returns the raw payload id."""
    start, end = period_start or day, period_end or day
    captured = _settled(end)
    raw_id = uuid.uuid4()
    session.add(
        IngestRawPayload(
            id=raw_id,
            shop_id=shop_id,
            platform=platform,
            dataset="shop_overview",
            source="extension",
            source_version=version,
            captured_at=captured,
            received_at=captured,
            period_start=start,
            period_end=end,
            granularity="day",
            order_type=order_types[0],
            content_hash=uuid.uuid4().hex,
            row_count=len(order_types),
            payload={},
        )
    )
    for order_type in order_types:
        session.add(
            PlatformDailyMetric(
                id=uuid.uuid4(),
                shop_id=shop_id,
                platform=platform,
                dataset="shop_overview",
                day=day,
                stream="total",
                segment="all",
                order_type=order_type,
                orders=Decimal(orders),
                gmv=Decimal(gmv),
                source="extension",
                source_rank=3,
                source_version=row_version or version,
                confidence="high",
                raw_payload_id=raw_id,
                captured_at=captured,
                updated_at=captured,
            )
        )
    return raw_id
