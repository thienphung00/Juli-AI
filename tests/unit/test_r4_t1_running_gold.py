"""w4-r4 t1 step 2: the running Thực tế reads gold through ``stored.load_gold_days`` (ETL-R4).

Pin: today's figures on the synthetic shop (rows from the real materializer) stay the same --
the stored product profit after its ad cost, a day with orders but no costed line has no
profit (shop and product), the product's doanh thu thực is its line GMV x the shop day's ratio,
a data day with no product row is a day of 0 sales. Invented numbers, SQLite.
"""

from __future__ import annotations

from datetime import date

import pytest

from juli_backend.services.shopee_recommendations import running
from juli_backend.services.shopee_recommendations.running import Day
from tests.support.shopee_analytics import CUR_END, CUR_START, PREV_START, seed_shopee_shop

pytestmark = pytest.mark.usefixtures("ungated_profit")


async def test_pin_the_product_days(session):
    seeded = await seed_shopee_shop(session, rules=True)
    days, data = await running.load_days(session, seeded.shop_id, "1001", PREV_START, CUR_END)
    assert len(data) == 14 and set(days) == set(data)
    assert days[date(2026, 9, 24)] == Day(275_000.0, 5.0, 45_100.0, 95_000.0)
    assert days[date(2026, 9, 25)] == Day(0.0, 0.0, 0.0, 0.0)  # no row: no sale
    assert days[date(2026, 10, 1)].gmv == 211_538.0
    assert days[date(2026, 10, 1)].orders == 3.0
    assert days[date(2026, 10, 1)].profit == pytest.approx(89_528.57)
    assert days[date(2026, 10, 1)].net == pytest.approx(178_461.538, abs=0.01)
    assert days[date(2026, 10, 5)] == Day(0.0, 0.0, None, None)  # no costed order that day


async def test_pin_the_shop_days(session):
    seeded = await seed_shopee_shop(session, rules=True)
    days, data = await running.load_days(session, seeded.shop_id, None, PREV_START, CUR_END)
    assert len(data) == 14
    assert days[date(2026, 9, 24)] == Day(275_000.0, 5.0, 15_100.0, 95_000.0)
    assert days[date(2026, 9, 25)] == Day(275_000.0, 5.0, None, 0.0)
    assert days[date(2026, 10, 4)] == Day(275_000.0, 5.0, 116_533.0, 300_000.0)


async def test_pin_the_running_thuc_te(session):
    seeded = await seed_shopee_shop(session, rules=True)
    sid = seeded.shop_id
    product = await running.actual_for(session, sid, product_id="1001", start=CUR_START, n=7)
    assert product is not None
    m = product["metrics"]
    assert (m["gmv"]["thuc_te"], m["gmv"]["hien_tai"]) == (1_162_026.0, 825_000.0)
    assert (m["orders"]["thuc_te"], m["orders"]["hien_tai"]) == (18.0, 15.0)
    assert (m["aov"]["thuc_te"], m["aov"]["hien_tai"]) == (64_557.0, 55_000.0)
    assert (m["profit"]["thuc_te"], m["profit"]["hien_tai"]) == (None, 135_300.0)
    assert (m["margin_pct"]["thuc_te"], m["margin_pct"]["hien_tai"]) == (None, 47.5)
    shop = await running.actual_for(session, sid, product_id=None, start=CUR_START, n=7)
    assert shop is not None
    s = shop["metrics"]
    assert (s["gmv"]["thuc_te"], s["orders"]["thuc_te"]) == (1_925_000.0, 35.0)
    assert s["profit"]["thuc_te"] is None and s["margin_pct"]["hien_tai"] is None


def test_running_has_no_latest_day_query_of_its_own():
    """The inline ``max(day)`` had no caller: the window end is ``facts.anchor``'s (R1.F5)."""
    assert [name for name in vars(running) if name == "data_through"] == []


async def test_a_no_costed_shop_day_hides_a_stored_product_profit(session):
    """The product view's own guard: a product row that carries a profit (e.g. -ad cost) on a shop
    day with orders but no costed line is still no profit for the measure."""
    from sqlalchemy import update

    from juli_backend.models.shopee_metrics import ShopeeProductMetricsDaily as P

    seeded = await seed_shopee_shop(session, rules=True)
    day = date(2026, 10, 5)  # the seeded shop day with orders and no costed order
    await session.execute(
        update(P)
        .where(P.shop_id == seeded.shop_id, P.item_id == "1001", P.day == day)
        .values(profit=-12_000)
    )
    await session.flush()
    days, _ = await running.load_days(session, seeded.shop_id, "1001", PREV_START, CUR_END)
    assert days[day].profit is None and days[day].net is None
