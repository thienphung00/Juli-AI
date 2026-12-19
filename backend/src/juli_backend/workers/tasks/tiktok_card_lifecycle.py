"""Celery task: the TikTok card lifecycle tick, every 15 minutes (D418, D419).

``juli_backend.tiktok_card_lifecycle`` (default queue): for every TikTok shop, the start-time
write of a card whose VN start came, the write retries, the quá hạn / close rules and the stored
API fields (``services/tiktok_cards``). Never raises out.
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


@celery_app.task(name=TIKTOK_CARD_LIFECYCLE_TASK)
def tiktok_card_lifecycle() -> dict[str, int]:
    from juli_backend.database.database import ensure_worker_session_factory

    factory = ensure_worker_session_factory(get_async_database_url())
    summary = asyncio.run(
        fleet.run_all(factory, now=utc_now_naive(), read_back=TikTokReadBack(), enqueue=_enqueue)
    )
    return {"shops": summary.shops, "failed": summary.failed, "enqueued": summary.enqueued}


__all__ = ["TIKTOK_CARD_LIFECYCLE_TASK", "run_shop", "tiktok_card_lifecycle"]
