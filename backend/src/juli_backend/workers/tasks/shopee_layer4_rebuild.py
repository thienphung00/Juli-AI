"""Celery beat task: the nightly rebuild of every active Shopee shop's stored days (tag 4), and
the keyword roles those shops are missing (batch-1201-c M2).

``juli_backend.shopee_layer4_rebuild`` (default queue, nightly 22:27 UTC = 05:27 UTC+7, after the
TikTok layer-4 rebuild): ``services/shopee_analytics/nightly.run_shopee_rebuild`` rebuilds each
active Shopee shop's data days of the last 14 days, one session per shop; a failing shop is logged
(type, step, frames) and never stops the rest. Bounded by the task timeout below. Each shop's Ops
Tổng quan summary is refreshed after its rebuild (D10: Connector-fed shops have no daily diagnosis
build to refresh it).

Before the rebuild, ``services/shop_keywords/role_job.run_assign_roles`` gives every enabled
keyword seed with no role one (the fixed rules; no Connector post or Ops action needed). The two
steps share one event loop and neither skips the other: a role step that fails, or runs past its
own limit (``ROLE_STEP_TIMEOUT_SECONDS``, batch-1201-c fix3 B), is logged (type and frames only)
and the rebuild runs; a rebuild that times out comes after the roles are stored.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from juli_backend.core.observability import describe_error as describe
from juli_backend.services.ops import overview
from juli_backend.services.shop_keywords import role_job
from juli_backend.services.shopee_analytics import nightly
from juli_backend.workers.celery_app import celery_app
from juli_backend.workers.tasks.database import get_async_database_url

logger = logging.getLogger(__name__)

SHOPEE_LAYER4_REBUILD_TASK = "juli_backend.shopee_layer4_rebuild"
#: the shops' calendar day (GMT+7)
_SHOP_UTC_OFFSET = timedelta(hours=7)
#: the role step's own limit: the rebuild's ``nightly.TIMEOUT_SECONDS`` starts only after it, so a
#: stalled role step must be cut here or the rebuild never starts (one fixed-rule pass per shop
#: takes seconds; ten minutes is a stall)
ROLE_STEP_TIMEOUT_SECONDS = 600.0


@celery_app.task(name=SHOPEE_LAYER4_REBUILD_TASK)
def shopee_layer4_rebuild() -> dict[str, int]:
    from juli_backend.database.database import ensure_worker_session_factory

    factory = ensure_worker_session_factory(get_async_database_url())
    # One event loop for both steps: the worker's engine must not cross loops.
    return asyncio.run(_run(factory))


async def _run(factory: nightly.SessionFactory) -> dict[str, int]:
    roles_out = await _assign_keyword_roles(factory)
    today = (datetime.now(UTC) + _SHOP_UTC_OFFSET).date()
    try:
        report = await asyncio.wait_for(
            nightly.run_shopee_rebuild(
                factory, today=today, summary_fn=overview.refresh_shop_summary
            ),
            timeout=nightly.TIMEOUT_SECONDS,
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
        **roles_out,
    }


async def _assign_keyword_roles(factory: nightly.SessionFactory) -> dict[str, int]:
    """The role step's counts; ``{}`` when the step itself failed or ran past its own limit (the
    rebuild still runs)."""
    try:
        report = await asyncio.wait_for(
            role_job.run_assign_roles(factory, now=datetime.now(UTC).replace(tzinfo=None)),
            timeout=ROLE_STEP_TIMEOUT_SECONDS,
        )
    except TimeoutError:
        logger.error(
            "shop_keyword_roles_timeout", extra={"timeout_seconds": ROLE_STEP_TIMEOUT_SECONDS}
        )
        return {}
    except Exception as exc:  # type + frames only: a message can carry client values
        logger.error(
            "shop_keyword_roles_failed %s", describe(exc), extra={"error_type": type(exc).__name__}
        )
        return {}
    return {"keyword_roles_set": report.assigned, "keyword_role_shops_failed": report.failed}


__all__ = ["ROLE_STEP_TIMEOUT_SECONDS", "SHOPEE_LAYER4_REBUILD_TASK", "shopee_layer4_rebuild"]
