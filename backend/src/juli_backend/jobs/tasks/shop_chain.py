"""Celery tasks of the per-shop job chain (ETL-R2; the steps are ``workers/shop_chain.py``).

* ``juli_backend.shop_ingested``: the ``shop.ingested`` events of one commit. Per shop and
  platform the events are queued in Redis and ONE chain is started when none holds the shop's
  lock (``SET NX`` on its armed key, 1 h TTL, renewed by every step of a live chain); a chain
  already running takes them in its next ``facts`` step. When the chain ends (or a step fails)
  the lock is released, and a chain is started again if events or a catch-up arrived meanwhile.
  A lock left by a killed worker expires within the hour. Without Redis each commit starts its
  own chain with its events.
* ``juli_backend.shop_chain_step``: one step; it receives the run context the previous step
  returned (Celery passes a parent's result to its link, and runs the link only on success: a
  failed step ends that shop's chain and no other).
* ``juli_backend.shop_chain_catchup`` (beat, 19:00 UTC = 02:00 VN): the full chain with the
  whole gold window for EVERY active shop, through the same lock (a shop with a running chain
  gets its catch-up right after it), taking the shop's stranded events; then the history
  extensions (``shop_history_extend``, ``product_history_fanout``).
* ``juli_backend.shop_chain_restart_stranded`` (beat, every 10 minutes): a chain killed mid-run
  (workers stopped for a window) leaves its armed lock until the TTL, and a post meanwhile only
  queues. For each ``shop_chain:pending:*`` list that is non-empty with no armed lock, it starts
  the shop's catch-up through ``start_or_queue``; a live lock or an empty list is left alone.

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

from juli_backend.jobs import shop_chain
from juli_backend.jobs.celery_app import celery_app
from juli_backend.jobs.tasks.database import get_async_database_url
from juli_backend.services.ingest import events

logger = logging.getLogger(__name__)

SHOP_INGESTED_TASK = "juli_backend.shop_ingested"
SHOP_CHAIN_STEP_TASK = "juli_backend.shop_chain_step"
CATCHUP_TASK = "juli_backend.shop_chain_catchup"
RESTART_STRANDED_TASK = "juli_backend.shop_chain_restart_stranded"
#: the shop's lock; every step of a live chain renews it, so only a dead chain's lock expires
ARMED_TTL_SECONDS = 3600
#: a catch-up asked while the shop was locked waits this long for the running chain's release
CATCHUP_TTL_SECONDS = 20 * 3600
STEP_TIMEOUT_SECONDS = 3300.0


_PENDING_PREFIX = "shop_chain:pending:"
_PENDING_PATTERN = f"{_PENDING_PREFIX}*"


def pending_key(shop_id: str, platform: str) -> str:
    return f"shop_chain:pending:{shop_id}:{platform}"


def armed_key(shop_id: str, platform: str) -> str:
    return f"shop_chain:armed:{shop_id}:{platform}"


def catchup_key(shop_id: str, platform: str) -> str:
    return f"shop_chain:catchup:{shop_id}:{platform}"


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
    """``events.set_dispatcher`` target: hand the committed events to a worker. Inside a partner
    reviewer's request (a sample-shop write) nothing is queued: the reviewer writes Juli's rows of
    the sample shop only (P100 S2-G); its nightly reload and catch-up rebuild it."""
    from juli_backend.integrations.tiktok import reviewer_session_active

    if reviewer_session_active():
        logger.info("shop_ingested_reviewer_skipped", extra={"events": len(batch)})
        return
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
    first, rest = shop_chain.STEPS[0], shop_chain.STEPS[1:]
    return chain(
        shop_chain_step.s(ctx, step=first), *(shop_chain_step.s(step=name) for name in rest)
    )


def start_chain(ctx: dict[str, Any]) -> None:
    build_chain(ctx).apply_async()


def start_or_queue(
    shop_id: str,
    platform: str,
    payload: list[dict[str, Any]],
    *,
    client: Any = None,
    catchup: bool = False,
) -> str:
    """Queue the events (or the catch-up); start the shop's chain unless one holds its lock.
    Returns what happened. The chain started is a catch-up when one was asked."""
    client = client if client is not None else _redis()
    if client is None or isinstance(client, _NoRedis):
        start_chain(
            shop_chain.new_context(
                shop_id,
                platform,
                mode=shop_chain.MODE_CATCHUP if catchup else shop_chain.MODE_EVENT,
                events=[events.ShopIngested.from_json(e) for e in payload],
            )
        )
        return "started_direct"
    try:
        if payload:
            client.rpush(pending_key(shop_id, platform), *(json.dumps(e) for e in payload))
        if catchup:
            client.set(catchup_key(shop_id, platform), "1", ex=CATCHUP_TTL_SECONDS)
        armed = client.set(armed_key(shop_id, platform), "1", nx=True, ex=ARMED_TTL_SECONDS)
        mode = shop_chain.MODE_EVENT
        if armed and client.delete(catchup_key(shop_id, platform)):
            mode = shop_chain.MODE_CATCHUP
    except RedisError as exc:
        logger.warning(
            "shop_chain_redis_unavailable",
            extra={"shop_id": shop_id, "error_type": type(exc).__name__},
        )
        return start_or_queue(shop_id, platform, payload, client=_NoRedis(), catchup=catchup)
    if armed:
        start_chain(shop_chain.new_context(shop_id, platform, mode=mode))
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


def renew(ctx: dict[str, Any], *, client: Any = None) -> None:
    """Keep the lock of this live chain (a step can run close to an hour)."""
    client = client if client is not None else _redis()
    if client is None or isinstance(client, _NoRedis):
        return
    try:
        client.expire(armed_key(ctx["shop_id"], ctx["platform"]), ARMED_TTL_SECONDS)
    except RedisError as exc:  # the lock may lapse; the next post re-arms the shop
        logger.warning(
            "shop_chain_renew_failed",
            extra={"shop_id": ctx["shop_id"], "error_type": type(exc).__name__},
        )


def release(ctx: dict[str, Any], *, client: Any = None) -> None:
    """Free the shop for its next chain; start one when events or a catch-up arrived during this
    run."""
    client = client if client is not None else _redis()
    if client is None or isinstance(client, _NoRedis):
        return
    shop_id, platform = ctx["shop_id"], ctx["platform"]
    try:
        client.delete(armed_key(shop_id, platform))
        if client.llen(pending_key(shop_id, platform)) or client.exists(
            catchup_key(shop_id, platform)
        ):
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
    """One step in this worker: it renews the shop's lock; the ``facts`` step first takes the
    queued events (a catch-up takes the ones a lost chain left); a failing step releases the
    shop and re-raises (the chain ends there)."""
    names = shop_chain.STEPS
    try:
        renew(ctx, client=client)
        if step == names[0]:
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


def _close_rules_of(shop_id: uuid.UUID, platform: str) -> str:
    """One inactive shop's close rules; a failure is logged by type and stops no other shop."""
    try:
        asyncio.run(
            shop_chain.run_close_rules(_factory(), shop_id, platform, now=datetime.now(UTC))
        )
    except Exception as exc:  # type only: a message can carry client values
        logger.error(
            "shop_chain_close_rules_failed",
            extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
        )
        return "close_rules_failed"
    return "close_rules"


