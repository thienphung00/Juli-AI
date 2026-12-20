"""ETL-B17 A6: the TikTok ads (Business API) backfill walks back past 90 days until TikTok refuses.

- a refusal of an OLD range ends the walk (``out_of_range``) and never marks the grant
  ``needs_reauth``; a rejected token still does;
- 60 report days in a row with no activity end it (``no_data``);
- the daily quota stops it with a resume point, and the task re-queues itself there.

Synthetic Business API fake (no live call), report shapes as in ``test_r0_tiktok_ads_daily``.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest
from sqlalchemy import select

from juli_backend.integrations.tiktok.business import (
    TikTokBusinessAPIError,
    TikTokBusinessThrottledError,
    TikTokBusinessTokenInvalidError,
)
from juli_backend.models.shopee_metrics import CampaignMetricsDaily
from juli_backend.repositories.tiktok_business import NEEDS_REAUTH, TikTokBusinessGrantRepo
from juli_backend.services.ingest import tiktok_ads
from tests.unit.test_r0_tiktok_ads_daily import ADV, TODAY, _linked_shop, _row
from tests.unit.test_r0_tiktok_ads_daily import factory as factory  # noqa: F401 (fixture)

pytestmark = pytest.mark.asyncio


class WalkClient:
    """A Business API that has one auction campaign spending every day from ``first_day``, and
    refuses any report range starting before ``refuse_before`` (an old range)."""

    def __init__(
        self,
        *,
        first_day: dt.date,
        refuse_before: dt.date | None = None,
        throttle_before: dt.date | None = None,
    ) -> None:
        self.first_day = first_day
        self.refuse_before = refuse_before
        self.throttle_before = throttle_before
        self.reports: list[tuple[dt.date, dt.date]] = []

    def advertiser_info(self, ids):
        return [{"advertiser_id": ids[0], "currency": "VND"}]

    def gmv_max_store_ids(self, adv):
        return []

    def gmv_max_report(self, *a, **k):  # pragma: no cover - no GMV Max store
        return []

    def integrated_report(self, adv, start, end):
        if self.throttle_before is not None and start < self.throttle_before:
            error = TikTokBusinessThrottledError(40100, "daily cap")
            error.retry_at = dt.datetime(2026, 3, 11, tzinfo=dt.UTC)
            raise error
        if self.refuse_before is not None and start < self.refuse_before:
            raise TikTokBusinessAPIError(40002, "start_date is out of the supported range")
        self.reports.append((start, end))
        rows: list[dict[str, Any]] = []
        day = max(start, self.first_day)
        while day <= end:
            rows.append(_row("c-auction", day.isoformat(), spend="5"))
            day += dt.timedelta(days=1)
        return rows


async def _days(factory, shop_id) -> list[dt.date]:
    async with factory() as session:
        result = await session.execute(
            select(CampaignMetricsDaily.day).where(CampaignMetricsDaily.shop_id == shop_id)
        )
        return sorted(result.scalars())


async def _grant_status(factory, shop_id) -> str | None:
    async with factory() as session:
        grant = await TikTokBusinessGrantRepo(session).active(shop_id, "advertiser")
        return grant.status if grant is not None else NEEDS_REAUTH


async def test_the_backfill_walks_past_90_days_until_no_data(factory):
    shop = await _linked_shop(factory, store_id=None)
    client = WalkClient(first_day=TODAY - dt.timedelta(days=200))

    result = await tiktok_ads.backfill_shop(
        factory, shop.id, client_factory=lambda token: client, today=TODAY
    )

    assert result.reason == "no_data"
    days = await _days(factory, shop.id)
    assert days[0] == TODAY - dt.timedelta(days=200)
    assert len(days) == 201


async def test_a_refused_old_range_ends_the_walk_without_needs_reauth(factory):
    shop = await _linked_shop(factory, store_id=None)
    limit = TODAY - dt.timedelta(days=130)
    client = WalkClient(first_day=dt.date(2024, 1, 1), refuse_before=limit)

    result = await tiktok_ads.backfill_shop(
        factory, shop.id, client_factory=lambda token: client, today=TODAY
    )

    assert result.reason == "out_of_range"
    assert (await _days(factory, shop.id))[0] >= limit
    assert result.earliest is not None and result.earliest < TODAY - dt.timedelta(days=90)
    assert await _grant_status(factory, shop.id) != NEEDS_REAUTH


async def test_a_refusal_of_the_first_window_is_a_real_error(factory):
    shop = await _linked_shop(factory, store_id=None)
    client = WalkClient(first_day=dt.date(2024, 1, 1), refuse_before=TODAY + dt.timedelta(days=1))

    with pytest.raises(TikTokBusinessAPIError):
        await tiktok_ads.backfill_shop(
            factory, shop.id, client_factory=lambda token: client, today=TODAY
        )


async def test_a_rejected_token_still_marks_needs_reauth(factory):
    shop = await _linked_shop(factory, store_id=None)

    class Rejected(WalkClient):
        def advertiser_info(self, ids):
            raise TikTokBusinessTokenInvalidError(40105, "Access token is invalid")

    with pytest.raises(TikTokBusinessTokenInvalidError):
        await tiktok_ads.backfill_shop(
            factory,
            shop.id,
            client_factory=lambda token: Rejected(first_day=TODAY),
            today=TODAY,
        )
    assert await _grant_status(factory, shop.id) == NEEDS_REAUTH


async def test_the_daily_quota_stops_the_walk_and_the_task_resumes_there(factory):
    from juli_backend.workers.tasks import tiktok_ads_daily as tasks

    shop = await _linked_shop(factory, store_id=None)
    stop = TODAY - dt.timedelta(days=100)
    client = WalkClient(first_day=dt.date(2024, 1, 1), throttle_before=stop)
    result = await tiktok_ads.backfill_shop(
        factory, shop.id, client_factory=lambda token: client, today=TODAY
    )
    assert result.reason == "throttled" and result.resume_before is not None
    assert result.resume_before > stop

    queued: list[dict[str, Any]] = []
    client = WalkClient(first_day=dt.date(2024, 1, 1), throttle_before=stop)

    def requeue(**kwargs: Any) -> None:
        queued.append(kwargs)

    out = await tasks.run_backfill(
        factory,
        str(shop.id),
        [ADV],
        before=None,
        client_factory=lambda token: client,
        requeue=requeue,
        now=dt.datetime(2026, 3, 10, 23, 0, tzinfo=dt.UTC),
    )
    assert out["reason"] == "throttled"
    assert len(queued) == 1
    assert queued[0]["args"] == [str(shop.id), [ADV]]
    assert dt.date.fromisoformat(queued[0]["kwargs"]["before"]) > stop
    assert queued[0]["countdown"] >= 60
