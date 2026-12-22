"""G2-ads-hourly-ignored-dataset: an hourly ads post never rebuilds a stored day.

The Connector posts ``ads_hourly`` (optional, t3) many times a day; it cannot change a day's shop or
product numbers (the daily ads datasets do), so the ingest hook must not rebuild the payload's day
on every hourly post. The name is a string here: t3 adds the dataset to the Connector mapping.
"""

from __future__ import annotations

import uuid
from datetime import date

from juli_backend.services.shopee_analytics import materialize

ADS_HOURLY = "ads_hourly"


def test_ads_hourly_is_an_ignored_dataset():
    assert ADS_HOURLY in materialize.IGNORED_DATASETS


async def test_an_hourly_ads_post_rebuilds_no_day(session, monkeypatch):
    calls: list[str] = []

    async def record(*_a, **_k):
        calls.append("rebuild")
        return 0

    monkeypatch.setattr(materialize, "rebuild_days", record)
    monkeypatch.setattr(materialize, "mark_outdated", record)
    day = date(2026, 12, 20)
    await materialize.after_ingest(
        session, uuid.uuid4(), platform="shopee", dataset=ADS_HOURLY, start=day, end=day
    )
    assert calls == []
    await materialize.after_ingest(
        session, uuid.uuid4(), platform="shopee", dataset="ads_campaign_daily", start=day, end=day
    )
    assert calls == ["rebuild"]  # the control: a daily ads post still rebuilds its day
