"""ETL-G2 gap 15 (owner Q198 A): Shopee ads hour of day.

The Connector sums the DVHT time graph's quarter-hour buckets (``report/get_time_graph``, the
call it already makes per ads day) into GMT+7 hours and posts ``ads_hourly``: one row per hour.
The backend stores each as its own ``platform_daily_metrics`` row, segment ``ads_hour_00`` ..
``ads_hour_23``, dataset ``ads_hourly`` (no migration; one writer). It never lands in
``ads_campaign_daily``, so no ads-spend reader counts it.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.services.ingest import connector_readers, gateway, mapping, min_version
from juli_backend.services.ingest.gateway import IngestRejected
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.ingest.readers import load_ad_spend
from juli_backend.services.ingest.schemas import IngestBody, ShopeeAdsHourlyRow
from tests.unit.test_shopee_file_datasets import _shop

DAY = date(2026, 11, 18)


@pytest.fixture(autouse=True)
def gate(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


def _post(version: str = "0.3.47", rows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "source": "extension",
        "source_version": version,
        "captured_at": "2026-11-19T23:40:00+00:00",
        "period": {"start": DAY.isoformat(), "end": DAY.isoformat(), "granularity": "day"},
        "order_type": "placed",
        "rows": rows
        if rows is not None
        else [
            {
                "date": DAY.isoformat(),
                "hour": 0,
                "impression": 120,
                "click": 6,
                "cost": 4_500,
                "broad_gmv": 150_000,
                "broad_order": 1,
                "direct_gmv": 100_000,
                "direct_order": 1,
            },
            {
                "date": DAY.isoformat(),
                "hour": 13,
                "impression": 900,
                "click": 40,
                "cost": 31_000,
                "broad_gmv": 0,
                "broad_order": 0,
            },
        ],
    }


async def _ingest(session, shop, body: dict[str, Any]):
    return await gateway.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset="ads_hourly",
        body=IngestBody.model_validate(body),
        token_id=None,
        now=datetime(2026, 11, 19, 23, 45),
    )


async def _rows(session, shop, dataset: str) -> list[PlatformDailyMetric]:
    found = await session.scalars(
        select(PlatformDailyMetric).where(
            PlatformDailyMetric.shop_id == shop.id, PlatformDailyMetric.dataset == dataset
        )
    )
    return list(found.all())


def test_the_24_hour_segment_names_are_pinned():
    assert mapping.ADS_HOUR_SEGMENTS == tuple(f"ads_hour_{h:02d}" for h in range(24))
    assert mapping.ads_hour_segment(0) == "ads_hour_00"
    assert mapping.ads_hour_segment(23) == "ads_hour_23"
    # the segment column is String(16)
    assert max(len(s) for s in mapping.ADS_HOUR_SEGMENTS) <= 16


@pytest.mark.parametrize("hour", [-1, 24])
def test_an_hour_outside_0_23_is_refused_by_the_row_model(hour):
    with pytest.raises(ValidationError) as excinfo:
        ShopeeAdsHourlyRow(date=DAY, hour=hour)
    assert [e["loc"] for e in excinfo.value.errors()] == [("hour",)]


async def test_each_hour_is_its_own_ads_row_and_no_campaign_day_is_written(session):
    shop = await _shop(session)
    await _ingest(session, shop, _post())
    await session.commit()
    rows = {r.segment: r for r in await _rows(session, shop, "ads_hourly")}
    assert set(rows) == {"ads_hour_00", "ads_hour_13"}
    first = rows["ads_hour_00"]
    assert first.stream == mapping.STREAM_ADS and first.day == DAY and first.item_id == ""
    assert first.order_type == "placed"
    assert first.impressions == Decimal(120) and first.clicks == Decimal(6)
    assert first.gmv == Decimal(150_000) and first.orders == Decimal(1)
    assert first.extra["cost"] == 4_500 and first.extra["direct_gmv"] == 100_000
    # a figure Shopee did not give stays missing, never 0
    assert rows["ads_hour_13"].extra.get("direct_gmv") is None
    assert await _rows(session, shop, "ads_campaign_daily") == []


async def test_hourly_rows_never_reach_the_ads_spend_reader(session):
    shop = await _shop(session)
    await _ingest(session, shop, _post())
    await session.commit()
    spend = await load_ad_spend(session, shop.id, DAY, DAY)
    # the hourly rows are no campaign day: no spend, and the day is not "read" for ads spend
    assert spend.campaigns == {} and spend.covered_days == 0
    assert spend.total == Decimal(0)


async def test_a_connector_before_0_3_47_is_refused_for_ads_hourly(session):
    # GAP-g2-ads-hourly-day-bucket: 0.3.46 replayed the page's agg_interval and could post a whole
    # day as hour 00, so its ads_hourly posts are refused from 0.3.47's deploy on.
    shop = await _shop(session)
    for version in ("0.3.45", "0.3.46"):
        with pytest.raises(IngestRejected) as excinfo:
            await _ingest(session, shop, _post(version))
        assert excinfo.type is IngestRejected
    assert await _rows(session, shop, "ads_hourly") == []


async def test_a_0_3_47_connector_posts_ads_hourly(session):
    shop = await _shop(session)
    await _ingest(session, shop, _post("0.3.47"))
    await session.commit()
    segments = {r.segment for r in await _rows(session, shop, "ads_hourly")}
    assert segments == {"ads_hour_00", "ads_hour_13"}


def test_the_version_floor_and_reader_map_name_ads_hourly():
    assert min_version.VERSION_0_3_47 == (0, 3, 47)
    assert min_version.dataset_floor("ads_hourly") == (0, 3, 47)
    assert not min_version.dataset_allowed("ads_hourly", "0.3.46")
    assert min_version.dataset_allowed("ads_hourly", "0.3.47")
    assert "ads_hourly" in connector_readers.READER_DATASETS["ads"]
    assert "ads_hourly" in gateway.ADS_ONLY_DATASETS
    assert mapping.DATASETS[("shopee", "ads_hourly")].has_order_type is True
