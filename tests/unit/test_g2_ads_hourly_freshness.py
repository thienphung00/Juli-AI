"""G2-ads-hourly-server-freshness: the optional ``ads_hourly`` dataset is never a missing ads day.

The Connector may post ``ads_hourly`` (t3) beside the daily ads datasets. The server's freshness
record (``freshness.freshness`` / ``dataset_freshness``), ``already_fresh`` and the read-day
hand-out judge the ads days by the daily ads datasets only: an hourly post neither shows up as a
dataset with gaps nor makes an ads day the server already holds be handed out again, and an ads
day held by ``ads_campaign_daily`` stays held when no hourly post exists. The dataset name is a
string here (t3 adds it to the Connector mapping). Synthetic data only.
"""

from __future__ import annotations

from datetime import timedelta

from juli_backend.services.ingest import freshness, read_days
from tests.support.builders import make_tenant
from tests.unit.test_r0_read_days_freshness import NOW, TODAY, _post, _vn

ADS_HOURLY = "ads_hourly"
ADS_DAILY = "ads_campaign_daily"
V2 = "0.3.45"


async def _shop_with_ads_day(session, *, hourly: bool):
    _user, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    day = TODAY - timedelta(days=10)  # settled long ago
    posts = [_post(shop.id, day, _vn(day + timedelta(days=3), 9), dataset=ADS_DAILY)]
    if hourly:
        yesterday = TODAY - timedelta(days=1)
        posts += [
            _post(shop.id, d, _vn(d + timedelta(days=1), 9), dataset=ADS_HOURLY)
            for d in (day, yesterday)
        ]
    session.add_all(posts)
    await session.flush()
    return shop, day


async def test_the_freshness_record_has_no_ads_hourly_dataset(session):
    shop, day = await _shop_with_ads_day(session, hourly=True)
    record = await freshness.freshness(session, shop.id, "shopee", today=TODAY, now=NOW)
    assert ADS_HOURLY not in record
    got = freshness.dataset_freshness(record)
    assert ADS_HOURLY not in got
    assert day not in got[ADS_DAILY]["gaps"]  # the ads day the server holds is no gap


async def test_hourly_posts_neither_hand_out_nor_hide_an_ads_day(session):
    for hourly in (False, True):
        shop, day = await _shop_with_ads_day(session, hourly=hourly)
        answer = await read_days.read_days(
            session, shop.id, "shopee", now=NOW, connector_version=V2
        )
        datasets = answer["datasets"]
        assert ADS_HOURLY not in datasets, hourly
        assert day.isoformat() not in datasets.get(ADS_DAILY, {}).get("missing", []), hourly
        assert ADS_HOURLY not in answer["already_fresh"], hourly
        fresh = answer["freshness"]
        assert ADS_HOURLY not in (fresh if isinstance(fresh, dict) else {}), hourly


def test_already_fresh_judges_ads_by_the_daily_dataset_only():
    yesterday = TODAY - timedelta(days=1)
    hourly_only = {ADS_HOURLY: {yesterday}}
    assert read_days.already_fresh(hourly_only, TODAY, set()) == []
    both = {ADS_HOURLY: {yesterday}, ADS_DAILY: {yesterday}}
    assert read_days.already_fresh(both, TODAY, set()) == [ADS_DAILY]


async def test_ads_hourly_stays_out_even_if_listed_as_a_daily_dataset(session, monkeypatch):
    """Should a later change list ``ads_hourly`` among the daily datasets, the freshness record
    still judges it optional: never a dataset with missing days."""
    monkeypatch.setattr(freshness, "DAILY_DATASETS", (*freshness.DAILY_DATASETS, ADS_HOURLY))
    shop, _day = await _shop_with_ads_day(session, hourly=False)
    record = await freshness.freshness(session, shop.id, "shopee", today=TODAY, now=NOW)
    assert ADS_HOURLY not in record
    assert freshness.OPTIONAL_DATASETS >= {ADS_HOURLY}
