"""Celery task: the deploy backfill of ``bottleneck_signals`` (ETL-B4; owner rule: no manual step).

``juli_backend.bottleneck_signals_backfill`` (default queue) is queued once when a worker starts
(``worker_ready``), so the release carrying migration 172 writes, within seconds of the worker
restart that deploys it, every active shop's two stored end days before the newest, per window
(rule 6 needs two earlier end days; the newest is the chain step's, which knows ``stale``).
``jobs.bottleneck_signals.run_backfill`` does the work: stamped by ``ENGINE_VERSION`` (an end
day already holding this version's rows is skipped, re-checked under the key's lock, so a later
start writes nothing; an engine version bump rewrites those days), one transaction per shop,
counts-only logs. A failure is logged; the next worker start retries.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from celery.signals import worker_ready

from juli_backend.core.observability import describe_error
from juli_backend.workers.celery_app import celery_app
from juli_backend.workers.tasks.database import get_async_database_url

logger = logging.getLogger(__name__)

BOTTLENECK_SIGNALS_BACKFILL_TASK = "juli_backend.bottleneck_signals_backfill"


@celery_app.task(name=BOTTLENECK_SIGNALS_BACKFILL_TASK)
def bottleneck_signals_backfill() -> dict[str, Any]:
    from juli_backend.database.database import ensure_worker_session_factory
    from juli_backend.jobs.bottleneck_signals import run_backfill

    factory = ensure_worker_session_factory(get_async_database_url())
    try:
        return asyncio.run(run_backfill(factory)).as_log()
    except Exception as exc:  # the task boundary: logged, the next start retries
        logger.error(  # type + frames only: a message can carry client values
            "bottleneck_signals_backfill_failed %s",
            describe_error(exc),
            extra={"error_type": type(exc).__name__},
        )
        return {"failed": True}


@worker_ready.connect
def _backfill_at_worker_start(**_: Any) -> None:
    """Queue one run as the worker comes up (the deploy restarts it right after migrating)."""
    try:
        bottleneck_signals_backfill.apply_async()
    except Exception as exc:  # the next worker start queues it again
        logger.warning(
            "bottleneck_signals_backfill_enqueue_failed", extra={"error_type": type(exc).__name__}
        )


__all__ = ["BOTTLENECK_SIGNALS_BACKFILL_TASK", "bottleneck_signals_backfill"]
