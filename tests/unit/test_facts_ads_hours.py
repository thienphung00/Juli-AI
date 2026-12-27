"""G4-hourly-ads: ONE typed loader of Shopee's ads by hour (``facts.ads_hours``; D711, D715, D722).
Synthetic rows on the unit SQLite. One order_type per shop-day, then the hour-00-only skip."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from juli_backend.facts import ads_hours
from juli_backend.models.businesses import Business
from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.repositories import PlatformDailyMetricsRepo
from tests.support.builders import make_tenant

D0 = date(2026, 11, 2)
D1 = date(2026, 11, 3)
WIN = (date(2026, 11, 1), date(2026, 11, 30))


def _row(shop: Any, day: date, hour: int, **kw: Any) -> PlatformDailyMetric:
    now = datetime(2026, 11, 20)
    base: dict[str, Any] = {
        "order_type": "placed",
        "orders": Decimal(2),
        "gmv": Decimal(500),
        "extra": {"cost": 50},
        "source": "connector",
        "source_rank": 1,
        "source_version": "0.3.47",
        "confidence": "high",
        "captured_at": now,
        "updated_at": now,
    }
    return PlatformDailyMetric(
        shop_id=shop.id,
        platform=kw.pop("platform", "shopee"),
        dataset="ads_hourly",
        day=day,
        item_id="",
        stream="ads",
        segment=f"ads_hour_{hour:02d}",
        **(base | kw),
    )


@pytest.fixture
async def shop(session: Any) -> Any:
    business = Business(name="b")
    session.add(business)
    await session.flush()
    _, shop = await make_tenant(session, platform="shopee", business_id=business.id)
    return shop


async def _load(session: Any, shop: Any) -> ads_hours.AdsHours | None:
    return await ads_hours.load_ads_by_hour(PlatformDailyMetricsRepo(session), shop.id, *WIN)


def _by_hour(got: ads_hours.AdsHours) -> dict[int, ads_hours.AdsHour]:
    return {h.hour: h for h in got.hours}


async def test_a_placed_day_sums_its_hours_and_unknown_cost_is_none(
    session: Any, shop: Any
) -> None:
    session.add_all(
        [_row(shop, D0, 19), _row(shop, D1, 19), _row(shop, D0, 20, orders=None, extra={})]
    )
    await session.flush()
    got = await _load(session, shop)
    assert got is not None
    assert (got.days, got.days_skipped) == (2, 0)
    h = _by_hour(got)
    assert (h[19].orders, h[19].gmv, h[19].cost) == (4, 1000, 100)
    assert h[20].orders is None and h[20].cost is None  # unknown, never 0
    assert got.basis_by_day == {D0: "placed", D1: "placed"}


async def test_case1_a_paid_row_beside_placed_rows_is_never_added(session: Any, shop: Any) -> None:
    session.add_all(
        [
            _row(shop, D0, 19),
            _row(shop, D0, 20),
            _row(shop, D0, 19, order_type="paid", orders=Decimal(9), gmv=Decimal(900)),
        ]
    )
    await session.flush()
    got = await _load(session, shop)
    assert got is not None
    h = _by_hour(got)
    assert (h[19].orders, h[19].gmv, h[19].cost) == (2, 500, 50)
    assert got.basis_by_day == {D0: "placed"}


async def test_case2_a_day_never_mixes_placed_and_paid_hours(session: Any, shop: Any) -> None:
    session.add_all([_row(shop, D0, 19), _row(shop, D0, 21, order_type="paid", orders=Decimal(7))])
    await session.flush()
    got = await _load(session, shop)
    assert got is not None
    assert set(_by_hour(got)) == {19}  # the paid-only hour 21 is not read
    assert got.days == 1


async def test_case3_a_paid_only_day_is_read_on_the_paid_basis(session: Any, shop: Any) -> None:
    session.add_all([_row(shop, D0, 19, order_type="paid", orders=Decimal(5))])
    await session.flush()
    got = await _load(session, shop)
    assert got is not None
    assert _by_hour(got)[19].orders == 5
    assert got.basis_by_day == {D0: "paid"}


async def test_case4_a_placed_hour_zero_only_day_is_skipped_even_beside_paid_hours(
    session: Any, shop: Any
) -> None:
    session.add_all(
        [
            _row(shop, D0, 0),  # placed, hour 00 only
            *[_row(shop, D0, h, order_type="paid", orders=Decimal(1)) for h in range(24)],
            _row(shop, D1, 19),
        ]
    )
    await session.flush()
    got = await _load(session, shop)
    assert got is not None
    assert (got.days, got.days_skipped) == (1, 1)
    assert set(_by_hour(got)) == {19}  # no fallback to the paid hours of the skipped day
    assert D0 not in got.basis_by_day


async def test_only_skipped_days_or_no_rows_is_none(session: Any, shop: Any) -> None:
    assert await _load(session, shop) is None
    session.add_all([_row(shop, D0, 0)])
    await session.flush()
    assert await _load(session, shop) is None  # the only day is hour-00-only: unknown, not 0


async def test_a_day_with_neither_placed_nor_paid_rows_is_not_counted(
    session: Any, shop: Any
) -> None:
    """t3 LOW-B: a day holding only another order_type keeps nothing, so it is no day of either
    basis and is not counted in ``days``."""
    session.add_all([_row(shop, D0, 19), _row(shop, D0 + timedelta(days=1), 20, order_type="none")])
    await session.flush()
    got = await _load(session, shop)
    assert got is not None
    assert (got.days, got.days_skipped) == (1, 0)
    assert list(got.basis_by_day) == [D0]


async def test_an_open_start_reads_from_the_first_stored_day(session: Any, shop: Any) -> None:
    session.add_all([_row(shop, D0, 19)])
    await session.flush()
    got = await ads_hours.load_ads_by_hour(PlatformDailyMetricsRepo(session), shop.id, None, WIN[1])
    assert got is not None and got.days == 1


async def test_a_tiktok_shop_has_no_ads_by_hour(session: Any) -> None:
    business = Business(name="t")
    session.add(business)
    await session.flush()
    _, tt = await make_tenant(session, platform="tiktok", business_id=business.id)
    assert await ads_hours.load_ads_by_hour(PlatformDailyMetricsRepo(session), tt.id, *WIN) is None


def test_ads_by_hour_is_a_shopee_only_ingest_dataset() -> None:
    """Why the loader needs no platform check: TikTok has no ``ads_hourly`` dataset to post."""
    from juli_backend.services.ingest.mapping import DATASETS

    assert ("shopee", ads_hours.ADS_HOURLY) in DATASETS
    assert ("tiktok", ads_hours.ADS_HOURLY) not in DATASETS


async def test_one_query_per_call(session: Any, shop: Any) -> None:
    from tests.support.sql_counter import SqlCounter

    session.add_all([_row(shop, D0, 19)])
    await session.flush()
    counter = SqlCounter.attach(session.bind)
    try:
        with counter.measure() as seen:
            await _load(session, shop)
    finally:
        counter.detach()
    assert seen.statements == 1, seen.describe()
