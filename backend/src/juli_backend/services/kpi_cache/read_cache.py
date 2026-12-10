"""Redis read cache for one shop's whole response body, keyed by the shop's ``data_version``.

``cached_read`` is the read-through: it reads the shop's counter (:mod:`data_version`) BEFORE it
computes, then looks up ``shopee:rc:<shop>:<route>:<params digest>:<counter>``. A hit returns the
stored body; a miss computes and stores it under that counter with a short TTL (the safety net
for a write path that bumps nothing). A bump makes every key of the shop unreachable at once.
``store`` is the same write for the precompute job (``shopee_recommendations.precompute``), so a
stored result is read by the endpoint exactly like a cached one, and a missing or older one just
means the endpoint computes.

Fail-open like the envelope caches: no Redis, a Redis error or corrupt JSON all compute.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, cast

from fastapi.encoders import jsonable_encoder
from redis.exceptions import RedisError

from juli_backend.services.kpi_cache import data_version
from juli_backend.services.kpi_cache.redis_client import get_shared_redis_client

logger = logging.getLogger(__name__)

KEY_PREFIX = "shopee:rc:"
#: safety net only: a write that bumped nothing is served for at most this long
DEFAULT_TTL_SECONDS = 60
#: the precompute job's results live at most this long (the counter normally retires them first)
PRECOMPUTED_TTL_SECONDS = 3600


#: the most one request spends waiting on Redis in total (version read + entry read + entry write)
REDIS_BUDGET_SECONDS = 0.3


class RedisBudget:
    """One request's Redis time. Each call gets what is left of the budget; after the first
    timeout (or once the budget is spent) every later call is skipped, so a slow Redis costs a
    request at most ``seconds`` and then the request computes without it (fail open)."""

    def __init__(self, seconds: float = REDIS_BUDGET_SECONDS) -> None:
        self.left = seconds

    async def run(self, awaitable: Awaitable[Any], default: Any = None) -> Any:
        if self.left <= 0:
            close = getattr(awaitable, "close", None)
            if close is not None:
                close()
            return default
        started = time.monotonic()
        try:
            return await asyncio.wait_for(awaitable, timeout=self.left)
        except TimeoutError:
            self.left = 0.0
            logger.warning("read cache redis budget spent")
            return default
        finally:
            self.left = max(0.0, self.left - (time.monotonic() - started))


def params_digest(params: Mapping[str, Any]) -> str:
    text = json.dumps(jsonable_encoder(dict(params)), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()[:24]


def _key(shop_id: uuid.UUID | str, route: str, params: Mapping[str, Any], version: str) -> str:
    return f"{KEY_PREFIX}{shop_id}:{route}:{params_digest(params)}:{version}"


async def lookup(
    shop_id: uuid.UUID | str,
    route: str,
    params: Mapping[str, Any],
    *,
    version: str,
    redis_client: Any,
) -> dict[str, Any] | None:
    """The stored body for counter ``version`` (the shop's current one), or ``None``."""
    try:
        raw = await redis_client.get(_key(shop_id, route, params, version))
        if raw is None:
            return None
        body = json.loads(raw)
    except (RedisError, json.JSONDecodeError) as exc:
        logger.warning("read cache get failed: %s", type(exc).__name__)
        return None
    return body if isinstance(body, dict) else None


async def store(
    shop_id: uuid.UUID | str,
    route: str,
    params: Mapping[str, Any],
    body: dict[str, Any],
    *,
    version: str,
    redis_client: Any | None,
    ttl: int = DEFAULT_TTL_SECONDS,
) -> bool:
    """Write ``body`` under ``version`` (the counter read BEFORE it was computed)."""
    if redis_client is None:
        return False
    try:
        text = json.dumps(jsonable_encoder(body), separators=(",", ":"))
        await redis_client.set(_key(shop_id, route, params, version), text, ex=ttl)
    except (RedisError, TypeError, ValueError) as exc:
        logger.warning("read cache set failed: %s", type(exc).__name__)
        return False
    return True


async def cached_read(
    shop_id: uuid.UUID | str,
    route: str,
    params: Mapping[str, Any],
    compute: Callable[[], Awaitable[dict[str, Any]]],
    *,
    ttl: int = DEFAULT_TTL_SECONDS,
    redis_client: Any | None = None,
    session: Any | None = None,
) -> dict[str, Any]:
    """Serve ``route`` of ``shop_id`` from cache when the counter has not moved, else compute.

    An exception from ``compute`` (a refusal such as no data) propagates and is never cached."""
    if session is not None and data_version.has_pending(session):
        return await compute()
    client = redis_client if redis_client is not None else get_shared_redis_client()
    budget = RedisBudget()
    # a write this process committed a moment ago: wait for its bump (bounded by the budget)
    await budget.run(data_version.wait_inflight(shop_id))
    version = await budget.run(data_version.current(shop_id, client))
    if version is None:
        return await compute()
    hit = await budget.run(lookup(shop_id, route, params, version=version, redis_client=client))
    if hit is not None:
        logger.info("shopee_read_cache_hit", extra={"route": route})
        return cast(dict[str, Any], hit)
    body = await compute()
    await budget.run(
        store(shop_id, route, params, body, version=version, redis_client=client, ttl=ttl)
    )
    return body


__all__ = [
    "DEFAULT_TTL_SECONDS",
    "PRECOMPUTED_TTL_SECONDS",
    "RedisBudget",
    "cached_read",
    "lookup",
    "params_digest",
    "store",
]
