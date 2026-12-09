"""Keep the stored Shopee recommendation cards equal to what the engine computes now.

A card stores numbers computed on the inputs of that moment. ``refresh_shop`` compares every open
card (and each of its versions) with the engine version and the inputs fingerprint
(``shopee_recommendations.freshness``), flags the stale ones and recomputes them
(``stale.rerun_stale`` with ``resend``: a card the shop had been sent comes back sent). It is
idempotent: a second run finds every card fresh and writes nothing.

Triggers: after each input write (``schedule_after_commit``, called from the shop-inputs hook once
the writing transaction has committed), once when the API starts after a deploy
(``run_refresh_all`` from the lifespan, in the background), and the daily beat. Each shop runs in
its own session; a failure is counted and logged (type only, never values) and stops no other shop.
"""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, TypeVar

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.observability import describe_error as describe
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.services.kpi_cache import data_version
from juli_backend.services.ops.overview import list_shops
from juli_backend.services.shopee_recommendations import precompute, result_store, stale
from juli_backend.services.shopee_recommendations.loader import load_env

logger = logging.getLogger(__name__)

SHOPEE = "shopee"
ENV_AFTER_WRITE = "RECO_REFRESH_AFTER_WRITE"
ENV_ON_START = "RECO_REFRESH_ON_START"
SessionFactory = Callable[[], Any]
_TASKS: set[asyncio.Task[Any]] = set()
T = TypeVar("T")
#: the attribute a failing step writes on the exception (the exception itself is re-raised)
STEP_ATTR = "_juli_reco_step"


async def _step(name: str, aw: Awaitable[T]) -> T:
    """Run one refresh step; on failure name the step on the exception and re-raise it unchanged."""
    try:
        return await aw
    except Exception as exc:
        if getattr(exc, STEP_ATTR, None) is None:
            try:
                setattr(exc, STEP_ATTR, name)
            except AttributeError:  # an exception type with __slots__: keep the type only
                pass
        raise


def failure_text(exc: BaseException, default_step: str) -> str:
    """``type=X step=Y at file:line in fn <- ...``: type, step and package frames, never values."""
    step = getattr(exc, STEP_ATTR, None) or default_step
    head, _, where = describe(exc).partition(" at ")
    return f"{head} step={step}" + (f" at {where}" if where else "")


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _on(name: str) -> bool:
    if os.environ.get(
        "PYTEST_CURRENT_TEST"
    ):  # tests call the refresh explicitly, never in the back
        return False
    return os.environ.get(name, "1").strip().lower() not in ("0", "false", "no", "off")


async def refresh_shop(
    session: AsyncSession, shop_id: uuid.UUID, *, now: datetime | None = None
) -> dict[str, int]:
    """Flag and recompute the stale open cards of one shop (the caller holds the shop scope and
    commits). Returns the counts; ``{}`` when the shop has no Shopee numbers."""
    moment = (now or _now()).replace(tzinfo=None)
    # imported rows the file marked done are executed at their own date (idempotent)
    from juli_backend.services.planned_changes import backfill_executed

    done = await _step("backfill_executed", backfill_executed(session, shop_id, now=moment))
    env = await _step("load_env", load_env(session, shop_id, now=moment))
    if env is None:
        return {"backfilled": done["executed"]}
    # owner #132: a card on an ingest placeholder item ("sku:…") is withdrawn, never refreshed
    placeholder = await _step(
        "withdraw_placeholder", stale.withdraw_placeholder_cards(session, shop_id, now=moment)
    )
    marked = await _step(
        "mark_stale", stale.mark_stale_by_freshness(session, shop_id, env, now=moment)
    )
    counts = await _step(
        "rerun_stale", stale.rerun_stale(session, shop_id, now=moment, resend=True, env=env)
    )
    # one card, one number: every live card's stored result follows the data (approved / executed
    # cards too; their approval-time result is kept once)
    results = await _step(
        "refresh_shop", result_store.refresh_shop(session, shop_id, env, now=moment)
    )
    return {
        **marked,
        **counts,
        "results_updated": results.updated,
        "results_not_estimable": results.not_estimable,
        "results_failed": results.failed,
        "backfilled": done["executed"],
        "withdrawn_placeholder": placeholder["withdrawn_placeholder"],
        "failed_cards": counts.get("failed_cards", 0) + placeholder["failed_cards"],
    }


