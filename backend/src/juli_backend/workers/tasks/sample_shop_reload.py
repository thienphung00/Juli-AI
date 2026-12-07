"""Celery beat task: the reviewer sample shop reloads itself every night (b5).

``juli_backend.sample_shop_reload`` (default queue, 17:30 UTC = 00:30 GMT+7):
``services/sample_shop/reload.reload_sample_shop``. The sample shop's 30-day window moves to end
yesterday (GMT+7); a second run the same day does nothing. Writes only THE sample shop (found and
checked by migration 144's owner function, which takes no shop id); any other shop is refused,
logged, nothing written. No LLM, no network.
"""

from __future__ import annotations

import asyncio

from juli_backend.database.database import ensure_worker_session_factory
from juli_backend.services.sample_shop import reload
from juli_backend.workers.celery_app import celery_app
from juli_backend.workers.tasks.database import get_async_database_url

SAMPLE_SHOP_RELOAD_TASK = "juli_backend.sample_shop_reload"


@celery_app.task(name=SAMPLE_SHOP_RELOAD_TASK)
def sample_shop_reload() -> dict[str, object]:
    factory = ensure_worker_session_factory(get_async_database_url())
    report = asyncio.run(reload.reload_sample_shop(factory))
    return report.as_dict()


__all__ = ["SAMPLE_SHOP_RELOAD_TASK", "sample_shop_reload"]
