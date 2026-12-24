"""One-shot re-read days of a shop (GAP-g2-nov-unconfirmed-cancels-w2; D615, D617, D640 c).

The owner registers days older than the 30-day read window that a Connector must read once
more (``scripts/register_oneshot_days.py``). They live in one Redis set per shop and platform
(``read_days:oneshot:<shop_id>:<platform>``, ISO days, 45-day TTL): no table, no migration, and
nothing in ``ops_system_settings``. ``read_days`` hands them out as the dataset
``order_lines_oneshot`` to a Connector at least 0.3.50; an ``order_lines`` post from such a
Connector that covers a registered day clears it (an empty set deletes the key). Without Redis or
on a Redis error every read answers "none" and nothing is cleared: the answer never fails on this.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Iterable
from datetime import date, timedelta
from typing import Any

from redis.exceptions import RedisError

from juli_backend.services.ingest import min_version

logger = logging.getLogger(__name__)

DATASET = "order_lines_oneshot"
TTL_SECONDS = 45 * 24 * 3600
#: Older than this many days back is refused: the platform no longer lists such orders.
MAX_AGE_DAYS = 90
#: A Connector below this version never sees the dataset and never clears a day.
VERSION = min_version.VERSION_0_3_50


def key(shop_id: uuid.UUID | str, platform: str) -> str:
    return f"read_days:oneshot:{shop_id}:{platform}"


def _client() -> Any:
    """The shop chain's sync Redis client, or ``None`` without ``REDIS_URL``."""
    from juli_backend.jobs.tasks import shop_chain

    return shop_chain._redis()


def _decode(raw: Iterable[Any]) -> list[date]:
    days: list[date] = []
    for item in raw:
        text = item.decode() if isinstance(item, bytes) else str(item)
        try:
            days.append(date.fromisoformat(text))
        except ValueError:
            logger.warning("oneshot_day_unreadable")
    return sorted(days)


def check_days(days: Iterable[date], today: date) -> list[date]:
    """The days sorted and deduplicated; ``ValueError`` names the first one that is refused."""
    from juli_backend.services.ingest.read_days import WINDOW_DAYS

    kept = sorted(set(days))
    if not kept:
        raise ValueError("no days given")
    for day in kept:
        if day > today:
            raise ValueError(f"{day}: in the future")
        if day >= today - timedelta(days=WINDOW_DAYS):
            raise ValueError(f"{day}: inside the normal {WINDOW_DAYS}-day window")
        if day < today - timedelta(days=MAX_AGE_DAYS):
            raise ValueError(f"{day}: older than {MAX_AGE_DAYS} days")
    return kept


def register(
    shop_id: uuid.UUID | str,
    platform: str,
    days: Iterable[date],
    *,
    today: date,
    client: Any = None,
) -> list[date]:
    """Add ``days`` to the shop's set (all or none) and return the whole stored set."""
    kept = check_days(days, today)
    client = client if client is not None else _client()
    if client is None:
        raise RuntimeError("no Redis (REDIS_URL unset)")
    name = key(shop_id, platform)
    client.sadd(name, *(d.isoformat() for d in kept))
    client.expire(name, TTL_SECONDS)
    return _decode(client.smembers(name))


def registered(shop_id: uuid.UUID | str, platform: str, *, client: Any = None) -> list[date]:
    """The shop's registered days, oldest first; ``[]`` without Redis or on a Redis error."""
    try:
        client = client if client is not None else _client()
        if client is None:
            return []
        return _decode(client.smembers(key(shop_id, platform)))
    except RedisError:
        logger.warning("oneshot_days_redis_unavailable")
        return []


def clear_covered(
    shop_id: uuid.UUID | str,
    platform: str,
    start: date,
    end: date,
    *,
    client: Any = None,
) -> list[date]:
    """Remove the registered days with ``start <= day <= end``; returns those removed. An empty
    set deletes the key. Redis trouble clears nothing (the next post tries again)."""
    try:
        client = client if client is not None else _client()
        if client is None:
            return []
        name = key(shop_id, platform)
        hit = [d for d in _decode(client.smembers(name)) if start <= d <= end]
        if hit:
            client.srem(name, *(d.isoformat() for d in hit))
            if not client.scard(name):
                client.delete(name)
        return hit
    except RedisError:
        logger.warning("oneshot_days_redis_unavailable")
        return []


async def days_for(
    shop_id: uuid.UUID | str, platform: str, connector_version: str | None
) -> list[date]:
    """The days to hand to the asking Connector: ``[]`` below 0.3.50 (no Redis call at all)."""
    if not min_version.at_least(connector_version, VERSION):
        return []
    return await asyncio.to_thread(registered, shop_id, platform)


async def clear_after_post(
    shop_id: uuid.UUID | str,
    platform: str,
    source_version: str | None,
    start: date,
    end: date,
) -> list[date]:
    """Called once per accepted ``order_lines`` post: clears the days it covered, from 0.3.50."""
    if not min_version.at_least(source_version, VERSION):
        return []
    return await asyncio.to_thread(clear_covered, shop_id, platform, start, end)
