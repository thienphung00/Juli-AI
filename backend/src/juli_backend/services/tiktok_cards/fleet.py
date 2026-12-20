"""Every TikTok shop's lifecycle tick, one shop per session and scope. The hourly beat runs it
retry-only (Q187); the full tick is the card step of each shop's chain.

The retry-only run skips a shop that is not active (owner 2026-12-20): no start-time write and no
retry for it. Its cards are still closed by the 02:00 catch-up's close rules. The full run keeps
every TikTok shop (it is the manual run; the chain goes shop by shop, over its own active list).

Never raises: a shop that fails is counted and logged by error type only (a message can carry
client values). The runs a tick started are enqueued only after that shop's commit.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.services.ops.overview import list_shops
from juli_backend.services.tiktok_cards import jobs

logger = logging.getLogger(__name__)

PLATFORM = "tiktok"


@dataclass(frozen=True)
class FleetSummary:
    shops: int = 0
    failed: int = 0
    enqueued: int = 0


async def run_one(
    factory: Any,
    shop_id: uuid.UUID,
    *,
    now: datetime,
    read_back: jobs.ReadBack,
    enqueue: Callable[[uuid.UUID], object],
    retry_only: bool = False,
) -> jobs.TickResult:
    async with factory() as session:
        async with with_shop_scope(session, shop_id):
            result = await jobs.tick(
                session, shop_id, now=now, read_back=read_back, retry_only=retry_only
            )
            await session.commit()
    for run_id in result.enqueue:
        enqueue(run_id)
    return result


async def run_all(
    factory: Any,
    *,
    now: datetime,
    read_back: jobs.ReadBack,
    enqueue: Callable[[uuid.UUID], object],
    retry_only: bool = False,
) -> FleetSummary:
    try:
        async with factory() as session:
            shop_ids = [
                s.shop_id
                for s in await list_shops(session)
                if s.platform == PLATFORM and (s.is_active or not retry_only)
            ]
    except Exception as exc:
        logger.error("tiktok_card_lifecycle_list_failed", extra={"error_type": type(exc).__name__})
        return FleetSummary(failed=1)
    failed = enqueued = 0
    for shop_id in shop_ids:
        try:
            result = await run_one(
                factory,
                shop_id,
                now=now,
                read_back=read_back,
                enqueue=enqueue,
                retry_only=retry_only,
            )
        except Exception as exc:
            failed += 1
            logger.error(
                "tiktok_card_lifecycle_shop_failed",
                extra={"shop_id": str(shop_id), "error_type": type(exc).__name__},
            )
            continue
        enqueued += len(result.enqueue)
    summary = FleetSummary(len(shop_ids), failed, enqueued)
    logger.info(
        "tiktok_card_lifecycle",
        extra={"shops": summary.shops, "failed": summary.failed, "enqueued": summary.enqueued},
    )
    return summary
