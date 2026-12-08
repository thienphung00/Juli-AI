"""Celery task: re-key stored TikTok canonical rows to the keyed ``order_ref`` (batch 6 B6-6b).

``juli_backend.tiktok_order_ref_rekey_backfill`` (default queue) is queued once when a worker
starts (``worker_ready``), so the release that ships the hashing writer re-keys every pollable
TikTok shop within seconds of the worker restart that deploys it; no manual step (owner rule:
everything automatic). ``services.ingest.tiktok_order_ref_rekey.run_rekey_fanout`` does the work
(per shop, sticky shop scope, advisory-locked, idempotent, counts-only logs); once every row is
keyed a run only reads. The writer re-keys the orders it touches itself, so a poll that runs
before this task never stores a hashed twin. A failure is logged; the next worker start retries.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from celery.signals import worker_ready

from juli_backend.workers.celery_app import celery_app
from juli_backend.workers.tasks.database import get_async_database_url

logger = logging.getLogger(__name__)

TIKTOK_ORDER_REF_REKEY_TASK = "juli_backend.tiktok_order_ref_rekey_backfill"


@celery_app.task(name=TIKTOK_ORDER_REF_REKEY_TASK)
def tiktok_order_ref_rekey_backfill() -> dict[str, Any]:
    from juli_backend.database.database import ensure_worker_session_factory
    from juli_backend.services.ingest.tiktok_order_ref_rekey import run_rekey_fanout

    factory = ensure_worker_session_factory(get_async_database_url())
    try:
        return {"shops_done": asyncio.run(run_rekey_fanout(factory))}
    except Exception as exc:
        logger.error(
            "tiktok_order_ref_rekey_backfill_failed",
            extra={"error_type": type(exc).__name__},
            exc_info=True,
        )
        return {"failed": True}


@worker_ready.connect
def _rekey_at_worker_start(**_: Any) -> None:
    """Queue one run as the worker comes up (the deploy restarts it right after migrating)."""
    try:
        tiktok_order_ref_rekey_backfill.apply_async()
    except Exception as exc:  # the writer's own guard still re-keys what it touches
        logger.warning(
            "tiktok_order_ref_rekey_enqueue_failed", extra={"error_type": type(exc).__name__}
        )


__all__ = ["TIKTOK_ORDER_REF_REKEY_TASK", "tiktok_order_ref_rekey_backfill"]
