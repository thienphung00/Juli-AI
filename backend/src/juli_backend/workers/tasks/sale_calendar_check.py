"""Celery beat task: the daily sale-calendar check (R1-S1, D470, D487 Q-D).

``juli_backend.sale_calendar_check`` (default queue, 23:33 UTC = 06:33 GMT+7, after the night's
rebuilds and before the 07:00 stock alert): seeds the base rows of a (platform, year) with none,
then logs a ``sale_calendar_spike`` line per shop day whose GMV is above 3x its baseline on a day
the calendar misses (``services/sale_calendar_check.py``). Log lines only; no card, no number
changed.
"""

from __future__ import annotations

import asyncio

from juli_backend.services import sale_calendar_check
from juli_backend.workers.celery_app import celery_app
from juli_backend.workers.tasks.database import get_async_database_url

SALE_CALENDAR_CHECK_TASK = "juli_backend.sale_calendar_check"


@celery_app.task(name=SALE_CALENDAR_CHECK_TASK)
def sale_calendar_check_daily() -> dict[str, int]:
    from juli_backend.database.database import ensure_worker_session_factory

    factory = ensure_worker_session_factory(get_async_database_url())
    return asyncio.run(sale_calendar_check.run_all(factory))


__all__ = ["SALE_CALENDAR_CHECK_TASK", "sale_calendar_check_daily"]
