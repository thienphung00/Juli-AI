"""Celery tasks: TikTok ads per campaign per day from the Business API (R0.T6).

``juli_backend.tiktok_ads_daily`` (default queue, beat ``tiktok-ads-daily``, 23:13 UTC = 06:13
UTC+7)
    ``services/ingest/tiktok_ads.run_tiktok_ads`` for every shop with an active advertiser grant
    and link: the last 7 report days, upserted into ``campaign_metrics_daily``.

``juli_backend.tiktok_ads_backfill`` (default queue, queued by the advertiser OAuth callback)
    The same read for one shop and its newly linked advertisers, over 90 days.

Read-only towards TikTok (GET only). The app id and secret are not needed here: the advertiser
token is the shop's grant. ``TIKTOK_BUSINESS_API_BASE_URL`` (optional) overrides the host. The
per-app minute budget is shared through Redis when ``REDIS_URL`` is set.
"""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from typing import Any

from juli_backend.integrations.tiktok.business import (
    BASE_URL_ENV,
    MinuteRateBucket,
    RedisRateBucket,
    TikTokBusinessClient,
)
from juli_backend.services.ingest import tiktok_ads
from juli_backend.workers.celery_app import celery_app
from juli_backend.workers.tasks.database import get_async_database_url

logger = logging.getLogger(__name__)

TIKTOK_ADS_DAILY_TASK = "juli_backend.tiktok_ads_daily"
TIKTOK_ADS_BACKFILL_TASK = "juli_backend.tiktok_ads_backfill"


def _client_factory() -> tiktok_ads.ClientFactory:
    base_url = os.getenv(BASE_URL_ENV, "").strip() or None
    redis_url = os.getenv("REDIS_URL", "").strip()
    bucket: Any
    if redis_url:
        import redis

        bucket = RedisRateBucket(redis.from_url(redis_url))
    else:
        bucket = MinuteRateBucket()

    def build(token: str) -> TikTokBusinessClient:
        return TikTokBusinessClient(token, base_url=base_url, bucket=bucket)

    return build


def _counts(summary: tiktok_ads.TikTokAdsRunSummary) -> dict[str, int]:
    return {
        "scanned": summary.scanned,
        "synced": summary.synced,
        "skipped_not_linked": summary.skipped_not_linked,
        "needs_reauth": summary.needs_reauth,
        "failed": summary.failed,
        "rows_written": summary.rows_written,
        "throttled": int(summary.throttled_until is not None),
    }


@celery_app.task(name=TIKTOK_ADS_DAILY_TASK)
def tiktok_ads_daily_task() -> dict[str, int]:
    from juli_backend.database.database import ensure_worker_session_factory

    factory = ensure_worker_session_factory(get_async_database_url())
    summary = asyncio.run(tiktok_ads.run_tiktok_ads(factory, client_factory=_client_factory()))
    return _counts(summary)


@celery_app.task(name=TIKTOK_ADS_BACKFILL_TASK)
def tiktok_ads_backfill_task(shop_id: str, advertiser_ids: list[str]) -> dict[str, int]:
    from juli_backend.database.database import ensure_worker_session_factory

    factory = ensure_worker_session_factory(get_async_database_url())
    summary = asyncio.run(
        tiktok_ads.run_tiktok_ads(
            factory,
            client_factory=_client_factory(),
            days=tiktok_ads.BACKFILL_DAYS,
            shop_ids=[uuid.UUID(shop_id)],
            advertiser_ids=[str(a) for a in advertiser_ids],
        )
    )
    return _counts(summary)
