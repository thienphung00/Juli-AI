"""Per-shop ``data_version``: the counter that makes a cached read impossible to serve stale.

Every write that can change what a shop's analytics or recommendation screens show bumps the
shop's counter (Redis ``INCR``): the ingest hook, the rebuild jobs, rule / cost edits, and any
ORM write to a watched table (recommendation cards, plans, rules). A cached response is keyed by
the counter it was computed under (:mod:`read_cache`), so one bump retires every cached response
of that shop at once.

A bump is registered with :func:`bump_after_commit` and runs after the writing transaction has
committed (bumping first would let a reader re-cache the old data under the new number). Without
Redis, or when Redis fails, nothing is cached and every read computes: the cache fails open.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import uuid
from collections.abc import Callable, Iterable
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy import event
from sqlalchemy.orm import Session

from juli_backend.services.kpi_cache.redis_client import get_shared_redis_client

logger = logging.getLogger(__name__)

KEY_PREFIX = "shopee:dv:"
_PENDING = "juli_data_version_pending"
_TASKS: set[asyncio.Task[Any]] = set()
#: called with the shop ids after their counters were bumped (the precompute job registers here)
_AFTER_BUMP: list[Callable[[set[uuid.UUID]], None]] = []


def after_bump(callback: Callable[[set[uuid.UUID]], None]) -> None:
    """Register ``callback(shop_ids)``, run (sync, must not block) after each bump."""
    if callback not in _AFTER_BUMP:
        _AFTER_BUMP.append(callback)


async def flush_pending() -> None:
    """Wait for the bumps already scheduled (a job that must read the NEW counter calls this)."""
    if _TASKS:
        await asyncio.gather(*list(_TASKS), return_exceptions=True)


#: tables whose ORM writes retire the shop's cached reads (all carry ``shop_id``)
WATCHED_PREFIXES: tuple[str, ...] = (
    "shop_proposal",
    "action_card",
    "planned_change",
    "shop_reco_",
    "shop_rule",
    "shopee_plan_",
    "shopee_reco_",
    "shopee_opportunities",
    "shop_metrics_daily",
    "shop_channel_metrics_daily",
    "shop_daily_",
    "shop_metric_rankings",
    "shopee_fill_jobs",
    "card_events",
)


def key(shop_id: uuid.UUID | str) -> str:
    return f"{KEY_PREFIX}{shop_id}"


async def current(shop_id: uuid.UUID | str, redis_client: Any | None) -> str | None:
    """The shop's counter as text, ``None`` without Redis or on a Redis failure (the caller then
    does not cache). A missing counter (first use, a flush, an eviction) is not "0": it is set
    to a fresh random integer (``SET NX``, still an ``INCR``-able number), so no entry stored
    under an earlier value of the counter can ever match again."""
    if redis_client is None:
        return None
    try:
        raw = await redis_client.get(key(shop_id))
        if raw is None:
            await redis_client.set(key(shop_id), str(secrets.randbits(62)), nx=True)
            raw = await redis_client.get(key(shop_id))
    except RedisError as exc:
        logger.warning("data_version read failed: %s", type(exc).__name__)
        return None
    return None if raw is None else str(raw)


async def bump(shop_ids: Iterable[uuid.UUID | str], redis_client: Any | None = None) -> bool:
    """Increment the counter of each shop now. Best effort: returns whether every INCR stuck."""
    client = redis_client if redis_client is not None else get_shared_redis_client()
    if client is None:
        return False
    ok = True
    for shop_id in shop_ids:
        try:
            # an evicted counter must not restart at 1 (an old entry could match): seed first
            await client.set(key(shop_id), str(secrets.randbits(62)), nx=True)
            await client.incr(key(shop_id))
        except RedisError as exc:
            ok = False
            logger.warning("data_version bump failed: %s", type(exc).__name__)
    return ok


async def _bump_then_notify(shop_ids: set[uuid.UUID]) -> None:
    if not await bump(sorted(shop_ids, key=str)):
        return
    for callback in _AFTER_BUMP:
        try:
            callback(shop_ids)
        except Exception:  # a warmer must never break a bump
            logger.warning("data_version after-bump callback failed", exc_info=True)


def _spawn(shop_ids: set[uuid.UUID]) -> None:
    try:
        task = asyncio.get_running_loop().create_task(_bump_then_notify(shop_ids))
    except RuntimeError:  # no running loop (a sync caller): the read cache's TTL bounds it
        return
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


def _outermost(session: Session) -> bool:
    """False while a SAVEPOINT is the current transaction: its release / rollback events fire the
    same session events as the real ones and must not decide anything."""
    return not session.in_nested_transaction()


def _on_commit(session: Session) -> None:
    if not _outermost(session):
        return
    pending: set[uuid.UUID] = session.info.pop(_PENDING, set())
    if pending:
        _spawn(pending)


def _on_rollback(session: Session) -> None:
    if _outermost(session):
        session.info.pop(_PENDING, None)


def bump_after_commit(session: Any, shop_id: uuid.UUID) -> None:
    """Bump ``shop_id``'s counter once ``session``'s OUTERMOST transaction has committed.

    The shop is only put in a pending set on the session. A released SAVEPOINT leaves the set
    alone, a rolled-back SAVEPOINT leaves it alone too (the write that asked for the bump may
    be outside it), and a real rollback drops it."""
    install_write_watch()
    sync_session: Session = getattr(session, "sync_session", session)
    sync_session.info.setdefault(_PENDING, set()).add(shop_id)


def has_pending(session: Any) -> bool:
    """True while ``session`` holds an uncommitted write to a watched table: a read in that
    transaction must see its own write, so it never goes through the cache."""
    sync_session: Session = getattr(session, "sync_session", session)
    return bool(sync_session.info.get(_PENDING))


def _on_flush(sync_session: Session, _ctx: Any) -> None:
    try:
        for obj in (*sync_session.new, *sync_session.dirty, *sync_session.deleted):
            table = getattr(obj, "__tablename__", None)
            shop_id = getattr(obj, "shop_id", None)
            if (
                isinstance(table, str)
                and shop_id is not None
                and table.startswith(WATCHED_PREFIXES)
            ):
                bump_after_commit(sync_session, uuid.UUID(str(shop_id)))
    except Exception:  # the watch must never fail the write it observes
        logger.warning("data_version write watch failed", exc_info=True)


_installed = False


def install_write_watch() -> None:
    """Listen on every ORM session for writes to :data:`WATCHED_PREFIXES` tables (idempotent)."""
    global _installed
    if not _installed:
        event.listen(Session, "after_flush", _on_flush)
        event.listen(Session, "after_commit", _on_commit)
        event.listen(Session, "after_rollback", _on_rollback)
        _installed = True


__all__ = [
    "WATCHED_PREFIXES",
    "after_bump",
    "flush_pending",
    "bump",
    "bump_after_commit",
    "current",
    "has_pending",
    "install_write_watch",
    "key",
]
