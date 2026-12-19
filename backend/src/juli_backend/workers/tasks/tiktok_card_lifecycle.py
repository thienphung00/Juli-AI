"""Celery tasks: the TikTok card lifecycle (D418, D419, Q187).

``juli_backend.tiktok_card_retry`` (default queue, hourly beat): for every TikTok shop, the
start-time write of a card whose VN start came and the write retries, so a due start fires with
no ingest. ``juli_backend.tiktok_card_lifecycle`` (no beat; manual run): the full tick, which adds
the quá hạn / close rules and the stored API fields; the shop chain's card step runs it per shop
(``run_shop``). ``services/tiktok_cards``. Neither raises out.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime
from typing import Any

from juli_backend.repositories import utc_now_naive
from juli_backend.services.tiktok_cards import fleet
from juli_backend.services.tiktok_cards.readback import TikTokReadBack
from juli_backend.workers.celery_app import celery_app
from juli_backend.workers.tasks.database import get_async_database_url

TIKTOK_CARD_LIFECYCLE_TASK = "juli_backend.tiktok_card_lifecycle"
TIKTOK_CARD_RETRY_TASK = "juli_backend.tiktok_card_retry"


def _enqueue(run_id: uuid.UUID) -> str:
    from juli_backend.workers.tasks import agent_workflow

    return str(agent_workflow.run_agent_workflow.delay(str(run_id)).id)


async def run_shop(factory: Any, shop_id: uuid.UUID, *, now: datetime) -> int:
    """ETL-R2: one shop's lifecycle tick as the card step of its job chain (after its gold
    rebuild). Returns the agent runs enqueued."""
    result = await fleet.run_one(
        factory, shop_id, now=now, read_back=TikTokReadBack(), enqueue=_enqueue
    )
    return len(result.enqueue)


def _run_fleet(*, retry_only: bool) -> dict[str, int]:
    from juli_backend.database.database import ensure_worker_session_factory

    factory = ensure_worker_session_factory(get_async_database_url())
    summary = asyncio.run(
        fleet.run_all(
            factory,
            now=utc_now_naive(),
            read_back=TikTokReadBack(),
            enqueue=_enqueue,
            retry_only=retry_only,
        )
    )
    return {"shops": summary.shops, "failed": summary.failed, "enqueued": summary.enqueued}


@celery_app.task(name=TIKTOK_CARD_LIFECYCLE_TASK)
def tiktok_card_lifecycle() -> dict[str, int]:
    return _run_fleet(retry_only=False)


@celery_app.task(name=TIKTOK_CARD_RETRY_TASK)
def tiktok_card_retry() -> dict[str, int]:
    return _run_fleet(retry_only=True)


__all__ = [
    "TIKTOK_CARD_LIFECYCLE_TASK",
    "TIKTOK_CARD_RETRY_TASK",
    "run_shop",
    "tiktok_card_lifecycle",
    "tiktok_card_retry",
]
