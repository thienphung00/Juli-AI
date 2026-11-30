"""Celery beat task: the nightly rebuild of every active Shopee shop's stored days (tag 4).

``juli_backend.shopee_layer4_rebuild`` (default queue, nightly 22:27 UTC = 05:27 UTC+7, after the
TikTok layer-4 rebuild): ``services/shopee_analytics/nightly.run_shopee_rebuild`` rebuilds each
active Shopee shop's data days of the last 14 days, one session per shop; a failing shop is logged
(type, step, frames) and never stops the rest. Bounded by the task timeout below.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from juli_backend.services.shopee_analytics import nightly
from juli_backend.workers.celery_app import celery_app
from juli_backend.workers.tasks.database import get_async_database_url

logger = logging.getLogger(__name__)

SHOPEE_LAYER4_REBUILD_TASK = "juli_backend.shopee_layer4_rebuild"
#: the shops' calendar day (GMT+7)
_SHOP_UTC_OFFSET = timedelta(hours=7)


@celery_app.task(name=SHOPEE_LAYER4_REBUILD_TASK)
def shopee_layer4_rebuild() -> dict[str, int]:
    from juli_backend.database.database import ensure_worker_session_factory

    factory = ensure_worker_session_factory(get_async_database_url())
    today = (datetime.now(UTC) + _SHOP_UTC_OFFSET).date()
    try:
        report = asyncio.run(
            asyncio.wait_for(
                nightly.run_shopee_rebuild(factory, today=today),
                timeout=nightly.TIMEOUT_SECONDS,
            )
        )
    except TimeoutError:
        logger.error(
            "shopee_layer4_rebuild_timeout", extra={"timeout_seconds": nightly.TIMEOUT_SECONDS}
        )
        raise
    return {
        "shops": report.shops,
        "failed": report.failed,
        "days": report.days,
        "skipped": report.skipped,
    }


__all__ = ["SHOPEE_LAYER4_REBUILD_TASK", "shopee_layer4_rebuild"]
