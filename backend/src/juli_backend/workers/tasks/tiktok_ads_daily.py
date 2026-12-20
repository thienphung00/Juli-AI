"""Celery tasks: TikTok ads per campaign per day from the Business API (R0.T6).

``juli_backend.tiktok_ads_daily`` (default queue, beat ``tiktok-ads-daily``, 23:13 UTC = 06:13
UTC+7)
    ``services/ingest/tiktok_ads.run_tiktok_ads`` for every shop with an active advertiser grant
    and link: the last 7 report days, upserted into ``campaign_metrics_daily``.

``juli_backend.tiktok_ads_backfill`` (default queue, queued by the advertiser OAuth callback,
and by the daily task for a shop the old fixed 90-day read stopped at, from its oldest day)
    The same read for one shop and its newly linked advertisers, walked back window by window
    until TikTok refuses an old range or 60 days in a row have no ads (ETL-B17, no fixed
    look-back). When the daily quota stops it, the task queues itself again for after the
    quota resets, continuing where it stopped.

Read-only towards TikTok (GET only). The app id and secret are not needed here: the advertiser
token is the shop's grant. ``TIKTOK_BUSINESS_API_BASE_URL`` (optional) overrides the host. The
per-app minute budget is shared through Redis when ``REDIS_URL`` is set.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import uuid
from collections.abc import Callable
from typing import Any

from juli_backend.services.ingest import tiktok_ads
from juli_backend.workers.celery_app import celery_app
from juli_backend.workers.tasks.database import get_async_database_url

logger = logging.getLogger(__name__)

TIKTOK_ADS_DAILY_TASK = "juli_backend.tiktok_ads_daily"
TIKTOK_ADS_BACKFILL_TASK = "juli_backend.tiktok_ads_backfill"


def _client_factory() -> tiktok_ads.ClientFactory:
    return tiktok_ads.client_factory_from_env()


def _counts(summary: tiktok_ads.TikTokAdsRunSummary) -> dict[str, int]:
    return {
        "scanned": summary.scanned,
        "synced": summary.synced,
        "skipped_not_linked": summary.skipped_not_linked,
        "needs_reauth": summary.needs_reauth,
        "failed": summary.failed,
        "rows_written": summary.rows_written,
        "unmapped_stores": summary.unmapped_stores,
        "throttled": int(summary.throttled_until is not None),
    }


@celery_app.task(name=TIKTOK_ADS_DAILY_TASK)
def tiktok_ads_daily_task() -> dict[str, int]:
    from juli_backend.database.database import ensure_worker_session_factory

    factory = ensure_worker_session_factory(get_async_database_url())
    # One event loop for both reads: the worker's pooled engine is bound to the loop.
    summary, queued = asyncio.run(_daily(factory))
    counts = _counts(summary)
    counts["capped_backfills_queued"] = queued
    return counts


async def _daily(factory: Any) -> tuple[tiktok_ads.TikTokAdsRunSummary, int]:
    summary = await tiktok_ads.run_tiktok_ads(factory, client_factory=_client_factory())
    queued = await queue_capped_backfills(factory, requeue=tiktok_ads_backfill_task.apply_async)
    return summary, queued


async def queue_capped_backfills(session_factory: Any, *, requeue: Callable[..., Any]) -> int:
    """ETL-B17 N2: queue the backfill walk, from each shop's oldest stored day, for every shop
    the old fixed 90-day read stopped at (``tiktok_ads.capped_backfills``)."""
    due = await tiktok_ads.capped_backfills(session_factory)
    for item in due:
        requeue(
            args=[str(item.shop_id), list(item.advertiser_ids)],
            kwargs={"before": item.before.isoformat()},
        )
    if due:
        logger.info("tiktok_ads_capped_backfills_queued", extra={"shops": len(due)})
    return len(due)


@celery_app.task(name=TIKTOK_ADS_BACKFILL_TASK)
def tiktok_ads_backfill_task(
    shop_id: str, advertiser_ids: list[str], before: str | None = None
) -> dict[str, Any]:
    from juli_backend.database.database import ensure_worker_session_factory

    factory = ensure_worker_session_factory(get_async_database_url())
    return asyncio.run(
        run_backfill(
            factory,
            shop_id,
            advertiser_ids,
            before=before,
            client_factory=_client_factory(),
            requeue=tiktok_ads_backfill_task.apply_async,
        )
    )


async def run_backfill(
    session_factory: Any,
    shop_id: str,
    advertiser_ids: list[str],
    *,
    before: str | None,
    client_factory: tiktok_ads.ClientFactory,
    requeue: Callable[..., Any],
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """One backfill walk; a quota stop re-queues the task to continue at ``resume_before``."""
    result = await tiktok_ads.backfill_shop(
        session_factory,
        uuid.UUID(shop_id),
        client_factory=client_factory,
        before=dt.date.fromisoformat(before) if before else None,
        advertiser_ids=[str(a) for a in advertiser_ids],
    )
    if result.reason == "throttled" and result.resume_before is not None:
        current = now or dt.datetime.now(dt.UTC)
        eta = result.throttled_until or current + dt.timedelta(hours=1)
        requeue(
            args=[shop_id, list(advertiser_ids)],
            kwargs={"before": result.resume_before.isoformat()},
            countdown=max(60, int((eta - current).total_seconds()) + 60),
        )
    return {
        "reason": result.reason,
        "windows": result.windows,
        "rows_written": result.written,
        "earliest": result.earliest.isoformat() if result.earliest else None,
    }
