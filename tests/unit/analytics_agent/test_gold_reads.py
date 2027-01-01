"""Chat's typed gold reads (D670): registry id, window, scope -> stored day values. Synthetic
rows on the unit SQLite; each edge case the shape probes report (partial product days, gaps,
NULL columns, SKU-only and residual rows) has a fixture here."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from juli_backend.models.agent_tables import (
    BasketMixDaily,
    OrderValueBandDaily,
    PackPriceDaily,
    ProductPairDaily,
    SalesByHourDaily,
)
from juli_backend.models.businesses import Business
from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.models.shopee_metrics import (
    ShopeeProductMetricsDaily,
    ShopeeShopMetricsDaily,
    ShopeeSourceMetricsDaily,
)
from juli_backend.services.analytics_agent import gold_reads
from juli_backend.services.analytics_agent.data_service import ServiceData
from juli_backend.services.analytics_agent.gold_reads import ReadScope, ReadWindow
from juli_backend.services.metrics.registry import Level, Platform, orders_at_or_above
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


# ---------------------------------------------------------------------------------------------
# ETL-G4: the five agent tables (G4-R1, G4-R6, G4-R7). Invented ids and figures.


def _common(shop: Any, day: date) -> dict[str, Any]:
    return {
        "shop_id": shop.id,
        "business_id": shop.business_id,
        "platform": shop.platform,
        "day": day,
        "derivation_version": "t",
    }


def _basket(shop: Any, day: date, key: str, **kw: Any) -> BasketMixDaily:
    base: dict[str, Any] = {
        "channel": "other",
        "orders": 1,
        "units": 1,
        "gmv": Decimal(10),
        "pack_units": 1,
        "products": 1,
    }
    return BasketMixDaily(**_common(shop, day), basket_key=key, **(base | kw))


def _band(shop: Any, day: date, floor: int, item: str | None = None, **kw: Any) -> Any:
    base: dict[str, Any] = {"orders": 1, "multi_product_orders": 0, "gmv": Decimal(60_000)}
    return OrderValueBandDaily(**_common(shop, day), item_id=item, band_floor=floor, **(base | kw))


def _hour(shop: Any, day: date, hour: int, item: str | None = None, **kw: Any) -> Any:
    base: dict[str, Any] = {"channel": "other", "orders": 1, "units": 1, "gmv": Decimal(10)}
    return SalesByHourDaily(**_common(shop, day), item_id=item, hour=hour, **(base | kw))


def _pack(shop: Any, day: date, item: str, variation: str, **kw: Any) -> PackPriceDaily:
    base: dict[str, Any] = {
        "orders": 1,
        "units": 2,
        "gmv": Decimal(100),
        "pack_count": 3,
        "pack_source": "name",
        "pack_units": 6,
    }
    return PackPriceDaily(**_common(shop, day), item_id=item, variation_id=variation, **base | kw)


def _ads_hour(shop: Any, day: date, hour: int, **kw: Any) -> PlatformDailyMetric:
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
        platform="shopee",
        dataset="ads_hourly",
        day=day,
        item_id="",
        stream="ads",
        segment=f"ads_hour_{hour:02d}",
        **(base | kw),
    )


@pytest.fixture
async def agent_shop(session: Any, shop: Any) -> Any:
    d0, d1, d2 = DAYS[0], DAYS[1], DAYS[2]
    session.add_all(
        [
            # two variations of one product in one basket merge; another day adds up
            _basket(shop, d0, "p1:v1×1+p2:×2", orders=3, units=9, pack_units=12, gmv=Decimal(300)),
            _basket(shop, d0, "p1:v2×1+p2:×2", orders=1, units=3, pack_units=4, gmv=Decimal(100),
                    channel="ttlk"),
            _basket(shop, d1, "p1:v1×1+p2:×2", orders=2, units=6, pack_units=None,
                    gmv=Decimal(200)),
            _basket(shop, d1, "p3:×1", orders=5, units=5, pack_units=5, gmv=Decimal(50),
                    products=1),
            _band(shop, d0, 50_000, orders=4, multi_product_orders=1, gmv=Decimal(220_000)),
            _band(shop, d1, 50_000, orders=2, multi_product_orders=1, gmv=Decimal(110_000)),
            _band(shop, d1, 100_000, orders=2, multi_product_orders=2, gmv=Decimal(300_000)),
            _band(shop, d0, 50_000, "p1", orders=1, gmv=Decimal(55_000)),
            ProductPairDaily(**_common(shop, d0), item_a="p1", item_b="p2", orders=3,
                             gmv=Decimal(90)),
            ProductPairDaily(**_common(shop, d1), item_a="p1", item_b="p2", orders=2,
                             gmv=Decimal(60)),
            ProductPairDaily(**_common(shop, d1), item_a="p2", item_b="p3", orders=9,
                             gmv=Decimal(10)),
            _hour(shop, d0, 19, orders=3, units=4, gmv=Decimal(300)),
            _hour(shop, d0, 19, channel="ttlk", orders=1, units=1, gmv=Decimal(50)),
            _hour(shop, d1, 19, orders=2, units=2, gmv=Decimal(100)),
            _hour(shop, d1, 8, orders=1, units=1, gmv=Decimal(30)),
            _hour(shop, d0, 19, "p1", orders=2, units=2, gmv=Decimal(80)),
            _ads_hour(shop, d0, 19),
            _ads_hour(shop, d0, 20, orders=None, extra={}),
            _ads_hour(shop, d1, 0),  # a day whose only row is hour 00: skipped
            _pack(shop, d0, "p1", "v1", units=2, gmv=Decimal(100), pack_units=6),
            _pack(shop, d1, "p1", "v1", units=4, gmv=Decimal(300), pack_units=12),
            _pack(shop, d2, "p1", "v1", units=1, gmv=Decimal(1000), pack_units=None,
                  pack_count=None, pack_source="unknown"),
            _pack(shop, d0, "p2", "", units=3, gmv=Decimal(30), pack_units=None, pack_count=None,
                  pack_source="unknown"),
        ]
    )  # fmt: skip
    await session.flush()
    return shop


WIN = ReadWindow(DAYS[0], DAYS[2])


async def test_basket_mix_merges_variations_and_counts_unknown_packs(
    session: Any, agent_shop: Any
) -> None:
    got = await gold_reads.read_basket_mix(session, WIN, _scope(agent_shop))
    assert got.rows[0]["items"] == [("p1", 1), ("p2", 2)]  # the most ordered basket first
    assert got.rows[1]["items"] == [("p3", 1)] and got.rows[1]["orders"] == 5
    mix = got.rows[0]
    assert mix["items"] == [("p1", 1), ("p2", 2)]  # v1 and v2 of p1 are one product
    assert (mix["orders"], mix["units"], mix["gmv"]) == (6, 18, Decimal(600))
    assert mix["pack_units"] == 16  # the known packs only ...
    assert mix["pack_unknown_orders"] == 2  # ... and the orders left out are counted
    assert got.totals["orders"] == 11 and got.totals["baskets"] == 2
    assert got.totals["channels"] == {"ttlk": 1, "other": 10, "unknown": 0}
    assert got.scope.business_id == agent_shop.business_id
    assert got.scope.platform is Platform.shopee


async def test_basket_pack_units_unknown_when_every_row_is_null(
    session: Any, agent_shop: Any
) -> None:
    got = await gold_reads.read_basket_mix(
        session, ReadWindow(DAYS[1], DAYS[1]), _scope(agent_shop)
    )
    only = [r for r in got.rows if r["items"] == [("p1", 1), ("p2", 2)]][0]
    assert only["pack_units"] is None and only["pack_unknown_orders"] == 2  # never 0


async def test_bands_sum_the_days_and_the_registry_gives_the_ratios(
    session: Any, agent_shop: Any
) -> None:
    got = await gold_reads.read_order_value_bands(session, WIN, _scope(agent_shop))
    assert [r["band_floor"] for r in got.rows] == [50_000, 100_000]
    first = got.rows[0]
    assert (first["orders"], first["multi_product_orders"]) == (6, 2)
    assert first["gmv"] == Decimal(330_000) and first["aov"] == Decimal(55_000)  # registry aov
    assert first["multi_product_share"] == Decimal(2) * 100 / 6
    assert got.totals["orders"] == 8 and got.totals["multi_product_orders"] == 4
    assert got.totals["multi_product_share"] == Decimal(50)
    # the threshold rounds UP to a band floor (registry helper)
    assert gold_reads.orders_from_threshold(got, Decimal(60_000)) == (2, 100_000)
    assert gold_reads.orders_from_threshold(got, Decimal(50_000)) == (8, 50_000)
    assert orders_at_or_above({}, Decimal(1)) is None


async def test_bands_of_one_product_read_that_products_rows(session: Any, agent_shop: Any) -> None:
    got = await gold_reads.read_order_value_bands(
        session, WIN, _scope(agent_shop, Level.product, "p1")
    )
    assert [(r["band_floor"], r["orders"]) for r in got.rows] == [(50_000, 1)]


async def test_a_window_with_no_stored_row_is_unknown_not_zero(
    session: Any, agent_shop: Any
) -> None:
    far = ReadWindow(date(2025, 1, 1), date(2025, 1, 31))
    scope = _scope(agent_shop)
    bands = await gold_reads.read_order_value_bands(session, far, scope)
    assert bands.rows == () and bands.totals["orders"] is None
    baskets = await gold_reads.read_basket_mix(session, far, scope)
    assert baskets.rows == () and baskets.totals["orders"] is None
    hours = await gold_reads.read_sales_by_hour(session, far, scope)
    assert hours.rows == () and hours.totals["orders"] is None
    assert (await gold_reads.read_product_pairs(session, far, scope)).rows == ()
    assert (await gold_reads.read_pack_prices(session, far, scope)).rows == ()
    assert await gold_reads.read_ads_by_hour(session, far, scope) is None


async def test_pairs_rank_by_orders_and_filter_by_product(session: Any, agent_shop: Any) -> None:
    got = await gold_reads.read_product_pairs(session, WIN, _scope(agent_shop))
    assert [(r["item_a"], r["item_b"], r["orders"]) for r in got.rows] == [
        ("p2", "p3", 9),
        ("p1", "p2", 5),
    ]
    assert got.rows[1]["gmv"] == Decimal(150)  # the two days summed
    one = await gold_reads.read_product_pairs(session, WIN, _scope(agent_shop, Level.product, "p3"))
    assert [(r["item_a"], r["item_b"]) for r in one.rows] == [("p2", "p3")]
    top1 = await gold_reads.read_product_pairs(session, WIN, _scope(agent_shop), top=1)
    assert len(top1.rows) == 1 and top1.rows[0]["orders"] == 9


async def test_hours_sum_channels_and_a_product_reads_its_own_rows(
    session: Any, agent_shop: Any
) -> None:
    got = await gold_reads.read_sales_by_hour(session, WIN, _scope(agent_shop))
    assert [(r["hour"], r["orders"], r["units"]) for r in got.rows] == [(8, 1, 1), (19, 6, 7)]
    assert got.rows[1]["gmv"] == Decimal(450)
    assert got.totals["channels"] == {"ttlk": 1, "other": 6, "unknown": 0}
    one = await gold_reads.read_sales_by_hour(session, WIN, _scope(agent_shop, Level.product, "p1"))
    assert [(r["hour"], r["orders"]) for r in one.rows] == [(19, 2)]


async def test_ads_by_hour_skips_a_day_with_only_hour_zero(session: Any, agent_shop: Any) -> None:
    ads = await gold_reads.read_ads_by_hour(session, WIN, _scope(agent_shop))
    assert ads is not None
    assert (ads["days"], ads["days_skipped"]) == (1, 1)
    by_hour = {h["hour"]: h for h in ads["hours"]}
    assert set(by_hour) == {19, 20}  # hour 00 of the skipped day is not read
    assert (by_hour[19]["orders"], by_hour[19]["gmv"], by_hour[19]["cost"]) == (2, 500, 50)
    assert by_hour[20]["orders"] is None and by_hour[20]["cost"] is None  # unknown, not 0


async def test_ads_by_hour_counts_one_order_type_per_shop_day(
    session: Any, agent_shop: Any
) -> None:
    """D715: a re-read after the seller switched `usePaidGmv` leaves a placed AND a paid row for
    one hour: the day's placed rows only, never both summed, and never a paid hour of a placed day
    (a day is one basis)."""
    session.add_all(
        [
            _ads_hour(
                agent_shop, DAYS[0], 19, order_type="paid", orders=Decimal(9), gmv=Decimal(900)
            ),
            # a paid-only hour on a day that has placed hours: left out, the bases never mix
            _ads_hour(agent_shop, DAYS[0], 21, order_type="paid", orders=Decimal(7)),
        ]
    )
    await session.flush()
    ads = await gold_reads.read_ads_by_hour(session, WIN, _scope(agent_shop))
    assert ads is not None
    by_hour = {h["hour"]: h for h in ads["hours"]}
    assert (by_hour[19]["orders"], by_hour[19]["gmv"], by_hour[19]["cost"]) == (2, 500, 50)
    assert 21 not in by_hour


async def test_ads_by_hour_skips_a_placed_hour_zero_day_even_beside_paid_hours(
    session: Any, agent_shop: Any
) -> None:
    """DAYS[1] holds a placed hour-00 row only (the fixture); paid hours beside it are not a
    fallback: the day stays skipped and counted."""
    session.add_all(
        [_ads_hour(agent_shop, DAYS[1], h, order_type="paid", orders=Decimal(1)) for h in (8, 9)]
    )
    await session.flush()
    ads = await gold_reads.read_ads_by_hour(session, WIN, _scope(agent_shop))
    assert ads is not None
    assert (ads["days"], ads["days_skipped"]) == (1, 1)
    assert {h["hour"] for h in ads["hours"]} == {19, 20}


async def test_pack_prices_leave_unknown_packs_out_of_the_price(
    session: Any, agent_shop: Any
) -> None:
    got = await gold_reads.read_pack_prices(session, WIN, _scope(agent_shop))
    top = got.rows[0]  # the largest GMV first
    assert (top["item_id"], top["variation_id"]) == ("p1", "v1")
    assert (top["units"], top["gmv"], top["pack_units"]) == (7, Decimal(1400), 18)
    assert top["pack_unknown_units"] == 1  # counted ...
    assert top["price_per_pack_unit"] == Decimal(400) / 18  # ... known GMV 100+300 over 18 units
    assert top["pack_count"] is None  # a day with no pack figure: not one pack for the row
    nothing = got.rows[1]
    assert (nothing["item_id"], nothing["pack_units"]) == ("p2", None)
    assert nothing["price_per_pack_unit"] is None  # no known pack: never priced, never 0


async def test_pack_products_total_counts_before_the_top_cut_and_last_day_is_the_tables(
    session: Any, agent_shop: Any
) -> None:
    all_rows = await gold_reads.read_pack_prices(session, WIN, _scope(agent_shop), top=None)
    cut = await gold_reads.read_pack_prices(session, WIN, _scope(agent_shop), top=1)
    assert len(cut.rows) == 1
    assert cut.totals["products"] == all_rows.totals["products"] == 2  # p1 and p2, not the cut 1
    # the newest day the table holds for the shop, whatever the window's start
    assert cut.last_day is not None and cut.last_day == all_rows.last_day
    far = DAYS[3] + timedelta(days=30)
    narrow = gold_reads.ReadWindow(far, far)
    later = await gold_reads.read_pack_prices(session, narrow, _scope(agent_shop))
    assert later.rows == () and later.last_day is None


async def test_tiktok_fields_the_platform_lacks_read_unknown(session: Any) -> None:
    """E19: a TikTok shop's channel is `unknown` (never ttlk / other, never 0), and a TikTok
    variation with no pack word is a single (pack 1, D700), so it is priced."""
    business = Business(name="b2")
    session.add(business)
    await session.flush()
    _, tt = await make_tenant(session, platform="tiktok", business_id=business.id)
    d = DAYS[0]
    session.add_all(
        [
            BasketMixDaily(**_common(tt, d), basket_key="t1:v×1", channel="unknown", orders=4,
                           units=4, pack_units=4, gmv=Decimal(40), products=1),
            _hour(tt, d, 10, channel="unknown", orders=4, units=4, gmv=Decimal(40)),
            _pack(tt, d, "t1", "v", units=4, gmv=Decimal(40), pack_units=4, pack_count=1,
                  pack_source="single"),
        ]
    )  # fmt: skip
    await session.flush()
    scope = ReadScope(tt.id, Platform.tiktok, tt.business_id)
    win = ReadWindow(d, d)
    baskets = await gold_reads.read_basket_mix(session, win, scope)
    assert baskets.totals["channels"] == {"ttlk": 0, "other": 0, "unknown": 4}
    assert baskets.scope.platform is Platform.tiktok
    hours = await gold_reads.read_sales_by_hour(session, win, scope)
    assert hours.totals["channels"]["unknown"] == 4
    assert await gold_reads.read_ads_by_hour(session, win, scope) is None  # no TikTok ads by hour
    packs = await gold_reads.read_pack_prices(session, win, scope)
    assert packs.rows[0]["price_per_pack_unit"] == Decimal(10)


async def test_another_shops_rows_are_never_read(session: Any, agent_shop: Any) -> None:
    other_business = Business(name="b3")
    session.add(other_business)
    await session.flush()
    _, other = await make_tenant(session, platform="shopee", business_id=other_business.id)
    session.add(_band(other, DAYS[0], 50_000, orders=99))
    await session.flush()
    got = await gold_reads.read_order_value_bands(session, WIN, _scope(agent_shop))
    assert got.totals["orders"] == 8  # not 107


@pytest.mark.parametrize("kind", gold_reads.AGENT_KINDS)
async def test_one_query_per_table_read(session: Any, agent_shop: Any, kind: str) -> None:
    """G-SPEED: a read is one statement per table (the hour read of a Shopee shop is two tables:
    its lines and Shopee's ads by hour)."""
    from tests.support.sql_counter import SqlCounter

    counter = SqlCounter.attach(session.bind)
    try:
        with counter.measure() as seen:
            await gold_reads.read_agent(session, kind, WIN, _scope(agent_shop))
    finally:
        counter.detach()
    assert seen.statements == (2 if kind == gold_reads.SALES_BY_HOUR else 1), seen.describe()


async def test_a_product_hour_read_has_no_ads_part(session: Any, agent_shop: Any) -> None:
    got = await gold_reads.read_agent(
        session, gold_reads.SALES_BY_HOUR, WIN, _scope(agent_shop, Level.product, "p1")
    )
    assert got.ads is None and [r["hour"] for r in got.rows] == [19]
    shop = await gold_reads.read_agent(session, gold_reads.SALES_BY_HOUR, WIN, _scope(agent_shop))
    assert shop.ads is not None and shop.ads["days"] == 1


async def test_an_unknown_kind_is_refused(session: Any, agent_shop: Any) -> None:
    with pytest.raises(KeyError) as excinfo:
        await gold_reads.read_agent(session, "sql_query", WIN, _scope(agent_shop))
    assert excinfo.value.args == ("sql_query",)
