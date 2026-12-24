"""One-shot re-read days of a shop (GAP-g2-nov-unconfirmed-cancels-w2; D615, D617, D640 c).

The owner registers days older than the 30-day read window that a Connector must read once
more (``scripts/register_oneshot_days.py``). They live in one Redis set per shop and platform
(``read_days:oneshot:<shop_id>:<platform>``, ISO days, 45-day TTL): no table, no migration, and
nothing in ``ops_system_settings``. ``read_days`` hands them out as the dataset
``order_lines_oneshot`` to a Connector at least 0.3.50. Each day is stored with the time it was
registered (hash day -> UTC ISO time). A day is cleared lazily by ``read_days``, commit-safely:
when a COMMITTED Shopee ``order_lines`` payload from a Connector >= 0.3.50 covers it and was
received after the day was registered (one query, only when the hash is not empty). An empty hash
deletes the key. Without Redis or on a Redis error every read answers "none" and nothing is
cleared: the answer never fails on this.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.ingest import IngestRawPayload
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


def _text(item: Any) -> str:
    return item.decode() if isinstance(item, bytes) else str(item)


def _naive_utc(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment


def _decode(raw: dict[Any, Any]) -> dict[date, datetime]:
    days: dict[date, datetime] = {}
    for day, at in raw.items():
        try:
            days[date.fromisoformat(_text(day))] = _naive_utc(datetime.fromisoformat(_text(at)))
        except ValueError:
            logger.warning("oneshot_day_unreadable")
    return dict(sorted(days.items()))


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
    now: datetime | None = None,
    client: Any = None,
) -> list[date]:
    """Add ``days`` to the shop's hash (all or none; a day registered again gets a new time) and
    return the whole stored set, oldest first."""
    kept = check_days(days, today)
    client = client if client is not None else _client()
    if client is None:
        raise RuntimeError("no Redis (REDIS_URL unset)")
    at = _naive_utc(now or datetime.now(UTC)).isoformat()
    name = key(shop_id, platform)
    client.hset(name, mapping={d.isoformat(): at for d in kept})
    client.expire(name, TTL_SECONDS)
    return list(_decode(client.hgetall(name)))


def registered(
    shop_id: uuid.UUID | str, platform: str, *, client: Any = None
) -> dict[date, datetime]:
    """The shop's registered days with their registration time; ``{}`` without Redis or on a
    Redis error."""
    try:
        client = client if client is not None else _client()
        if client is None:
            return {}
        return _decode(client.hgetall(key(shop_id, platform)))
    except RedisError:
        logger.warning("oneshot_days_redis_unavailable")
        return {}


def drop(
    shop_id: uuid.UUID | str, platform: str, days: Iterable[date], *, client: Any = None
) -> None:
    """Remove ``days``; an empty hash deletes the key. Redis trouble drops nothing."""
    gone = [d.isoformat() for d in days]
    if not gone:
        return
    try:
        client = client if client is not None else _client()
        if client is None:
            return
        name = key(shop_id, platform)
        client.hdel(name, *gone)
        if not client.hlen(name):
            client.delete(name)
    except RedisError:
        logger.warning("oneshot_days_redis_unavailable")


async def _covered(
    session: AsyncSession, shop_id: uuid.UUID, platform: str, regs: dict[date, datetime]
) -> set[date]:
    """The registered days a committed ``order_lines`` payload from a Connector >= 0.3.50 covers
    and that was received after the day was registered. One query."""
    rows = (
        await session.execute(
            select(
                IngestRawPayload.source_version,
                IngestRawPayload.period_start,
                IngestRawPayload.period_end,
                IngestRawPayload.received_at,
            ).where(
                IngestRawPayload.shop_id == shop_id,
                IngestRawPayload.platform == platform,
                IngestRawPayload.dataset == "order_lines",
                IngestRawPayload.period_end >= min(regs),
                IngestRawPayload.received_at >= min(regs.values()),
            )
        )
    ).all()
    covered: set[date] = set()
    for version, start, end, received in rows:
        if not min_version.at_least(version, VERSION):
            continue
        got = _naive_utc(received)
        covered |= {d for d, at in regs.items() if start <= d <= end and got >= at}
    return covered


async def days_for(
    session: AsyncSession,
    shop_id: uuid.UUID,
    platform: str,
    connector_version: str | None,
) -> list[date]:
    """The days to hand to the asking Connector, oldest first. Below 0.3.50: ``[]`` with no Redis
    and no SQL call. Otherwise one HGETALL, and (only when it is not empty) one query whose
    covered days are dropped and left out."""
    if not min_version.at_least(connector_version, VERSION):
        return []
    regs = await asyncio.to_thread(registered, shop_id, platform)
    if not regs:
        return []
    done = await _covered(session, shop_id, platform, regs)
    if done:
        await asyncio.to_thread(drop, shop_id, platform, done)
    return [d for d in regs if d not in done]
