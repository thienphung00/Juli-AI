"""batch-1201-c R2 (owner D6, changes #101): pauses between payment tries of an unpaid order.

``GET /v1/connector/shopee/read-days`` names the orders that completed with no settlement
(``unsettled_orders``, keyed refs). Before, every call named all of them, so the Connector opened
the same payment pages night after night. Now an order handed out is paused: it is named again
1 day later, then 2, 4 and 7 days later, then every 7 days, until it settles or leaves the 30-day
window (never dropped inside it). The days are VN days, so a run a few minutes earlier than the
day before is not pushed back a whole day.

The tries live in Redis (``juli:ingest:unpaid:<shop>:<ref>`` = ``<tries>|<next VN day>``, kept
past the window). Without Redis, or on a Redis error, nothing is paused: losing Redis costs at most
one extra try per order, never a missed one.
"""

from __future__ import annotations

import logging
import uuid
from datetime import date, timedelta
from typing import Any, Protocol

logger = logging.getLogger(__name__)

#: Days between tries: after the 1st try 1 day, then 2, then 4, then 7 (and 7 from then on).
RETRY_GAPS_DAYS: tuple[int, ...] = (1, 2, 4, 7)
#: A record outlives the 30-day window (the order then leaves the list by itself).
RECORD_TTL = timedelta(days=35)
_KEY_PREFIX = "juli:ingest:unpaid:"
_DATASET = "order_income_unsettled"


def gap_after(tries: int) -> int:
    """Days to wait after the ``tries``-th try (1-based)."""
    return RETRY_GAPS_DAYS[min(max(tries, 1), len(RETRY_GAPS_DAYS)) - 1]


def _key(shop_id: uuid.UUID, ref: str) -> str:
    return f"{_KEY_PREFIX}{shop_id}:{ref}"


def _parse(value: Any) -> tuple[int, date] | None:
    tries, _, day = str(value or "").partition("|")
    try:
        return int(tries), date.fromisoformat(day)
    except ValueError:
        return None


class UnpaidRetryStore(Protocol):
    async def load(self, keys: list[str]) -> dict[str, str] | None:
        """key -> stored value for the keys that have one; ``None`` when the store cannot answer."""

    async def save(self, values: dict[str, str], ttl_seconds: int) -> None: ...


class InMemoryUnpaidRetries:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def load(self, keys: list[str]) -> dict[str, str] | None:
        return {k: self.values[k] for k in keys if k in self.values}

    async def save(self, values: dict[str, str], ttl_seconds: int) -> None:
        self.values.update(values)


class RedisUnpaidRetries:
    def __init__(self, redis_client: Any) -> None:
        self._redis = redis_client

    async def load(self, keys: list[str]) -> dict[str, str] | None:
        from redis.exceptions import RedisError

        if not keys:
            return {}
        try:
            got = await self._redis.mget(keys)
        except (RedisError, OSError) as exc:
            logger.warning("unpaid_retry_unavailable", extra={"error_type": type(exc).__name__})
            return None
        return {k: v for k, v in zip(keys, got, strict=True) if v is not None}

    async def save(self, values: dict[str, str], ttl_seconds: int) -> None:
        from redis.exceptions import RedisError

        if not values:
            return
        try:
            pipe = self._redis.pipeline(transaction=False)
            for key, value in values.items():
                pipe.set(key, value, ex=ttl_seconds)
            await pipe.execute()
        except (RedisError, OSError) as exc:
            logger.warning("unpaid_retry_unavailable", extra={"error_type": type(exc).__name__})


class _DefaultStore:
    """Redis through the shared client (bound to the running loop, so fetched per call)."""

    def _store(self) -> RedisUnpaidRetries | None:
        from juli_backend.services.kpi_cache.redis_client import get_shared_redis_client

        client = get_shared_redis_client()
        return RedisUnpaidRetries(client) if client is not None else None

    async def load(self, keys: list[str]) -> dict[str, str] | None:
        store = self._store()
        return await store.load(keys) if store is not None else None

    async def save(self, values: dict[str, str], ttl_seconds: int) -> None:
        store = self._store()
        if store is not None:
            await store.save(values, ttl_seconds)


_store: UnpaidRetryStore | None = None


def set_unpaid_retry_store(store: UnpaidRetryStore | None) -> None:
    global _store
    _store = store


def get_unpaid_retry_store() -> UnpaidRetryStore:
    global _store
    if _store is None:
        _store = _DefaultStore()
    return _store


def _refs(answer: dict[str, Any]) -> dict[str, list[str]]:
    refs = answer.get("unsettled_orders")
    return refs if isinstance(refs, dict) else {}


async def due_only(answer: dict[str, Any], *, shop_id: uuid.UUID, today: date) -> dict[str, Any]:
    """``answer`` without the refs still paused on ``today`` (VN); an order day left with no ref
    leaves the ``order_income_unsettled`` day list too. Unchanged when the store cannot answer."""
    refs = _refs(answer)
    if not refs:
        return answer
    keys = [_key(shop_id, r) for day_refs in refs.values() for r in day_refs]
    stored = await get_unpaid_retry_store().load(keys)
    if stored is None:
        return answer
    kept: dict[str, list[str]] = {}
    for day, day_refs in refs.items():
        due = [r for r in day_refs if _due(stored.get(_key(shop_id, r)), today)]
        if due:
            kept[day] = due
    out = {**answer}
    out.pop("unsettled_orders", None)
    if kept:
        out["unsettled_orders"] = kept
    datasets = answer.get("datasets")
    if isinstance(datasets, dict) and _DATASET in datasets:
        days = [d for d in datasets[_DATASET]["missing"] if d in kept]
        rest = {k: v for k, v in datasets.items() if k != _DATASET}
        out["datasets"] = {**rest, _DATASET: {"missing": days}} if days else rest
    return out


def _due(value: str | None, today: date) -> bool:
    parsed = _parse(value)
    return parsed is None or parsed[1] <= today


async def note_handed_out(answer: dict[str, Any], *, shop_id: uuid.UUID, today: date) -> None:
    """Record one more try for every ref in the answer the Connector is given: its next day is
    ``today`` + the gap for that try."""
    refs = [r for day_refs in _refs(answer).values() for r in day_refs]
    if not refs:
        return
    store = get_unpaid_retry_store()
    keys = [_key(shop_id, r) for r in refs]
    stored = await store.load(keys) or {}
    values: dict[str, str] = {}
    for key in keys:
        parsed = _parse(stored.get(key))
        tries = (parsed[0] if parsed else 0) + 1
        values[key] = f"{tries}|{(today + timedelta(days=gap_after(tries))).isoformat()}"
    await store.save(values, int(RECORD_TTL.total_seconds()))
