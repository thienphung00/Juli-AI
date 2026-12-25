"""Chat's typed gold reads (D670): registry id, window, scope -> stored day values. Synthetic
rows on the unit SQLite; each edge case the shape probes report (partial product days, gaps,
NULL columns, SKU-only and residual rows) has a fixture here."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest

from juli_backend.models.businesses import Business
from juli_backend.models.shopee_metrics import (
    ShopeeProductMetricsDaily,
    ShopeeShopMetricsDaily,
    ShopeeSourceMetricsDaily,
)
from juli_backend.services.analytics_agent import gold_reads
from juli_backend.services.analytics_agent.data_service import ServiceData
from juli_backend.services.analytics_agent.gold_reads import ReadScope, ReadWindow
from juli_backend.services.metrics.registry import Level, Platform
from tests.support.builders import make_tenant

D0 = date(2026, 11, 2)
DAYS = [D0 + timedelta(days=i) for i in range(4)]


def _shop_day(shop_id: Any, day: date, **kw: Any) -> ShopeeShopMetricsDaily:
    base: dict[str, Any] = {"order_type": "confirmed", "complete": True}
    return ShopeeShopMetricsDaily(shop_id=shop_id, day=day, **(base | kw))


def _product(shop_id: Any, day: date, item: str, **kw: Any) -> ShopeeProductMetricsDaily:
    base: dict[str, Any] = {"order_type": "confirmed", "source": "test"}
    return ShopeeProductMetricsDaily(shop_id=shop_id, day=day, item_id=item, **(base | kw))


@pytest.fixture
async def shop(session: Any) -> Any:
    business = Business(name="b")
    session.add(business)
    await session.flush()
    _, shop = await make_tenant(session, platform="shopee", business_id=business.id)
    sid = shop.id
    session.add_all(
        [
            _shop_day(sid, DAYS[0], gmv=Decimal(100), orders=2, ads_spend=Decimal(10),
                      affiliate_commission=Decimal(4), product_clicks=7),
            # a gap: DAYS[1] has no row at all
            _shop_day(sid, DAYS[2], gmv=Decimal(50), orders=1, ads_spend=None,
                      affiliate_commission=None),
            _shop_day(sid, DAYS[3], gmv=None, orders=None, complete=False,
                      affiliate_commission=Decimal(99)),  # no order data: no day of a window
            _product(sid, DAYS[0], "p1", gmv=Decimal(60), orders=1, units=1,
                     ads_spend=Decimal(2)),
            _product(sid, DAYS[0], "sku:G1", gmv=Decimal(30), orders=1, units=1),
            _product(sid, DAYS[0], "__residual__", gmv=Decimal(5), orders=0, units=0),
            _product(sid, DAYS[2], "p2", gmv=Decimal(50), orders=1, units=2, ads_spend=None),
            ShopeeSourceMetricsDaily(shop_id=sid, day=DAYS[0], item_id=None, source="live",
                                     views=10, clicks=3, orders=1, gmv=Decimal(40)),
            ShopeeSourceMetricsDaily(shop_id=sid, day=DAYS[0], item_id="p1", source="video",
                                     views=None, clicks=None, orders=0, gmv=Decimal(0)),
        ]
    )  # fmt: skip
    await session.flush()
    return shop


def _scope(shop: Any, level: Level = Level.shop, item: str | None = None) -> ReadScope:
    return ReadScope(shop.id, Platform.shopee, shop.business_id, level, item)


async def test_shop_ids_read_their_gold_columns(session: Any, shop: Any) -> None:
    rows = await gold_reads.read_days(
        session, ("gmv", "cost_ads", "clicks"), ReadWindow(None, DAYS[-1]), _scope(shop)
    )
    assert [r.day for r in rows] == [DAYS[0], DAYS[2], DAYS[3]]  # the gap stays a gap
    assert rows[0].values == {"gmv": Decimal(100), "cost_ads": Decimal(10), "clicks": 7}
    assert rows[1].values["cost_ads"] is None  # NULL stays NULL, never 0
    assert [r.complete for r in rows] == [True, True, False]


async def test_window_bounds_are_inclusive(session: Any, shop: Any) -> None:
    rows = await gold_reads.read_days(session, ("gmv",), ReadWindow(DAYS[1], DAYS[2]), _scope(shop))
    assert [r.day for r in rows] == [DAYS[2]]


async def test_product_reads_leave_out_sku_and_residual_rows(session: Any, shop: Any) -> None:
    rows = await gold_reads.read_days(
        session, ("gmv",), ReadWindow(None, DAYS[-1]), _scope(shop, Level.product),
        per_entity=True,
    )  # fmt: skip
    got = {(r.day, r.entity): r.values["gmv"] for r in rows}
    assert got == {(DAYS[0], "p1"): Decimal(60), (DAYS[2], "p2"): Decimal(50)}


async def test_product_sum_of_null_rows_is_unknown(session: Any, shop: Any) -> None:
    window = ReadWindow(None, DAYS[-1])
    p1 = await gold_reads.read_days(
        session, ("cost_ads",), window, _scope(shop, Level.product, "p1")
    )
    p2 = await gold_reads.read_days(
        session, ("cost_ads",), window, _scope(shop, Level.product, "p2")
    )
    assert p1[0].values["cost_ads"] == Decimal(2)  # the stated row
    assert p2[0].values["cost_ads"] is None  # no row states it: unknown, not 0


async def test_channel_rows_are_per_source_of_the_scope(session: Any, shop: Any) -> None:
    window = ReadWindow(None, DAYS[-1])
    whole = await gold_reads.read_days(
        session, ("views", "gmv"), window, _scope(shop, Level.channel)
    )
    one = await gold_reads.read_days(session, ("views",), window, _scope(shop, Level.channel, "p1"))
    assert [(r.entity, r.values["views"]) for r in whole] == [("live", 10)]
    assert [(r.entity, r.values["views"]) for r in one] == [("video", None)]


async def test_an_id_gold_does_not_store_is_refused(session: Any, shop: Any) -> None:
    with pytest.raises(gold_reads.UnreadableId):
        await gold_reads.read_days(
            session, ("views",), ReadWindow(None, DAYS[-1]), _scope(shop, Level.product)
        )
    assert "views" not in gold_reads.PRODUCT_COLUMNS


async def test_read_window_is_the_registry_value_of_the_summed_days(
    session: Any, shop: Any
) -> None:
    window = ReadWindow(DAYS[0], DAYS[-1])
    got = await gold_reads.read_window(session, ("gmv", "cost_affiliate"), window, _scope(shop))
    assert got["gmv"].value == Decimal(150)
    # DAYS[3] has a commission but no order data: no day of the window (P100-A)
    assert got["cost_affiliate"].value == Decimal(4)
    assert got["gmv"].days_with_data == 2
    empty = await gold_reads.read_window(
        session, ("cost_affiliate",), ReadWindow(DAYS[2], DAYS[2]), _scope(shop)
    )
    assert empty["cost_affiliate"].value is None
    assert empty["cost_affiliate"].reason == "no_stated_day"


async def test_every_read_carries_business_and_platform(session: Any, shop: Any) -> None:
    got = await gold_reads.read_window(
        session, ("gmv",), ReadWindow(DAYS[0], DAYS[0]), _scope(shop)
    )
    assert got["gmv"].scope.business_id == shop.business_id
    assert shop.business_id is not None
    business = shop.business_id

    @asynccontextmanager
    async def factory() -> AsyncIterator[Any]:
        yield session

    # ServiceData rolls its session back after the read: the seeded rows go, so it runs last
    scope = await ServiceData(factory, shop.id)._scope()
    assert (scope.business_id, scope.platform) == (business, Platform.shopee)


async def test_only_confirmed_rows_are_read(session: Any, shop: Any) -> None:
    """Gold also has room for `placed` / `paid` rows of the same day (verify F2): every shop
    and product read takes the `confirmed` ones only, never a sum of both."""
    sid = shop.id
    session.add_all(
        [
            _shop_day(sid, DAYS[0], order_type="placed", gmv=Decimal(1000), orders=20,
                      affiliate_commission=Decimal(400)),
            _product(sid, DAYS[0], "p1", order_type="paid", gmv=Decimal(600), orders=10,
                     units=10),
        ]
    )  # fmt: skip
    await session.flush()
    window = ReadWindow(None, DAYS[-1])
    shop_rows = await gold_reads.read_days(session, ("gmv",), window, _scope(shop))
    assert [r.values["gmv"] for r in shop_rows if r.day == DAYS[0]] == [Decimal(100)]
    p1 = await gold_reads.read_days(session, ("gmv",), window, _scope(shop, Level.product, "p1"))
    assert [r.values["gmv"] for r in p1] == [Decimal(60)]
    summed = await gold_reads.read_window(
        session, ("cost_affiliate",), ReadWindow(DAYS[0], DAYS[0]), _scope(shop)
    )
    assert summed["cost_affiliate"].value == Decimal(4)


async def test_product_rows_of_one_day_are_summed(session: Any, shop: Any) -> None:
    """Several product rows of one day add up (verify F5): the shop-wide product read sums the
    day's items, a product read sums its own rows. Variation rows of ONE item and day cannot be
    stored beside the item's row today (`uq_product_metrics_daily` has no variation_id), so the
    same-item case is the per-day sum over items."""
    session.add(_product(shop.id, DAYS[0], "p3", gmv=Decimal(15), orders=2, units=3,
                         ads_spend=Decimal(1)))  # fmt: skip
    await session.flush()
    window = ReadWindow(None, DAYS[-1])
    rows = await gold_reads.read_days(
        session, ("gmv", "orders", "units", "cost_ads"), window, _scope(shop, Level.product)
    )
    day0 = [r.values for r in rows if r.day == DAYS[0]]
    want = {"gmv": Decimal(75), "orders": 2 + 1, "units": 1 + 3, "cost_ads": Decimal(3)}
    assert day0 == [want]
