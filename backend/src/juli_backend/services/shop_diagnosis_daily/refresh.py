"""Rebuild a shop's stored orders-sourced report when an order changes (B12, P68).

``shop_diagnosis_daily`` is a snapshot built at 00:15 for days up to yesterday. When
an order of a day that snapshot already covers is cancelled / returned / refunded
(or a new paid order for such a day lands), the stored GMV is stale until the next
00:15 build -- Trang chủ kept showing 904k / 6 đơn after all six were cancelled.

The ETL consumer (the single order writer, polling and webhook alike) calls
:func:`maybe_refresh_stored_report` after each committed order upsert. It enqueues
the SAME builder the daily job uses (``build_shop_diagnosis``, ``refresh=True``) for
that shop only -- no second GMV computation.

Only reports with ``metrics_source == "orders"`` are refreshed: they are the ones
computed from the shop's own orders (since w4-r4 through its gold product days, which the
materializer rebuilds from the order lines; ``gold_source``). An analytics-sourced report
comes from TikTok A-34 and would not change by a rebuild from local order state.

DEBOUNCE. The first qualifying change takes a Redis key ``ingest:diagnosis-refresh:{shop}``
(``SET NX EX``) and enqueues one build with a countdown of the same length; further
changes inside the window find the key and do nothing, because the delayed build
reads the order table when it runs. A change after the key expired schedules the
next build. Never raises: a stale report must not fail ingestion.
"""

from __future__ import annotations

import logging
import os
import time
import uuid
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.facts.order_status import (
    PAID_STORED_STATUSES,
    REVERSED_STORED_STATUSES,
    is_cancelled,
)
from juli_backend.models.shop_diagnosis import RANKING_60D
from juli_backend.repositories import ShopDiagnosisReportsRepo
from juli_backend.services.shop_diagnosis_daily.fetch import DAYS
from juli_backend.services.shop_diagnosis_daily.gold_source import METRICS_SOURCE_ORDERS

logger = logging.getLogger(__name__)
#: TikTok VN shop time (UTC+7): the local day of an order's create time
SHOP_UTC_OFFSET = timedelta(hours=7)

#: Seconds a change waits before the rebuild runs; also the debounce window.
REFRESH_DEBOUNCE_SECONDS = 120
#: Statuses that take an order out of GMV (``facts.order_status``): every cancellation spelling
#: (``cancel``, ``CANCEL`` ...; P70, E15), returned and refunded.
REVERSED_STATUSES: frozenset[str] = REVERSED_STORED_STATUSES

ClaimFn = Callable[[str], bool]
EnqueueFn = Callable[[str], Any]


def refresh_key(shop_id: str) -> str:
    return f"ingest:diagnosis-refresh:{shop_id}"


_redis_client: Any = None
_redis_url: str = ""


def _client(url: str) -> Any:
    """One Redis client per process (lazy), rebuilt only if the URL changes."""
    global _redis_client, _redis_url
    if _redis_client is None or _redis_url != url:
        import redis

        _redis_client = redis.from_url(url)
        _redis_url = url
    return _redis_client


def _default_claim() -> ClaimFn | None:
    url = os.getenv("REDIS_URL", "").strip()
    if not url:
        return None
    client = _client(url)

    def claim(shop_id: str) -> bool:
        return bool(client.set(refresh_key(shop_id), "1", nx=True, ex=REFRESH_DEBOUNCE_SECONDS))

    return claim


#: shop id -> (read at monotonic seconds, report end date, metrics_source); a shop with no
#: stored report caches ``(None, None)``. Keeps a backfill of thousands of orders from
#: reading the report facts once per order. P82: an hour (was 60 s) -- the facts change once
#: a day, when the daily build stores the next report (:func:`forget_report_facts`).
REPORT_CACHE_TTL_SECONDS = 3600.0
#: An order dated AFTER the cached end date may mean the next daily build has landed in
#: another process since; for such an order the facts are re-read once they are this old
#: (the pre-P82 TTL), so a fresh report's first hour of changes is not missed.
NEWER_DAY_RECHECK_SECONDS = 60.0
_report_cache: dict[uuid.UUID, tuple[float, date | None, str | None]] = {}


def clear_report_cache() -> None:
    _report_cache.clear()


def forget_report_facts(shop_id: uuid.UUID) -> None:
    """The shop's report was just (re)built: the next order change re-reads its facts."""
    _report_cache.pop(shop_id, None)


async def _stored_report_facts(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    max_age_seconds: float = REPORT_CACHE_TTL_SECONDS,
) -> tuple[date | None, str | None]:
    """The stored 60-day report's end date and ``metrics_source`` (two columns, never the
    report JSON -- P82), cached per process."""
    cached = _report_cache.get(shop_id)
    now = time.monotonic()
    if cached is not None and now - cached[0] < max_age_seconds:
        return cached[1], cached[2]
    async with with_shop_scope(session, shop_id):
        stored = await ShopDiagnosisReportsRepo(session).latest_source(shop_id, RANKING_60D)
    await session.commit()
    end, source = stored if stored is not None else (None, None)
    _report_cache[shop_id] = (now, end, source)
    return end, source


_enqueuer: EnqueueFn | None = None


def set_report_refresh_enqueuer(enqueuer: EnqueueFn | None) -> None:
    """Bound by ``workers/dispatch_binding`` at API / worker startup (services must not import
    workers). Unbound, the hook is a no-op."""
    global _enqueuer
    _enqueuer = enqueuer


def _qualifies(status: str | None) -> bool:
    value = (status or "").lower()
    return value in REVERSED_STATUSES or value in PAID_STORED_STATUSES or is_cancelled(status)


def _local_day(created_at: datetime) -> date:
    return (created_at + SHOP_UTC_OFFSET).date()


async def maybe_refresh_stored_report(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    status: str | None,
    created_at: datetime | None,
    claim: ClaimFn | None = None,
    enqueue: EnqueueFn | None = None,
) -> bool:
    """Enqueue one debounced rebuild when this order change touches the stored report.

    ``created_at`` is the order's naive-UTC TikTok create time; unknown counts as
    "inside the window" (the debounce bounds the cost). Returns whether a rebuild
    was enqueued.
    """
    try:
        if not _qualifies(status):
            return False
        enqueue_fn = enqueue or _enqueuer
        if enqueue_fn is None:
            return False
        claim_fn = claim or _default_claim()
        if claim_fn is None:
            return False
        end_date, source = await _stored_report_facts(session, shop_id)
        day = _local_day(created_at) if created_at is not None else None
        if end_date is not None and day is not None and day > end_date:
            end_date, source = await _stored_report_facts(
                session, shop_id, max_age_seconds=NEWER_DAY_RECHECK_SECONDS
            )
        if end_date is None or source != METRICS_SOURCE_ORDERS:
            return False
        if day is not None and (day > end_date or day < end_date - timedelta(days=DAYS - 1)):
            return False
        key = str(shop_id)
        if not claim_fn(key):
            return False
        enqueue_fn(key)
        logger.info(
            "shop_diagnosis_refresh_enqueued",
            extra={"shop_id": key, "status": status, "end_date": end_date.isoformat()},
        )
        return True
    except Exception:
        logger.warning(
            "shop_diagnosis_refresh_failed", extra={"shop_id": str(shop_id)}, exc_info=True
        )
        return False


__all__ = [
    "REFRESH_DEBOUNCE_SECONDS",
    "forget_report_facts",
    "maybe_refresh_stored_report",
    "refresh_key",
    "set_report_refresh_enqueuer",
]
