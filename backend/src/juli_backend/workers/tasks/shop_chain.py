"""Celery tasks of the per-shop job chain (ETL-R2; the steps are ``workers/shop_chain.py``).

* ``juli_backend.shop_ingested``: the ``shop.ingested`` events of one commit. Per shop and
  platform the events are queued in Redis and ONE chain is started when none is pending
  (``SET NX`` on the shop's armed key); a chain already pending takes them in its ``facts`` step.
  When the chain ends (or a step fails) the key is released, and a chain is started again if events
  arrived meanwhile. Without Redis each commit starts its own chain with its events.
* ``juli_backend.shop_chain_step``: one step; it receives the run context the previous step
  returned (Celery passes a parent's result to its link, and runs the link only on success: a
  failed step ends that shop's chain and no other).
* ``juli_backend.shop_chain_catchup`` (beat, 19:00 UTC = 02:00 VN): the full chain for every
  shop with no chain run the day before, the outdated days for the others, and the history
  extensions (``shop_history_extend``, ``product_history_fanout``).

Importing this module registers the dispatcher of ``services/ingest/events.py``: the worker
imports it through the task package, the API at startup (``api/main.py``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from celery import chain
from redis.exceptions import RedisError

from juli_backend.services.ingest import events
from juli_backend.workers import shop_chain
from juli_backend.workers.celery_app import celery_app
from juli_backend.workers.tasks.database import get_async_database_url

logger = logging.getLogger(__name__)

SHOP_INGESTED_TASK = "juli_backend.shop_ingested"
SHOP_CHAIN_STEP_TASK = "juli_backend.shop_chain_step"
CATCHUP_TASK = "juli_backend.shop_chain_catchup"
#: an armed key outlives any chain run (a lost release frees the shop after this)
ARMED_TTL_SECONDS = 3 * 3600
STEP_TIMEOUT_SECONDS = 3300.0


def pending_key(shop_id: str, platform: str) -> str:
    return f"shop_chain:pending:{shop_id}:{platform}"


def armed_key(shop_id: str, platform: str) -> str:
    return f"shop_chain:armed:{shop_id}:{platform}"


def _redis() -> Any:
    """A sync Redis client, or ``None`` without ``REDIS_URL``."""
    from juli_backend.services.kpi_cache.redis_client import resolve_redis_url

    url = resolve_redis_url()
    if not url:
        return None
    import redis

    return redis.Redis.from_url(url, socket_timeout=2.0, socket_connect_timeout=2.0)


def _factory() -> Any:
    from juli_backend.database.database import ensure_worker_session_factory

    return ensure_worker_session_factory(get_async_database_url())


# -- the dispatcher (any process) ------------------------------------------------------------


def dispatch(batch: list[events.ShopIngested]) -> None:
    """``events.set_dispatcher`` target: hand the committed events to a worker."""
    shop_ingested.apply_async(args=([e.to_json() for e in batch],))


events.set_dispatcher(dispatch)


def _register_hooks() -> None:
    """The in-transaction answers of the levels above ingest (``services/ingest/hooks.py``)."""
    from juli_backend.services.ingest import hooks
    from juli_backend.services.shopee_recommendations import fill_queue

    hooks.on_tokens_retired(fill_queue.release_token_leases)


_register_hooks()


# -- coalescing (worker) ---------------------------------------------------------------------


def build_chain(ctx: dict[str, Any]) -> Any:
    names = shop_chain.steps_for(ctx["mode"])
    first, rest = names[0], names[1:]
    return chain(
        shop_chain_step.s(ctx, step=first), *(shop_chain_step.s(step=name) for name in rest)
    )


def start_chain(ctx: dict[str, Any]) -> None:
    build_chain(ctx).apply_async()


def start_or_queue(
    shop_id: str, platform: str, payload: list[dict[str, Any]], *, client: Any = None
) -> str:
    """Queue the events; start the shop's chain unless one is pending. Returns what happened."""
    client = client if client is not None else _redis()
    if client is None or isinstance(client, _NoRedis):
        start_chain(
            shop_chain.new_context(
                shop_id, platform, events=[events.ShopIngested.from_json(e) for e in payload]
            )
        )
        return "started_direct"
    try:
        if payload:
            client.rpush(pending_key(shop_id, platform), *(json.dumps(e) for e in payload))
        armed = client.set(armed_key(shop_id, platform), "1", nx=True, ex=ARMED_TTL_SECONDS)
    except RedisError as exc:
        logger.warning(
            "shop_chain_redis_unavailable",
            extra={"shop_id": shop_id, "error_type": type(exc).__name__},
        )
        return start_or_queue(shop_id, platform, payload, client=_NoRedis())
    if armed:
        start_chain(shop_chain.new_context(shop_id, platform))
        return "started"
    return "queued"