@dataclass(frozen=True)
class RefreshSummary:
    shops: int = 0
    failed: int = 0
    stale: int = 0
    refreshed: int = 0


async def refresh_one(factory: SessionFactory, shop_id: uuid.UUID, reason: str) -> dict[str, int]:
    async with factory() as session:
        async with with_shop_scope(session, shop_id):
            counts = await refresh_shop(session, shop_id)
            data_version.bump_after_commit(session, shop_id)
            await _step("commit", session.commit())
    # B8 A9: the worker's loop ends with this call, so it warms inline (bounded by the process
    # semaphore); the bump's own delayed warm then finds the counter already warmed and skips
    if _on(precompute.ENV_WARM):
        try:
            counts["precomputed"] = await precompute.warm_one(factory, shop_id)
        except Exception as exc:  # type only; the endpoint computes what is not stored
            logger.warning("shopee_precompute_failed", extra={"error_type": type(exc).__name__})
    await data_version.flush_pending()  # warm off: the bump still lands before the loop ends
    logger.info(
        "shopee_reco_refresh_shop",
        extra={"shop_id": str(shop_id), "reason": reason, **counts},
    )
    return counts


async def run_refresh_all(factory: SessionFactory, reason: str) -> RefreshSummary:
    """Every Shopee shop, one session each. Idempotent."""
    async with factory() as session:
        shop_ids = [s.shop_id for s in await list_shops(session) if s.platform == SHOPEE]
    failed = stale_n = done = 0
    for shop_id in shop_ids:
        try:
            counts = await refresh_one(factory, shop_id, reason)
        except Exception as exc:  # type + step + frames only: a message can carry client values
            failed += 1
            logger.error(
                "shopee_reco_refresh_shop_failed %s",
                failure_text(exc, "refresh_one"),
                extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
            )
            continue
        stale_n += counts.get("flagged", 0)
        done += counts.get("replaced", 0) + counts.get("revised", 0)
    summary = RefreshSummary(len(shop_ids), failed, stale_n, done)
    logger.info(
        "shopee_reco_refresh",
        extra={
            "reason": reason,
            "shops": summary.shops,
            "failed": summary.failed,
            "stale": summary.stale,
            "refreshed": summary.refreshed,
        },
    )
    return summary


def _spawn(coro: Any) -> None:
    task = asyncio.get_running_loop().create_task(coro)
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


def schedule_on_start(factory: SessionFactory) -> None:
    """Once after a deploy: refresh every Shopee shop in the background (never blocks boot)."""
    if not _on(ENV_ON_START):
        return

    async def go() -> None:
        try:
            await run_refresh_all(factory, "api_start")
        except Exception as exc:
            logger.error(
                "shopee_reco_refresh_start_failed %s",
                failure_text(exc, "run_refresh_all"),
                extra={"error_type": type(exc).__name__},
            )

    _spawn(go())


def schedule_after_commit(session: AsyncSession, shop_id: uuid.UUID, reason: str) -> None:
    """After the writing transaction commits, refresh that shop's cards in the background."""
    if not _on(ENV_AFTER_WRITE):
        return
    from juli_backend.database import database as db

    factory = db._session_factory
    if factory is None:
        return

    def fire(_: Any) -> None:
        async def go() -> None:
            try:
                await refresh_one(factory, shop_id, reason)
            except Exception as exc:
                logger.error(
                    "shopee_reco_refresh_write_failed %s",
                    failure_text(exc, "refresh_one"),
                    extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
                )

        try:
            _spawn(go())
        except RuntimeError:  # no running loop (a sync caller): the daily beat picks it up
            return

    event.listen(session.sync_session, "after_commit", fire, once=True)


__all__ = [
    "RefreshSummary",
    "failure_text",
    "refresh_one",
    "refresh_shop",
    "run_refresh_all",
    "schedule_after_commit",
    "schedule_on_start",
]
