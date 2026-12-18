"""Tag 4 (owner #134): the nightly rebuild of every active Shopee shop's stored days.

The ingest hook (``materialize.after_ingest``) rebuilds the days a post touched, and the daily
``rebuild_outdated`` the days built by an older rule or fee rate. This is the backstop for any
write a hook missed: every night, each active Shopee shop's data days of the last
:data:`SHOPEE_NIGHTLY_DAYS` days are rebuilt from the raw tables (the TikTok shops have their own
``tiktok_layer4_rebuild``). Automatic, no manual step, no shop id in source.

One session per shop; a failing shop is logged with its type, step and package frames (never a
value) and the walk goes on. The walk stops starting shops once :data:`BUDGET_SECONDS` is spent,
inside the worker task's timeout; the shops left are counted and rebuilt the next night.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from juli_backend.core.observability import describe_error as describe
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.services.kpi_cache import data_version
from juli_backend.services.kpi_cache.data_version import bump_after_commit
from juli_backend.services.shopee_analytics import materialize

logger = logging.getLogger(__name__)

SHOPEE = "shopee"
#: the nightly reach: the window a late settlement, a status change or a re-read revises
SHOPEE_NIGHTLY_DAYS = 14
#: the worker task's timeout and the part of it the walk may spend starting shops
TIMEOUT_SECONDS = 3300.0
BUDGET_SECONDS = 3000.0
SessionFactory = Callable[[], Any]
#: the attribute a failing step writes on the exception (the exception is re-raised unchanged)
STEP_ATTR = "_juli_layer4_step"


@dataclass(frozen=True)
class NightlyReport:
    shops: int
    failed: int
    days: int
    skipped: int


async def _step(name: str, aw: Awaitable[Any]) -> Any:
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


async def active_shopee_shops(session: Any) -> list[uuid.UUID]:
    """Every active Shopee shop, through the Ops listing (a SECURITY DEFINER function): the worker
    role runs with RLS on, and a plain ``shops`` read outside a shop scope sees no row (#2367)."""
    from juli_backend.services.ops.overview import list_shops

    listed = await list_shops(session)
    return sorted((s.shop_id for s in listed if s.platform == SHOPEE and s.is_active), key=str)


async def rebuild_shop(session: Any, shop_id: uuid.UUID, *, today: date, days: int) -> int:
    """Rebuild the shop's data days of the ``days`` days ending ``today``. Raises on failure (the
    walk logs it). Returns the days rebuilt."""
    first = today - timedelta(days=days - 1)
    found = await _step("data_days", materialize.data_days(session, shop_id))
    wanted = [d for d in found if first <= d <= today]
    if not wanted:
        return 0
    try:
        async with session.begin_nested():
            written: int = await _step(
                "rebuild", materialize.rebuild_days(session, shop_id, wanted)
            )
    except Exception:
        # A3: the failed days stay queued for rebuild_outdated; the walk commits the mark
        await materialize.mark_failed(session, shop_id, wanted)
        raise
    bump_after_commit(session, shop_id)
    return written


async def run_shopee_rebuild(
    factory: SessionFactory,
    *,
    today: date,
    days: int = SHOPEE_NIGHTLY_DAYS,
    enumerate_fn: Callable[[Any], Awaitable[list[uuid.UUID]]] | None = None,
    rebuild_fn: Callable[..., Awaitable[int]] | None = None,
    clock: Callable[[], float] = time.monotonic,
    scope: Callable[..., Any] | None = with_shop_scope,
    summary_fn: Callable[[Any, uuid.UUID], Awaitable[Any]] | None = None,
) -> NightlyReport:
    """Every active Shopee shop, one session each (see the module docstring). ``summary_fn``
    (the task passes ``ops.overview.refresh_shop_summary``): each shop's Ops Tổng quan row is then
    refreshed in its own session, after the rebuild and whatever its outcome (D10)."""
    enumerate_shops = enumerate_fn or active_shopee_shops
    rebuild = rebuild_fn or rebuild_shop
    async with factory() as session:
        shops = await enumerate_shops(session)
    started = clock()
    failed = total = skipped = 0
    for index, shop_id in enumerate(shops):
        if clock() - started > BUDGET_SECONDS:
            skipped = len(shops) - index
            logger.warning("shopee_layer4_rebuild_budget_spent", extra={"shops_left": skipped})
            break
        try:
            async with factory() as session:
                try:
                    if scope is None:
                        total += await rebuild(session, shop_id, today=today, days=days)
                    else:
                        async with scope(session, shop_id):
                            total += await rebuild(session, shop_id, today=today, days=days)
                except Exception:
                    # A3: the rebuild marked its failed days outdated in this session; commit
                    # that mark before the failure is counted (the rebuilt rows rolled back)
                    await _step("commit", session.commit())
                    raise
                await _step("commit", session.commit())
        except Exception as exc:  # type + step + frames only: a message can carry client values
            failed += 1
            logger.error(
                "shopee_layer4_rebuild_shop_failed %s",
                failure_text(exc, "rebuild"),
                extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
            )
        if summary_fn is not None:
            await _refresh_summary(factory, summary_fn, shop_id)
    await data_version.flush_pending()  # the worker's loop ends with this call: land the bumps
    report = NightlyReport(len(shops), failed, total, skipped)
    logger.info(
        "shopee_layer4_rebuild",
        extra={
            "shops": report.shops,
            "failed": report.failed,
            "days": report.days,
            "skipped": report.skipped,
        },
    )
    return report


async def _refresh_summary(
    factory: SessionFactory,
    summary_fn: Callable[[Any, uuid.UUID], Awaitable[Any]],
    shop_id: uuid.UUID,
) -> None:
    """D10: the shop's Ops summary, so a Connector-fed shop's row (connection, last fetch) is at
    most a day old without "Làm mới". Logged (type and frames only), never a rebuild failure."""
    try:
        async with factory() as session:
            await summary_fn(session, shop_id)
            await session.commit()
    except Exception as exc:  # type + frames only: a message can carry client values
        logger.error(
            "shopee_ops_summary_failed %s",
            failure_text(exc, "ops_summary"),
            extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
        )


__all__ = [
    "BUDGET_SECONDS",
    "SHOPEE_NIGHTLY_DAYS",
    "TIMEOUT_SECONDS",
    "NightlyReport",
    "active_shopee_shops",
    "rebuild_shop",
    "run_shopee_rebuild",
]