@celery_app.task(name=CATCHUP_TASK)
def shop_chain_catchup() -> dict[str, int]:
    """Beat 19:00 UTC (02:00 VN): the nightly catch-up (spec v7 §6.3)."""
    from juli_backend.workers.tasks.product_history import product_history_fanout
    from juli_backend.workers.tasks.shop_ingestion import shop_history_extend

    plan = asyncio.run(_catchup(datetime.now(UTC)))
    counts: dict[str, int] = defaultdict(int)
    for shop_id, platform, mode in plan:
        if mode == shop_chain.MODE_CLOSE_RULES:  # an inactive shop: the close rules only
            counts[_close_rules_of(shop_id, platform)] += 1
            continue
        counts[start_or_queue(str(shop_id), platform, [], catchup=True)] += 1  # through the lock
    shop_history_extend.delay()
    product_history_fanout.delay()
    logger.info("shop_chain_catchup", extra=dict(counts))
    return dict(counts)


@celery_app.task(name=RESTART_STRANDED_TASK)
def shop_chain_restart_stranded() -> dict[str, int]:
    """Beat every 10 minutes: restart the chain of a shop whose pending events wait behind an
    expired armed lock (Q248). SCAN, never KEYS; a Redis failure is logged and ends the scan."""
    client = _redis()
    if client is None:
        return {}
    counts: dict[str, int] = defaultdict(int)
    scanned = 0
    try:
        for raw in client.scan_iter(match=_PENDING_PATTERN, count=200):
            key = raw.decode() if isinstance(raw, bytes) else str(raw)
            shop_id, _, platform = key.removeprefix(_PENDING_PREFIX).partition(":")
            scanned += 1
            if not (client.llen(key) and not client.exists(armed_key(shop_id, platform))):
                continue
            outcome = start_or_queue(shop_id, platform, [], client=client, catchup=True)
            counts[outcome] += 1
            logger.info(
                "shop_chain_stranded_restarted",
                extra={"shop_id": shop_id, "platform": platform, "outcome": outcome},
            )
    except RedisError as exc:
        logger.warning("shop_chain_stranded_scan_failed", extra={"error_type": type(exc).__name__})
    logger.info("shop_chain_stranded_scan", extra={"scanned": scanned, **counts})
    return dict(counts)


__all__ = [
    "CATCHUP_TASK",
    "RESTART_STRANDED_TASK",
    "SHOP_CHAIN_STEP_TASK",
    "SHOP_INGESTED_TASK",
    "armed_key",
    "build_chain",
    "catchup_key",
    "dispatch",
    "drain",
    "pending_key",
    "release",
    "renew",
    "run_step_sync",
    "shop_chain_catchup",
    "shop_chain_restart_stranded",
    "shop_chain_step",
    "shop_ingested",
    "start_chain",
    "start_or_queue",
]
