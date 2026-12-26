"""w4-r4 t1: the two gold day readers decision code reads through (ETL-R4, D667).

``stored.load_gold_days`` gives a shop's gold days one by one (shop row, and product rows) for the
cards / measurement / diagnosis readers; ``stored.window_gmv`` gives the registry's window GMV
ending on ``facts.anchor.last_complete_day`` for the Ops summary. Rows come from the real
materializer (``seed_shopee_shop`` runs ``materialize.backfill_shop``). SQLite, synthetic shops.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select

from juli_backend.models.shopee_metrics import (
    RESIDUAL_ITEM,
    ShopeeProductMetricsDaily,
    ShopeeShopMetricsDaily,
)
from juli_backend.services.shopee_analytics import stored
from tests.support.builders import make_shop, make_user
from tests.support.shopee_analytics import CUR_END, CUR_START, seed_shopee_shop


async def _rows(session, model, shop_id):
    return list(
        (await session.execute(select(model).where(model.shop_id == shop_id))).scalars().all()
    )


async def test_gold_days_are_the_stored_rows_with_order_data(session):
    seeded = await seed_shopee_shop(session)
    sid = seeded.shop_id
    got = await stored.load_gold_days(session, sid, CUR_START, CUR_END)
    shop_rows = [
        r
        for r in await _rows(session, ShopeeShopMetricsDaily, sid)
        if CUR_START <= r.day <= CUR_END and r.orders is not None
    ]
    assert got.data_days == frozenset(r.day for r in shop_rows)
    assert len(got.data_days) == 7
    for r in shop_rows:
        day = got.shop[r.day]
        assert (day.gmv, day.orders, day.line_gmv) == (r.gmv, r.orders, r.line_gmv)
        assert day.buyer_paid_known == r.buyer_paid_known
        assert day.profit == stored.known_profit(r)
        assert day.no_costed_order is stored.no_costed_order(r)
    prows = [
        p
        for p in await _rows(session, ShopeeProductMetricsDaily, sid)
        if CUR_START <= p.day <= CUR_END and p.item_id != RESIDUAL_ITEM
    ]
    assert prows
    for p in prows:
        d = got.products[p.item_id][p.day]
        assert (d.gmv, d.orders, d.units) == (p.gmv, p.orders, p.units)
        assert (d.line_gmv, d.line_orders, d.profit) == (p.line_gmv, p.line_orders, p.profit)
    assert RESIDUAL_ITEM not in got.products


async def test_gold_days_filter_one_product_or_none(session):
    seeded = await seed_shopee_shop(session)
    one = await stored.load_gold_days(session, seeded.shop_id, CUR_START, CUR_END, item_id="1001")
    assert set(one.products) == {"1001"}
    none = await stored.load_gold_days(session, seeded.shop_id, CUR_START, CUR_END, products=False)
    assert none.products == {} and len(none.data_days) == 7


async def test_a_day_without_order_data_is_no_gold_day(session):
    owner = await make_user(session)
    shop = await make_shop(session, owner, platform="shopee", shop_name="Synthetic gold shop")
    day = date(2026, 12, 1)
    session.add_all(
        [
            ShopeeShopMetricsDaily(
                shop_id=shop.id, day=day, order_type="confirmed", gmv=None, orders=None
            ),
            ShopeeProductMetricsDaily(
                shop_id=shop.id,
                day=day,
                order_type="confirmed",
                item_id="9",
                gmv=Decimal(5),
                orders=1,
                units=1,
                line_gmv=Decimal(5),
                line_orders=1,
                source="order_lines",
            ),
        ]
    )
    await session.flush()
    got = await stored.load_gold_days(session, shop.id, day, day)
    assert got.data_days == frozenset() and got.products == {}


async def test_window_gmv_ends_on_the_last_complete_day(session):
    owner = await make_user(session)
    shop = await make_shop(session, owner, platform="shopee", shop_name="Synthetic gold shop")
    end = date(2026, 12, 15)

    def row(day, gmv, *, orders=1, complete=True):
        return ShopeeShopMetricsDaily(
            shop_id=shop.id,
            day=day,
            order_type="confirmed",
            gmv=None if gmv is None else Decimal(gmv),
            orders=orders,
            complete=complete,
        )

    session.add_all(
        [
            row(end - timedelta(days=30), 999_000),
            row(end - timedelta(days=29), 100_000),
            row(end - timedelta(days=20), 200_000, complete=False),
            row(end - timedelta(days=10), None, orders=None),
            row(end, 300_000),
            row(end + timedelta(days=1), 50_000, complete=False),
        ]
    )
    await session.flush()
    assert await stored.window_gmv(session, shop.id, 30) == (end, Decimal(600_000))


async def test_window_gmv_skips_a_day_without_an_order_count_even_with_gmv(session):
    """A shop row with GMV but no order count is no day of the window (``sum_days``)."""
    owner = await make_user(session)
    shop = await make_shop(session, owner, platform="shopee", shop_name="Synthetic gold shop")
    end = date(2026, 12, 15)
    session.add_all(
        [
            ShopeeShopMetricsDaily(
                shop_id=shop.id,
                day=day,
                order_type="confirmed",
                gmv=Decimal(gmv),
                orders=orders,
                complete=True,
            )
            for day, gmv, orders in (
                (end - timedelta(days=5), 777_000, None),
                (end, 300_000, 2),
            )
        ]
    )
    await session.flush()
    assert await stored.window_gmv(session, shop.id, 30) == (end, Decimal(300_000))


async def test_window_gmv_without_a_complete_day_is_unknown(session):
    owner = await make_user(session)
    shop = await make_shop(session, owner, platform="shopee", shop_name="Synthetic gold shop")
    session.add(
        ShopeeShopMetricsDaily(
            shop_id=shop.id,
            day=date(2026, 12, 15),
            order_type="confirmed",
            gmv=Decimal(1),
            orders=1,
            complete=False,
        )
    )
    await session.flush()
    assert await stored.window_gmv(session, shop.id, 30) == (None, None)