class _NoRedis:
    """Marker: Redis failed for this call, start directly."""


def drain(shop_id: str, platform: str, *, client: Any = None) -> list[dict[str, Any]]:
    """Take every queued event of the shop (atomically)."""
    client = client if client is not None else _redis()
    if client is None or isinstance(client, _NoRedis):
        return []
    pipe = client.pipeline(transaction=True)
    pipe.lrange(pending_key(shop_id, platform), 0, -1)
    pipe.delete(pending_key(shop_id, platform))
    raw, _ = pipe.execute()
    return [json.loads(item) for item in raw]


def release(ctx: dict[str, Any], *, client: Any = None) -> None:
    """Free the shop for its next chain; start one when events arrived during this run."""
    if ctx.get("mode") != shop_chain.MODE_EVENT:
        return
    client = client if client is not None else _redis()
    if client is None:
        return
    shop_id, platform = ctx["shop_id"], ctx["platform"]
    try:
        client.delete(armed_key(shop_id, platform))
        if client.llen(pending_key(shop_id, platform)):
            start_or_queue(shop_id, platform, [], client=client)
    except RedisError as exc:  # the TTL frees the key; the catch-up repairs the shop
        logger.warning(
            "shop_chain_release_failed",
            extra={"shop_id": shop_id, "error_type": type(exc).__name__},
        )


# -- tasks -----------------------------------------------------------------------------------


@celery_app.task(name=SHOP_INGESTED_TASK)
def shop_ingested(payload: list[dict[str, Any]]) -> dict[str, int]:
    by_shop: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for item in payload:
        by_shop[(str(item["shop_id"]), str(item["platform"]))].append(item)
    out: dict[str, int] = defaultdict(int)
    for (shop_id, platform), items in by_shop.items():
        out[start_or_queue(shop_id, platform, items)] += 1
    return dict(out)


def run_step_sync(step: str, ctx: dict[str, Any], *, client: Any = None) -> dict[str, Any]:
    """One step in this worker: the ``facts`` step of an event run first takes the queued
    events; a failing step releases the shop and re-raises (the chain ends there)."""
    names = shop_chain.steps_for(ctx["mode"])
    try:
        if step == names[0] and ctx["mode"] == shop_chain.MODE_EVENT:
            ctx["events"] = list(ctx.get("events", ())) + drain(
                ctx["shop_id"], ctx["platform"], client=client
            )
        ctx = asyncio.run(
            asyncio.wait_for(
                shop_chain.run_step(step, _factory(), ctx), timeout=STEP_TIMEOUT_SECONDS
            )
        )
    except Exception:
        release(ctx, client=client)
        raise
    if step == names[-1]:
        release(ctx, client=client)
    return ctx


@celery_app.task(name=SHOP_CHAIN_STEP_TASK)
def shop_chain_step(ctx: dict[str, Any], *, step: str) -> dict[str, Any]:
    return run_step_sync(step, ctx)


async def _catchup(now: datetime) -> list[tuple[uuid.UUID, str, str]]:
    async with _factory()() as session:
        return await shop_chain.catchup_plan(session, now=now)


@celery_app.task(name=CATCHUP_TASK)
def shop_chain_catchup() -> dict[str, int]:
    """Beat 19:00 UTC (02:00 VN): the nightly catch-up (spec v7 §6.3)."""
    from juli_backend.workers.tasks.product_history import product_history_fanout
    from juli_backend.workers.tasks.shop_ingestion import shop_history_extend

    plan = asyncio.run(_catchup(datetime.now(UTC)))
    counts: dict[str, int] = defaultdict(int)
    for shop_id, platform, mode in plan:
        start_chain(shop_chain.new_context(shop_id, platform, mode=mode))
        counts[mode] += 1
    shop_history_extend.delay()
    product_history_fanout.delay()
    logger.info("shop_chain_catchup", extra=dict(counts))
    return dict(counts)


__all__ = [
    "CATCHUP_TASK",
    "SHOP_CHAIN_STEP_TASK",
    "SHOP_INGESTED_TASK",
    "armed_key",
    "build_chain",
    "dispatch",
    "drain",
    "pending_key",
    "release",
    "run_step_sync",
    "shop_chain_catchup",
    "shop_chain_step",
    "shop_ingested",
    "start_chain",
    "start_or_queue",
]
