"""Celery beat task: the Ops alert for Connector days about to expire (batch-1203 K3, section 10).

``juli_backend.connector_freshness_alert`` (default queue, 03:30 UTC = 10:30 GMT+7, after the
Connector's main pass): for every Shopee shop with a Connector token, one audit row
(``system_connector_freshness_alert``) per VN day when a ``missing`` day expires within 7 days or a
reader had no ok / empty outcome for 2 days, and (batch 1216 A4, Shopee and TikTok) a stored day
marked outdated for more than 48 h, and one e-mail to the active Admins listing the shops.
Ops only: no seller screen text. A shop that fails is counted and never stops the rest.
"""

from __future__ import annotations

import asyncio

from juli_backend.services.ingest import freshness
from juli_backend.workers.celery_app import celery_app
from juli_backend.workers.tasks.database import get_async_database_url

CONNECTOR_FRESHNESS_ALERT_TASK = "juli_backend.connector_freshness_alert"


@celery_app.task(name=CONNECTOR_FRESHNESS_ALERT_TASK)
def connector_freshness_alert() -> dict[str, int]:
    from juli_backend.database.database import ensure_worker_session_factory

    factory = ensure_worker_session_factory(get_async_database_url())
    return asyncio.run(freshness.run_all(factory))


__all__ = ["CONNECTOR_FRESHNESS_ALERT_TASK", "connector_freshness_alert"]
