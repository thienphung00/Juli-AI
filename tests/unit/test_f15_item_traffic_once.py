"""F15: product traffic is counted once per product and day.

The Connector reads the same per-product day traffic through two datasets
(``item_traffic_sources`` and ``item_by_source``); a product-day read by both was added twice
(views, clicks AND orders / GMV) on the product page, the product flows and the card
measurement days. Once per product-day now, ``item_traffic_sources`` first. Invented numbers.
"""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from juli_backend.models.shopee_metrics import ShopeeSourceMetricsDaily
from juli_backend.services.shopee_analytics import loaders, materialize
from juli_backend.services.shopee_analytics.windows import Window
from juli_backend.services.shopee_profit.flows import FlowSource
from juli_backend.services.shopee_recommendations.measure import load_item_days
from tests.support.builders import make_shop, make_user
from tests.support.shopee_analytics import _daily

BOTH, ONLY_OLD = date(2026, 11, 20), date(2026, 11, 21)
ITEM = "8001"


def _item_rows(shop_id, day, dataset, *, card, affiliate):
    views, clicks, orders, gmv = card
    a_views, a_clicks, a_orders, a_gmv = affiliate
    return [
        _daily(
            shop_id, day, "product_card", "all", dataset=dataset, item_id=ITEM,
            impressions=views, clicks=clicks, orders=orders, gmv=gmv,
        ),
        _daily(
            shop_id, day, "affiliate", "all", dataset=dataset, item_id=ITEM,
            impressions=a_views, clicks=a_clicks, orders=a_orders, gmv=a_gmv,
        ),
    ]  # fmt: skip


@pytest.fixture
async def shop_id(session):
    user = await make_user(session)
    shop = await make_shop(session, user, platform="shopee", shop_name="Synthetic F15 Shop")
    card, aff = (100, 10, 2, 200_000), (40, 4, 1, 90_000)
    rows = [
        # the shop's Doanh số of the day (a stored day needs the shop total)
        _daily(shop.id, BOTH, "total", "all", orders=3, gmv=290_000, dataset="shop_overview"),
        *_item_rows(shop.id, BOTH, "item_traffic_sources", card=card, affiliate=aff),
        *_item_rows(shop.id, BOTH, "item_by_source", card=card, affiliate=aff),
        # a day only the older reader covered still counts (from item_by_source)
        *_item_rows(
            shop.id, ONLY_OLD, "item_by_source", card=(50, 5, 1, 100_000), affiliate=(0, 0, 0, 0)
        ),
    ]
    session.add_all(rows)
    await session.flush()
    return shop.id


async def test_the_product_page_days_count_a_product_day_once(session, shop_id):
    days, source = await loaders.load_product_daily(session, shop_id, ITEM, Window(BOTH, ONLY_OLD))
    assert source == "item_traffic_sources"
    got = {d.day: (d.views, d.clicks, d.orders, d.gmv) for d in days}
    assert got == {BOTH: (140, 14, 3, 290_000), ONLY_OLD: (50, 5, 1, 100_000)}


async def test_the_product_flows_count_a_product_day_once(session, shop_id):
    pf = await loaders.load_product_flows(session, shop_id, Window(BOTH, ONLY_OLD))
    by_source = {
        r.source: (r.views, r.clicks, r.orders, r.gmv) for r in pf.rows if r.product_id == ITEM
    }
    assert by_source[FlowSource.THE_SAN_PHAM_TOTAL] == (150, 15, 3, 300_000)
    assert by_source[FlowSource.LIEN_KET] == (40, 4, 1, 90_000)


async def test_the_card_measurement_days_count_a_product_day_once(session, shop_id):
    days = await load_item_days(session, shop_id, BOTH, ONLY_OLD)
    assert (days[ITEM][BOTH].views, days[ITEM][BOTH].clicks) == (140, 14)
    assert (days[ITEM][ONLY_OLD].views, days[ITEM][ONLY_OLD].clicks) == (50, 5)


async def test_the_stored_source_rows_count_a_product_day_once(session, shop_id):
    await materialize.rebuild_days(session, shop_id, [BOTH])
    await session.flush()
    rows = (
        await session.execute(
            select(ShopeeSourceMetricsDaily).where(
                ShopeeSourceMetricsDaily.shop_id == shop_id,
                ShopeeSourceMetricsDaily.item_id == ITEM,
                ShopeeSourceMetricsDaily.day == BOTH,
            )
        )
    ).scalars()
    rows = list(rows)
    assert rows, "the day's product source rows are written"
    assert sum(r.clicks or 0 for r in rows) == 14
    assert sum(r.views or 0 for r in rows) == 140


def test_stored_days_built_before_f15_are_rebuilt_automatically():
    assert materialize.ROWS_VERSION == 9
    assert materialize._is_outdated({materialize.ROWS_VERSION_KEY: 8}, "none")
    assert not materialize._is_outdated({materialize.ROWS_VERSION_KEY: 9}, "none")


# -- latent cases: the "already read" key carries the stream and segment -----------------------

LATENT_DAY = date(2026, 11, 22)


def test_a_stream_only_the_second_reader_has_is_kept_on_an_overlap_day():
    first, second = "item_traffic_sources", "item_by_source"
    shop = "s"
    rows = [
        _daily(shop, LATENT_DAY, "product_card", "all", dataset=first, item_id=ITEM, clicks=1),
        _daily(shop, LATENT_DAY, "product_card", "all", dataset=second, item_id=ITEM, clicks=1),
        _daily(shop, LATENT_DAY, "affiliate", "all", dataset=second, item_id=ITEM, clicks=4),
    ]
    kept = loaders.once_per_product_day(rows)
    assert [(r.dataset, r.stream) for r in sorted(kept, key=lambda r: r.dataset)] == [
        (second, "affiliate"),
        (first, "product_card"),
    ]


def test_a_product_day_with_only_child_rows_first_keeps_the_second_readers_all_row():
    first, second = "item_traffic_sources", "item_by_source"
    shop = "s"
    rows = [
        _daily(shop, LATENT_DAY, "product_card", "trang_shop", dataset=first, item_id=ITEM),
        _daily(shop, LATENT_DAY, "product_card", "all", dataset=second, item_id=ITEM, clicks=7),
    ]
    kept = loaders.once_per_product_day(rows)
    assert [(r.dataset, r.segment) for r in sorted(kept, key=lambda r: r.dataset)] == [
        (second, "all"),
        (first, "trang_shop"),
    ]
