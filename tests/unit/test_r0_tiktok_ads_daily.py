"""R0-tiktok-ads T6: the daily TikTok ads job and the backfill a new link starts.

- report rows (GMV Max PRODUCT / LIVE, auction) become one ``campaign_metrics_daily`` row per
  (shop, day, campaign) with ``source='api'``, ``platform='tiktok'`` and the shop's business;
- a second run with the same report changes nothing (idempotent upsert);
- the advertiser's currency is stored as reported, never converted;
- a shop with no grant is skipped; an invalid token is counted, never raised; a throttle until
  midnight stops the run; the callback's new links start the 90-day backfill.

The TikTok client is a synthetic fake (no live call); the report shapes follow the documented
GMV Max and integrated report answers (``dimensions`` / ``metrics``).
"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from juli_backend.integrations.tiktok.business import (
    TikTokBusinessThrottledError,
    TikTokBusinessTokenInvalidError,
)
from juli_backend.models.shopee_metrics import CampaignMetricsDaily
from juli_backend.repositories.tiktok_business import TikTokAdsLinkRepo, TikTokBusinessGrantRepo
from juli_backend.services.ingest import tiktok_ads
from tests.support.builders import make_tenant

TODAY = dt.date(2026, 3, 10)
ADV = "9000000000001"


def _row(cid: str, day: str, **metrics: str) -> dict[str, Any]:
    return {
        "dimensions": {"campaign_id": cid, "stat_time_day": f"{day} 00:00:00"},
        "metrics": metrics,
    }


class FakeClient:
    """Answers like the Business API for one advertiser; records every call."""

    def __init__(
        self,
        *,
        currency: str = "VND",
        fail: Exception | None = None,
        stores: tuple[str, ...] = ("store-1",),
    ) -> None:
        self.currency = currency
        self.fail = fail
        self.stores = list(stores)
        self.calls: list[tuple[str, Any]] = []

    def advertiser_info(self, ids):
        if self.fail is not None:
            raise self.fail
        self.calls.append(("advertiser_info", tuple(ids)))
        return [{"advertiser_id": ids[0], "currency": self.currency}]

    def gmv_max_store_ids(self, adv):
        self.calls.append(("store_ids", adv))
        return list(self.stores)

    def gmv_max_report(self, adv, store_ids, start, end, *, promotion_type):
        self.calls.append(("gmv_max", (promotion_type, start, end)))
        self.calls.append(("gmv_max_stores", tuple(store_ids)))
        if list(store_ids) != ["store-1"]:
            # another TikTok shop's GMV Max: never this shop's rows
            return [_row(f"c-other-{promotion_type}", "2026-03-09", cost="7", gross_revenue="9")]
        if promotion_type == "PRODUCT":
            return [
                _row(
                    "c-prod",
                    "2026-03-09",
                    cost="100.50",
                    gross_revenue="420",
                    orders="3",
                    roas_bid="4.5",
                ),
                # a day with no spend and no sale is not stored
                _row("c-prod", "2026-03-08", cost="0", gross_revenue="0", orders="0"),
            ]
        return [_row("c-live", "2026-03-09", cost="20", gross_revenue="80", orders="1")]

    def integrated_report(self, adv, start, end):
        self.calls.append(("integrated", (start, end)))
        return [
            _row(
                "c-auction",
                "2026-03-10",
                spend="5",
                total_onsite_shopping_value="15",
                onsite_shopping="1",
                impressions="900",
                clicks="12",
            )
        ]


@pytest.fixture
def factory(engine):
    return async_sessionmaker(engine, expire_on_commit=False)


async def _linked_shop(
    factory, *, advertisers=(ADV,), grant=True, store_id="store-1", numeric_shop_id=None
):
    async with factory() as session:
        user, shop = await make_tenant(session, tiktok_numeric_shop_id=numeric_shop_id)
        if grant:
            saved = await TikTokBusinessGrantRepo(session).add_advertiser(
                shop.id, "SYNTH_token", authorized_by_user_id=user.id
            )
            for adv in advertisers:
                await TikTokAdsLinkRepo(session).add_if_missing(
                    shop.id, adv, grant_id=saved.id, linked_by=str(user.id), store_id=store_id
                )
        await session.commit()
        return shop


async def _rows(factory, shop_id) -> list[CampaignMetricsDaily]:
    async with factory() as session:
        result = await session.execute(
            select(CampaignMetricsDaily)
            .where(CampaignMetricsDaily.shop_id == shop_id)
            .order_by(CampaignMetricsDaily.campaign_id)
        )
        return list(result.scalars())


async def test_tiktok_ads_daily_upsert_idempotent(factory):
    shop = await _linked_shop(factory)
    client = FakeClient()
    first = await tiktok_ads.run_tiktok_ads(
        factory, client_factory=lambda token: client, today=TODAY, shop_ids=[shop.id]
    )
    assert (first.synced, first.rows_written, first.failed) == (1, 3, 0)
    rows = await _rows(factory, shop.id)
    assert [(r.campaign_id, r.day, r.ad_type) for r in rows] == [
        ("c-auction", dt.date(2026, 3, 10), "auction"),
        ("c-live", dt.date(2026, 3, 9), "gmv_max_live"),
        ("c-prod", dt.date(2026, 3, 9), "gmv_max_product"),
    ]
    prod = rows[2]
    assert (prod.spend, prod.gmv, prod.orders, prod.roas_target) == (
        Decimal("100.50"),
        Decimal("420"),
        3,
        Decimal("4.5"),
    )
    assert all(r.source == "api" and r.platform == "tiktok" for r in rows)
    assert all(r.business_id == shop.business_id for r in rows)
    auction = rows[0]
    assert (auction.impressions, auction.clicks, auction.gmv) == (900, 12, Decimal("15"))

    # the same report again: same rows, same values, no duplicate
    second = await tiktok_ads.run_tiktok_ads(
        factory, client_factory=lambda token: client, today=TODAY, shop_ids=[shop.id]
    )
    assert second.rows_written == 3
    again = await _rows(factory, shop.id)
    assert [(r.id, r.campaign_id, r.spend, r.gmv) for r in again] == [
        (r.id, r.campaign_id, r.spend, r.gmv) for r in rows
    ]
    # the nightly window is the last 7 report days, ending today (UTC)
    assert ("integrated", (dt.date(2026, 3, 4), TODAY)) in client.calls


async def test_currency_mismatch_stored_not_converted(factory):
    shop = await _linked_shop(factory)
    await tiktok_ads.run_tiktok_ads(
        factory,
        client_factory=lambda token: FakeClient(currency="USD"),
        today=TODAY,
        shop_ids=[shop.id],
    )
    rows = await _rows(factory, shop.id)
    assert {r.currency for r in rows} == {"USD"}
    assert [r.spend for r in rows if r.campaign_id == "c-prod"] == [Decimal("100.50")]


async def test_a_connector_row_is_never_overwritten(factory):
    shop = await _linked_shop(factory)
    async with factory() as session:
        session.add(
            CampaignMetricsDaily(
                id=uuid.uuid4(),
                shop_id=shop.id,
                day=dt.date(2026, 3, 9),
                campaign_id="c-prod",
                ad_type="ads_auto_bid",
                spend=Decimal("7"),
                platform="tiktok",  # NOT NULL since migration 164 (D559)
                derivation_version="connector",
            )
        )
        await session.commit()
    summary = await tiktok_ads.run_tiktok_ads(
        factory, client_factory=lambda token: FakeClient(), today=TODAY, shop_ids=[shop.id]
    )
    assert summary.rows_written == 2
    kept = [r for r in await _rows(factory, shop.id) if r.campaign_id == "c-prod"]
    assert [(r.source, r.spend) for r in kept] == [(None, Decimal("7"))]


def _campaign_day(**values: Any) -> tiktok_ads.CampaignDay:
    base: dict[str, Any] = {
        "campaign_id": "c-merge",
        "day": dt.date(2026, 3, 9),
        "ad_type": tiktok_ads.AD_TYPE_AUCTION,
        "spend": None,
        "gmv": None,
        "orders": None,
    }
    return tiktok_ads.CampaignDay(**{**base, **values})


FULL_DAY = {
    "spend": Decimal("100.50"),
    "gmv": Decimal("420"),
    "orders": 3,
    "impressions": 900,
    "clicks": 12,
    "roas_target": Decimal("4.5"),
    "currency": "VND",
}


async def _upsert_one(factory, shop, day: tiktok_ads.CampaignDay, *, business_id) -> int:
    async with factory() as session:
        written = await tiktok_ads.upsert_campaign_days(
            session, shop.id, [day], business_id=business_id
        )
        await session.commit()
    return written


def _stored(row: CampaignMetricsDaily) -> dict[str, Any]:
    return {name: getattr(row, name) for name in (*FULL_DAY, "business_id")}


async def test_a_reingest_without_a_value_keeps_the_stored_one(factory):
    """GAP-tiktok-campaign-days-extra-wipe (S5 t6c audit): a value the new report does not
    state (None: a missing or '-' metric, an unknown currency or business) keeps the stored
    value; it never wipes it. The stated spend still replaces."""
    shop = await _linked_shop(factory)
    assert await _upsert_one(factory, shop, _campaign_day(**FULL_DAY), business_id=shop.business_id)
    assert await _upsert_one(factory, shop, _campaign_day(spend=Decimal("120")), business_id=None)
    (row,) = await _rows(factory, shop.id)
    assert _stored(row) == {
        **FULL_DAY,
        "spend": Decimal("120"),
        "business_id": shop.business_id,
    }
    assert (row.source, row.platform) == ("api", "tiktok")


async def test_a_stated_value_replaces_the_stored_one_zero_included(factory):
    shop = await _linked_shop(factory)
    await _upsert_one(factory, shop, _campaign_day(**FULL_DAY), business_id=shop.business_id)
    restated = {
        "spend": Decimal("80"),
        "gmv": Decimal("0"),
        "orders": 0,
        "impressions": 0,
        "clicks": 0,
        "roas_target": Decimal("3"),
        "currency": "USD",
    }
    await _upsert_one(factory, shop, _campaign_day(**restated), business_id=shop.business_id)
    (row,) = await _rows(factory, shop.id)
    assert _stored(row) == {**restated, "business_id": shop.business_id}


async def test_a_shop_without_a_grant_is_skipped_and_never_calls_tiktok(factory):
    shop = await _linked_shop(factory, grant=False)
    client = FakeClient()
    summary = await tiktok_ads.run_tiktok_ads(
        factory, client_factory=lambda token: client, today=TODAY, shop_ids=[shop.id]
    )
    assert (summary.skipped_not_linked, summary.synced) == (1, 0)
    assert client.calls == []


async def test_invalid_token_is_counted_and_the_next_shop_still_runs(factory):
    broken = await _linked_shop(factory)
    healthy = await _linked_shop(factory)
    clients = iter(
        [
            FakeClient(fail=TikTokBusinessTokenInvalidError(40105, "Access token is invalid")),
            FakeClient(),
        ]
    )
    summary = await tiktok_ads.run_tiktok_ads(
        factory,
        client_factory=lambda token: next(clients),
        today=TODAY,
        shop_ids=[broken.id, healthy.id],
    )
    assert (summary.needs_reauth, summary.synced) == (1, 1)
    assert await _rows(factory, broken.id) == []
    assert len(await _rows(factory, healthy.id)) == 3


async def test_one_advertiser_two_stores_writes_only_the_mapped_store(factory, caplog):
    """Owner Q155: the GMV Max report is read per store; only the store that maps to the linking
    shop is written, the other is counted unmapped (logged as a count, never an id)."""
    shop = await _linked_shop(factory)
    client = FakeClient(stores=("store-1", "store-2"))
    with caplog.at_level("INFO", logger=tiktok_ads.logger.name):
        summary = await tiktok_ads.run_tiktok_ads(
            factory, client_factory=lambda token: client, today=TODAY, shop_ids=[shop.id]
        )
    assert {c[1] for c in client.calls if c[0] == "gmv_max_stores"} == {("store-1",)}
    rows = await _rows(factory, shop.id)
    assert [r.campaign_id for r in rows] == ["c-auction", "c-live", "c-prod"]
    assert (summary.rows_written, summary.unmapped_stores) == (3, 1)
    unmapped = [r for r in caplog.records if r.getMessage() == "tiktok_ads_daily_unmapped_stores"]
    assert [r.unmapped_store_count for r in unmapped] == [1]
    assert all("store-2" not in str(r.__dict__) for r in caplog.records)


async def test_no_store_maps_writes_nothing_and_logs_the_count(factory, caplog):
    shop = await _linked_shop(factory, store_id=None)
    client = FakeClient(stores=("store-8", "store-9"))
    with caplog.at_level("INFO", logger=tiktok_ads.logger.name):
        summary = await tiktok_ads.run_tiktok_ads(
            factory, client_factory=lambda token: client, today=TODAY, shop_ids=[shop.id]
        )
    assert await _rows(factory, shop.id) == []
    assert [c for c in client.calls if c[0] in ("gmv_max", "integrated")] == []
    assert (summary.rows_written, summary.unmapped_stores) == (0, 2)
    unmapped = [r for r in caplog.records if r.getMessage() == "tiktok_ads_daily_unmapped_stores"]
    assert [r.unmapped_store_count for r in unmapped] == [2]
    assert all("store-8" not in str(r.__dict__) for r in caplog.records)


async def test_a_link_without_a_store_maps_by_the_shops_numeric_id(factory):
    shop = await _linked_shop(factory, store_id=None, numeric_shop_id="store-1")
    client = FakeClient(stores=("store-2", "store-1"))
    summary = await tiktok_ads.run_tiktok_ads(
        factory, client_factory=lambda token: client, today=TODAY, shop_ids=[shop.id]
    )
    assert (summary.rows_written, summary.unmapped_stores) == (3, 1)
    assert {c[1] for c in client.calls if c[0] == "gmv_max_stores"} == {("store-1",)}


async def test_an_advertiser_with_no_gmv_max_store_still_writes_its_auction_ads(factory):
    shop = await _linked_shop(factory, store_id=None)
    client = FakeClient(stores=())
    summary = await tiktok_ads.run_tiktok_ads(
        factory, client_factory=lambda token: client, today=TODAY, shop_ids=[shop.id]
    )
    assert [r.campaign_id for r in await _rows(factory, shop.id)] == ["c-auction"]
    assert summary.unmapped_stores == 0


async def test_mark_needs_reauth_changes_status_and_error_only(factory):
    shop = await _linked_shop(factory)
    async with factory() as session:
        repo = TikTokBusinessGrantRepo(session)
        grant = await repo.active(shop.id, "advertiser")
        assert grant is not None
        marked = await repo.mark_needs_reauth(grant.id, "token_invalid code=40105")
        await session.commit()
        assert (marked.status, marked.last_error) == (
            "needs_reauth",
            "token_invalid code=40105",
        )
        assert marked.access_token == "SYNTH_token"  # kept, still sealed at rest
        assert await repo.active(shop.id, "advertiser") is None


async def test_invalid_token_marks_the_grant_and_the_status_says_reconnect(factory):
    """Q153 end to end: TikTok rejects the token -> the grant is needs_reauth -> the seller's
    status is ``needs_reauth`` ("Kết nối lại"), and the next run does not call TikTok."""
    shop = await _linked_shop(factory)
    failing = FakeClient(fail=TikTokBusinessTokenInvalidError(40105, "Access token is invalid"))
    summary = await tiktok_ads.run_tiktok_ads(
        factory, client_factory=lambda token: failing, today=TODAY, shop_ids=[shop.id]
    )
    assert summary.needs_reauth == 1
    async with factory() as session:
        grant = await TikTokBusinessGrantRepo(session).latest(shop.id, "advertiser")
        assert grant is not None and grant.status == "needs_reauth"
        assert grant.last_error == "token_invalid code=40105"
        assert "SYNTH_token" not in grant.last_error
        status = await tiktok_ads.ads_status(session, shop.id)
    assert status.status == tiktok_ads.STATUS_NEEDS_REAUTH == "needs_reauth"
    again = FakeClient()
    second = await tiktok_ads.run_tiktok_ads(
        factory, client_factory=lambda token: again, today=TODAY, shop_ids=[shop.id]
    )
    assert (second.skipped_not_linked, again.calls) == (1, [])


async def test_a_throttle_until_midnight_stops_the_run(factory):
    first = await _linked_shop(factory)
    second = await _linked_shop(factory)
    retry_at = dt.datetime(2026, 3, 11, tzinfo=dt.UTC)
    throttled = TikTokBusinessThrottledError(40100, "Too many requests")
    throttled.retry_at = retry_at
    calls: list[str] = []

    def build(token):
        calls.append(token)
        return FakeClient(fail=throttled)

    summary = await tiktok_ads.run_tiktok_ads(
        factory, client_factory=build, today=TODAY, shop_ids=[first.id, second.id]
    )
    assert summary.throttled_until == retry_at and len(calls) == 1


async def test_backfill_started_by_link(factory, monkeypatch):
    """The callback queues the backfill for new links; the backfill reads 90 days for those
    advertisers only."""
    from juli_backend.api.routes import auth_tiktok_business_advertiser as route
    from juli_backend.workers.tasks import tiktok_ads_daily as tasks

    sent: list[tuple[Any, ...]] = []
    monkeypatch.setattr(tasks.tiktok_ads_backfill_task, "delay", lambda *a: sent.append(a))
    shop_id = uuid.uuid4()
    route._start_backfill(shop_id, ["9000000000002"])
    assert sent == [(str(shop_id), ["9000000000002"])]

    shop = await _linked_shop(factory, advertisers=(ADV, "9000000000002"))
    client = FakeClient()
    await tiktok_ads.run_tiktok_ads(
        factory,
        client_factory=lambda token: client,
        today=TODAY,
        days=tiktok_ads.BACKFILL_DAYS,
        shop_ids=[shop.id],
        advertiser_ids=["9000000000002"],
    )
    assert [c for c in client.calls if c[0] == "advertiser_info"] == [
        ("advertiser_info", ("9000000000002",))
    ]
    assert ("integrated", (TODAY - dt.timedelta(days=89), TODAY)) in client.calls


async def test_backfill_enqueue_failure_never_raises(monkeypatch):
    from juli_backend.api.routes import auth_tiktok_business_advertiser as route
    from juli_backend.workers.tasks import tiktok_ads_daily as tasks

    def _broker_down(*_a):
        raise ConnectionError("broker down")

    monkeypatch.setattr(tasks.tiktok_ads_backfill_task, "delay", _broker_down)
    assert route._start_backfill(uuid.uuid4(), [ADV]) is None


def test_beat_runs_the_daily_task_once_a_day():
    from celery.schedules import crontab

    from juli_backend.workers.celery_app import celery_app

    entry = celery_app.conf.beat_schedule["tiktok-ads-daily"]
    assert entry["task"] == "juli_backend.tiktok_ads_daily"
    assert entry["schedule"] == crontab(hour=23, minute=13)
