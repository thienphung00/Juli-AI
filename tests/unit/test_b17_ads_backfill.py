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
from freezegun import freeze_time
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from juli_backend.integrations.tiktok.business import (
    TikTokBusinessAPIError,
    TikTokBusinessThrottledError,
    TikTokBusinessTokenInvalidError,
)
from juli_backend.models.shopee_metrics import CampaignMetricsDaily
from juli_backend.repositories.tiktok_business import NEEDS_REAUTH, TikTokBusinessGrantRepo
from juli_backend.services.ingest import tiktok_ads
from tests.unit.test_r0_tiktok_ads_daily import ADV, TODAY, _linked_shop, _row

pytestmark = pytest.mark.asyncio


@pytest.fixture
def factory(engine):
    return async_sessionmaker(engine, expire_on_commit=False)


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

    with pytest.raises(TikTokBusinessAPIError) as excinfo:
        await tiktok_ads.backfill_shop(
            factory, shop.id, client_factory=lambda token: client, today=TODAY
        )
    assert tiktok_ads.is_backfill_refusal(excinfo.value) is True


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


# The task path (run_backfill) reads the real clock for "today"; the walk's windows are laid out
# from it, so every date here is relative to one frozen today, and the test runs under several
# (TODAY, the day this was found, a month end and a leap day) so the machine date can't matter.
@pytest.mark.parametrize(
    "today", [TODAY, dt.date(2026, 12, 24), dt.date(2027, 1, 31), dt.date(2028, 2, 29)]
)
async def test_the_daily_quota_stops_the_walk_and_the_task_resumes_there(factory, today):
    from juli_backend.workers.tasks import tiktok_ads_daily as tasks

    with freeze_time(f"{today.isoformat()} 12:00:00", real_asyncio=True):
        shop = await _linked_shop(factory, store_id=None)
        stop = today - dt.timedelta(days=100)
        client = WalkClient(first_day=dt.date(2024, 1, 1), throttle_before=stop)
        result = await tiktok_ads.backfill_shop(
            factory, shop.id, client_factory=lambda token: client, today=today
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
            now=dt.datetime.combine(today, dt.time(12, 0), tzinfo=dt.UTC),
        )
        assert out["reason"] == "throttled"
        assert len(queued) == 1
        assert queued[0]["args"] == [str(shop.id), [ADV]]
        assert dt.date.fromisoformat(queued[0]["kwargs"]["before"]) > stop
        assert queued[0]["countdown"] >= 60


# -- N3: only a refusal of the range ends the walk -----------------------------------------


class FailingOld(WalkClient):
    """Answers the newest window; every older window fails with ``error``."""

    def __init__(self, error: TikTokBusinessAPIError) -> None:
        super().__init__(first_day=dt.date(2024, 1, 1))
        self.error = error

    def integrated_report(self, adv, start, end):
        if self.reports:
            raise self.error
        return super().integrated_report(adv, start, end)


@pytest.mark.parametrize(
    "error",
    [
        TikTokBusinessAPIError(0, "transport failed"),
        TikTokBusinessAPIError(50000, "system error"),
        TikTokBusinessAPIError(51000, "service busy"),
        TikTokBusinessAPIError(40102, "access token has expired"),
        TikTokBusinessAPIError(40104, "no permission for this advertiser"),
    ],
    ids=["transport", "server-50000", "server-51000", "auth-40102", "auth-40104"],
)
async def test_a_transient_or_auth_error_is_not_a_refusal(factory, error):
    shop = await _linked_shop(factory, store_id=None)
    client = FailingOld(error)

    with pytest.raises(TikTokBusinessAPIError) as excinfo:
        await tiktok_ads.backfill_shop(
            factory, shop.id, client_factory=lambda token: client, today=TODAY
        )
    assert tiktok_ads.is_backfill_refusal(excinfo.value) is False
    assert await _days(factory, shop.id), "the answered window is kept"


async def test_a_rejected_token_on_an_old_window_marks_needs_reauth(factory):
    shop = await _linked_shop(factory, store_id=None)
    client = FailingOld(TikTokBusinessTokenInvalidError(40105, "Access token is invalid"))

    with pytest.raises(TikTokBusinessTokenInvalidError):
        await tiktok_ads.backfill_shop(
            factory, shop.id, client_factory=lambda token: client, today=TODAY
        )
    assert await _grant_status(factory, shop.id) == NEEDS_REAUTH


