"""B8 A9: the Đề xuất reads, stored by a job and read by the endpoint.

``recommendations/plan`` (3.2-3.4 s), ``matrix`` (2.1 s) and ``recommendations`` (1.7-2.0 s) are
built here for the shop's default request, on every ``data_version`` bump (ingest, rebuild, rule
or cost edit, card write; coalesced, 5 s after the first bump) and in the daily refresh, and
written to the shop's read cache (:mod:`kpi_cache.read_cache`) under the counter they were
computed with. The endpoints read them through :func:`read`; a result missing (never stored, TTL)
or older than the counter (a bump since) is simply not found, and the endpoint computes on the
fly and stores it. No table, no migration: Postgres stays the source of truth.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.services.kpi_cache import data_version, read_cache
from juli_backend.services.kpi_cache.redis_client import get_shared_redis_client
from juli_backend.services.metrics import Platform
from juli_backend.services.shop_proposals import lifecycle

logger = logging.getLogger(__name__)

PLAN = "reco.plan"
CARDS = "reco.cards"
MATRIX = "demo.matrix"
#: an on-the-fly result lives this long (the counter retires it sooner)
LIVE_TTL_SECONDS = 300
ENV_WARM = "SHOPEE_PRECOMPUTE_AFTER_BUMP"
WARM_DELAY_SECONDS = 5.0
#: warms running at once in one process
WARM_CONCURRENCY = 1

_scheduled: set[uuid.UUID] = set()
_warming: set[uuid.UUID] = set()
_dirty: set[uuid.UUID] = set()
_TASKS: set[asyncio.Task[Any]] = set()


def _day(now: datetime | None) -> str:
    return lifecycle.vn_today(now).isoformat()  # L5: the VN day the read cache is keyed on


def _hour(now: datetime | None) -> str:
    """Card expiry is time-based (``expire_old``: a sent card leaves the list N days after it
    was sent) and no write marks it, so the key of every card-dependent read holds the HOUR: an
    expiring card is out of the list at most one hour late, and a key never outlives its hour."""
    return (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H")


def plan_params(*, audience: str, now: datetime) -> dict[str, Any]:
    return {"audience": audience, "day": _day(now), "hour": _hour(now)}


def cards_params(*, now: datetime | None, **query: Any) -> dict[str, Any]:
    return {**query, "day": _day(now), "hour": _hour(now)}


def matrix_params(
    args: dict[str, Any], sort: str, limit: int | None, *, now: datetime | None = None
) -> dict[str, Any]:
    """The matrix attaches card refs (card-dependent), so its key holds the hour like the others."""
    return {**args, "sort": sort, "limit": limit, "hour": _hour(now)}


async def read(
    session: AsyncSession,
    shop_id: uuid.UUID,
    route: str,
    params: dict[str, Any],
    compute: Callable[[], Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    """The stored result for the current counter, else ``compute()`` (stored for next time)."""
    return await read_cache.cached_read(
        shop_id, route, params, compute, ttl=LIVE_TTL_SECONDS, session=session
    )


async def matrix_body(
    session: AsyncSession,
    shop_id: uuid.UUID,
    platform: str,
    args: dict[str, Any],
    sort: str,
    limit: int | None,
) -> dict[str, Any]:
    """The Dữ liệu shop / Đề xuất matrix body (``GET /demo/shopee/matrix``), cards attached."""
    from juli_backend.services import shopee_recommendations as reco
    from juli_backend.services.shopee_analytics import queries

    body = await queries.matrix(session, shop_id, platform=platform, sort=sort, limit=limit, **args)
    return await reco.attach_card_refs(session, shop_id, "matrix", body, audience="seller")


async def warm_shop(
    session: AsyncSession, shop_id: uuid.UUID, *, now: datetime | None = None
) -> int:
    """Compute a Shopee shop's default plan, recommendation list and matrix and store them under
    the CURRENT counter (read before computing). The caller holds the shop scope. Returns how many
    were stored; a part that fails (no data yet) is skipped and left to the endpoint."""
    from juli_backend.services.shopee_recommendations import month_plan, service

    client = get_shared_redis_client()
    version = await data_version.current(shop_id, client)
    if version is None:
        return 0
    moment = (now or datetime.now(UTC)).replace(tzinfo=None)
    args: dict[str, Any] = {
        "period": "auto",
        "month": None,
        "start": None,
        "end": None,
        "as_of": None,
    }
    parts: list[tuple[str, dict[str, Any], Callable[[], Awaitable[dict[str, Any]]]]] = [
        (
            PLAN,
            plan_params(audience="seller", now=moment),
            lambda: month_plan._plan_with_month(session, shop_id, now=moment, audience="seller"),
        ),
        (
            CARDS,
            cards_params(
                audience="seller",
                family=None,
                section=None,
                status=None,
                xep_theo="diem",
                product_id=None,
                queue="top",
                now=None,
            ),
            lambda: service._list_cards(session, shop_id, audience="seller"),
        ),
        (
            MATRIX,
            matrix_params(args, "gmv", None),
            lambda: matrix_body(session, shop_id, "shopee", args, "gmv", None),
        ),
    ]
    stored = 0
    for route, params, compute in parts:
        try:
            body = await compute()
        except Exception as exc:  # no data yet / a refusal: the endpoint answers it live
            logger.info(
                "shopee_precompute_skipped", extra={"route": route, "error": type(exc).__name__}
            )
            await session.rollback()
            continue
        if await read_cache.store(
            shop_id,
            route,
            params,
            body,
            version=version,
            redis_client=client,
            ttl=read_cache.PRECOMPUTED_TTL_SECONDS,
        ):
            stored += 1
    return stored


#: a warm of the same counter within this many seconds is not repeated
RECENT_WARM_SECONDS = 120.0
_warmed: dict[uuid.UUID, tuple[str, float]] = {}
_gate: tuple[asyncio.AbstractEventLoop, asyncio.Semaphore] | None = None


def _warm_gate() -> asyncio.Semaphore:
    """ONE warm at a time per process (a warm holds a DB connection for ~8 s): a burst of ingests
    across shops queues here instead of taking the API pool. Rebuilt per event loop (a Celery
    task runs its own ``asyncio.run``)."""
    global _gate
    loop = asyncio.get_running_loop()
    if _gate is None or _gate[0] is not loop:
        _gate = (loop, asyncio.Semaphore(WARM_CONCURRENCY))
    return _gate[1]


async def warm_one(factory: Callable[[], Any], shop_id: uuid.UUID) -> int:
    """One Shopee shop in its own session and scope (a TikTok or unknown shop stores nothing).
    Skipped when this process already stored the shop's current counter (the daily refresh warms
    inline and its own bump would otherwise schedule a second warm)."""
    from juli_backend.database import Shop
    from juli_backend.database.tenant_context import with_shop_scope

    await data_version.flush_pending()
    async with _warm_gate():
        version = await data_version.current(shop_id, get_shared_redis_client())
        last = _warmed.get(shop_id)
        if version is None or (
            last is not None
            and last[0] == version
            and time.monotonic() - last[1] < RECENT_WARM_SECONDS
        ):
            return 0
        async with factory() as session:
            async with with_shop_scope(session, shop_id):
                shop = await session.get(Shop, shop_id)
                if shop is None or shop.platform != Platform.shopee:
                    return 0
                stored = await warm_shop(session, shop_id)
        if stored:
            _warmed[shop_id] = (version, time.monotonic())
        return stored


def _enabled() -> bool:
    # tests call warm_shop explicitly; a bump task can outlive its test, so "under pytest" is
    # read from the loaded modules, not only from PYTEST_CURRENT_TEST
    if os.environ.get("PYTEST_CURRENT_TEST") or "pytest" in sys.modules:
        return False
    return os.environ.get(ENV_WARM, "1").strip().lower() not in ("0", "false", "no", "off")


def schedule_after_bump(shop_ids: set[uuid.UUID]) -> None:
    """The :func:`data_version.after_bump` callback: warm each bumped shop once, after a short
    delay so a burst of writes (one ingest run) is built once, from the newest counter."""
    if not _enabled():
        return
    from juli_backend.database import database as db

    factory = db._session_factory
    if factory is None:
        return
    _schedule(factory, shop_ids)


def _schedule(factory: Callable[[], Any], shop_ids: set[uuid.UUID]) -> None:
    """At most ONE queued-or-running warm per shop. A bump while the shop's warm is still
    sleeping is covered by it (it reads the newest counter when it wakes); a bump while it is
    running marks the shop dirty, and the running task warms once more when it ends."""
    for shop_id in shop_ids:
        if shop_id in _scheduled:
            if shop_id in _warming:
                _dirty.add(shop_id)
            continue
        _scheduled.add(shop_id)
        task = asyncio.get_running_loop().create_task(_delayed(factory, shop_id))
        _TASKS.add(task)
        task.add_done_callback(_TASKS.discard)


async def _delayed(factory: Callable[[], Any], shop_id: uuid.UUID) -> None:
    again = False
    try:
        await asyncio.sleep(WARM_DELAY_SECONDS)
        _warming.add(shop_id)
        await warm_one(factory, shop_id)
    except Exception as exc:  # type only: a message can carry client values
        logger.error("shopee_precompute_failed", extra={"error_type": type(exc).__name__})
    finally:
        _warming.discard(shop_id)
        _scheduled.discard(shop_id)
        again = shop_id in _dirty
        _dirty.discard(shop_id)
    if again:
        _schedule(factory, {shop_id})


data_version.after_bump(schedule_after_bump)
data_version.install_write_watch()

__all__ = [
    "CARDS",
    "MATRIX",
    "PLAN",
    "cards_params",
    "matrix_body",
    "matrix_params",
    "plan_params",
    "read",
    "schedule_after_bump",
    "warm_one",
    "warm_shop",
]
