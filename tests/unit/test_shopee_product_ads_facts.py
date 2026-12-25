"""ETL-B9: per-product Shopee ads per day from ``ads_campaign_period`` (facts L1, D651).

``product_ads_days`` gives one ``ProductAdsDay`` per (item, day) from the 1-day rows only: the
campaigns of an item-day (group campaigns and GMV Max) are summed; a campaign posted both with
its Shopee id and as an older name-hash row counts once; a field some row lacks is unknown;
an item-day with no row is absent, never 0. Made-up ids and numbers only.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from juli_backend.models.platform_data import PlatformPeriodMetric
from juli_backend.repositories.shopee_product_ads import ProductAdsDay, product_ads_days
from tests.support.builders import make_shop, make_user
from tests.support.shopee_analytics import period_row
from tests.support.sql_counter import SqlCounter

pytestmark = pytest.mark.asyncio

D1, D2, D3 = date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3)
DATASET = "ads_campaign_period"


def _ads(
    shop_id: uuid.UUID,
    item: str,
    start: date,
    end: date | None = None,
    *,
    campaign: str | None = "c1",
    name: str = "Nhóm A",
    impressions: int | None = 100,
    clicks: int | None = 10,
    orders: int | None = 2,
    gmv: int | None = 200_000,
    cost: float | None = 5_000.5,
    direct_gmv: int | None = 150_000,
    direct_orders: int | None = 1,
) -> PlatformPeriodMetric:
    extra: dict[str, Any] = {}
    if cost is not None:
        extra["ads_expense"] = cost
    if direct_gmv is not None:
        extra["direct_sales"] = direct_gmv
    if direct_orders is not None:
        extra["direct_conversions"] = direct_orders
    if campaign is not None:
        extra["campaign_id"] = campaign
    segment = f"cid_{campaign}" if campaign is not None else f"c{abs(hash(name)) % 10**12:012d}"
    return period_row(
        shop_id,
        DATASET,
        start,
        end or start,
        item_id=item,
        stream="ads",
        segment=segment,
        platform_source=name,
        order_type="placed",
        impressions=impressions,
        clicks=clicks,
        orders=orders,
        gmv=gmv,
        extra=extra,
    )


async def _shop(session) -> uuid.UUID:
    user = await make_user(session)
    shop = await make_shop(session, user, platform="shopee")
    return shop.id


async def test_one_day_row_gives_the_item_day(session) -> None:
    shop_id = await _shop(session)
    session.add(_ads(shop_id, "11", D1))
    await session.flush()

    got = await product_ads_days(session, shop_id, D1, D3)

    assert got == {
        ("11", D1): ProductAdsDay(
            cost=Decimal("5000.5"),
            clicks=Decimal(10),
            impressions=Decimal(100),
            gmv_broad=Decimal(200_000),
            orders_broad=Decimal(2),
            gmv_direct=Decimal(150_000),
            orders_direct=Decimal(1),
        )
    }


async def test_a_day_without_a_row_is_absent_not_zero(session) -> None:
    shop_id = await _shop(session)
    session.add_all([_ads(shop_id, "11", D1), _ads(shop_id, "11", D3)])
    await session.flush()

    got = await product_ads_days(session, shop_id, D1, D3)

    assert set(got) == {("11", D1), ("11", D3)}
    assert ("11", D2) not in got


async def test_two_campaigns_on_one_item_day_are_summed(session) -> None:
    shop_id = await _shop(session)
    session.add_all(
        [
            _ads(shop_id, "11", D1, campaign="c1", name="Nhóm A"),
            _ads(
                shop_id,
                "11",
                D1,
                campaign="c9",
                name="GMV Max",
                impressions=50,
                clicks=5,
                orders=0,
                gmv=0,
                cost=1_000,
                direct_gmv=0,
                direct_orders=0,
            ),
        ]
    )
    await session.flush()

    day = (await product_ads_days(session, shop_id, D1, D1))[("11", D1)]

    assert day.cost == Decimal("6000.5")
    assert day.clicks == Decimal(15)
    assert day.impressions == Decimal(150)
    assert day.gmv_broad == Decimal(200_000)
    assert day.orders_broad == Decimal(2)
    assert day.gmv_direct == Decimal(150_000)
    assert day.orders_direct == Decimal(1)


async def test_period_rows_longer_than_one_day_are_left_out(session) -> None:
    shop_id = await _shop(session)
    session.add_all(
        [
            _ads(shop_id, "11", D1, D3, campaign="c1"),  # the page's own 3-day window
            _ads(shop_id, "12", D2, D3, campaign="c2"),
            _ads(shop_id, "11", D2, campaign="c1", clicks=3),
        ]
    )
    await session.flush()

    got = await product_ads_days(session, shop_id, D1, D3)

    assert list(got) == [("11", D2)]
    assert got[("11", D2)].clicks == Decimal(3)


async def test_a_campaign_with_an_id_row_and_an_old_name_row_counts_once(session) -> None:
    shop_id = await _shop(session)
    session.add_all(
        [
            _ads(shop_id, "11", D1, campaign="c1", name="Nhóm A", clicks=10),
            # the same campaign read before F4.5, keyed by its name (no campaign id)
            _ads(shop_id, "11", D1, campaign=None, name="Nhóm A", clicks=10),
            # a different campaign with no id still counts
            _ads(shop_id, "11", D1, campaign=None, name="Nhóm B", clicks=4),
        ]
    )
    await session.flush()

    day = (await product_ads_days(session, shop_id, D1, D1))[("11", D1)]

    assert day.clicks == Decimal(14)


async def test_a_field_one_row_lacks_is_unknown(session) -> None:
    shop_id = await _shop(session)
    session.add_all(
        [
            _ads(shop_id, "11", D1, campaign="c1", cost=None, gmv=None),
            _ads(shop_id, "11", D1, campaign="c2", name="Nhóm B"),
        ]
    )
    await session.flush()

    day = (await product_ads_days(session, shop_id, D1, D1))[("11", D1)]

    assert day.cost is None
    assert day.gmv_broad is None
    assert day.clicks == Decimal(20)


async def test_shop_level_rows_other_datasets_shops_and_days_are_left_out(session) -> None:
    shop_id = await _shop(session)
    other = await _shop(session)
    session.add_all(
        [
            _ads(shop_id, "", D1),  # no item: not a product
            _ads(other, "11", D1),
            _ads(shop_id, "11", date(2026, 11, 30)),
            period_row(shop_id, "product_period", D1, D1, item_id="11", clicks=99),
            _ads(shop_id, "13", D2),
        ]
    )
    await session.flush()

    got = await product_ads_days(session, shop_id, D1, D3)

    assert list(got) == [("13", D2)]


async def test_one_read_is_one_query(session) -> None:
    shop_id = await _shop(session)
    session.add_all([_ads(shop_id, "11", D1), _ads(shop_id, "12", D2)])
    await session.flush()
    counter = SqlCounter.attach(session.bind)

    with counter.measure() as seen:
        await product_ads_days(session, shop_id, D1, D3)

    assert seen.statements == 1, seen.describe()