def test_the_refusal_classifier():
    refusal = tiktok_ads.is_backfill_refusal
    assert (
        refusal(TikTokBusinessAPIError(40002, "start_date is out of the supported range")) is True
    )
    assert refusal(TikTokBusinessAPIError(40001, "invalid parameter")) is True
    assert refusal(TikTokBusinessAPIError(0, "transport")) is False
    assert refusal(TikTokBusinessAPIError(50000, "system error")) is False
    assert refusal(TikTokBusinessAPIError(40100, "too many requests")) is False
    assert refusal(TikTokBusinessAPIError(40102, "access token has expired")) is False
    assert refusal(TikTokBusinessThrottledError(40100, "daily cap")) is False
    assert refusal(TikTokBusinessTokenInvalidError(40105, "Access token is invalid")) is False


# -- N2: advertisers linked before ETL-B17 walk on from their oldest stored day ------------


async def _seed_old_backfill(factory, shop, link_day: dt.date) -> dt.date:
    """What the old fixed 90-day read left: rows from ``link_day - 89`` to ``link_day``."""
    from sqlalchemy import update

    from juli_backend.models.tiktok_business import TikTokAdsLink

    oldest = link_day - dt.timedelta(days=tiktok_ads.BACKFILL_DAYS - 1)
    client = WalkClient(first_day=dt.date(2024, 1, 1))
    await tiktok_ads.run_tiktok_ads(
        factory,
        client_factory=lambda token: client,
        today=link_day,
        days=tiktok_ads.BACKFILL_DAYS,
        shop_ids=[shop.id],
    )
    async with factory() as session:
        await session.execute(
            update(TikTokAdsLink)
            .where(TikTokAdsLink.shop_id == shop.id)
            .values(linked_at=dt.datetime.combine(link_day, dt.time(3, 0)))
        )
        await session.commit()
    return oldest


async def test_a_shop_the_old_90_day_read_capped_is_walked_on_from_its_oldest_day(factory):
    from juli_backend.workers.tasks import tiktok_ads_daily as tasks

    shop = await _linked_shop(factory, store_id=None)
    link_day = TODAY - dt.timedelta(days=40)
    oldest = await _seed_old_backfill(factory, shop, link_day)

    due = await tiktok_ads.capped_backfills(factory)

    assert [(d.shop_id, d.before) for d in due] == [(shop.id, oldest)]
    assert due[0].advertiser_ids == [ADV]

    queued: list[dict[str, Any]] = []

    def requeue(**kwargs: Any) -> None:
        queued.append(kwargs)

    assert await tasks.queue_capped_backfills(factory, requeue=requeue) == 1
    assert queued[0]["args"] == [str(shop.id), [ADV]]
    assert queued[0]["kwargs"] == {"before": oldest.isoformat()}

    limit = oldest - dt.timedelta(days=50)
    client = WalkClient(first_day=dt.date(2024, 1, 1), refuse_before=limit)
    out = await tasks.run_backfill(
        factory,
        str(shop.id),
        [ADV],
        before=oldest.isoformat(),
        client_factory=lambda token: client,
        requeue=requeue,
    )
    assert out["reason"] == "out_of_range"
    assert (await _days(factory, shop.id))[0] < oldest, "the walk went past the old cap"
    assert all(start < oldest for start, _ in client.reports), "no day is read twice"
    assert await tiktok_ads.capped_backfills(factory) == [], "it is due once"


async def test_a_shop_whose_ads_start_after_the_old_cap_is_not_due(factory):
    shop = await _linked_shop(factory, store_id=None)
    link_day = TODAY - dt.timedelta(days=40)
    await _seed_old_backfill(factory, shop, link_day)
    async with factory() as session:
        await session.execute(
            delete(CampaignMetricsDaily).where(
                CampaignMetricsDaily.shop_id == shop.id,
                CampaignMetricsDaily.day < link_day - dt.timedelta(days=30),
            )
        )
        await session.commit()

    assert await tiktok_ads.capped_backfills(factory) == []
