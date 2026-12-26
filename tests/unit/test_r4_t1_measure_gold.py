"""w4-r4 t1 step 1: the card measurement's product GMV / đơn come from gold (ETL-R4, D672).

``measure.load_item_days`` read the order lines itself (paid, not a refund, ``deal_price x qty``).
It now reads the gold product rows' kept paid lines (``line_gmv`` / ``line_orders``) through
``stored.load_gold_days``:

- pin: on days with no paid-then-cancelled line the figures are the ones the order lines gave;
- D672 move: a paid-then-cancelled line is no product sale (owner #99), so its GMV and đơn leave;
- a day without a built gold row is left out of the GMV / đơn series, never a 0.

Gold rows come from the real materializer (``seed_shopee_shop``). Synthetic shop, SQLite.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from juli_backend.services.shopee_recommendations.measure import load_item_days, series_of
from tests.support.shopee_analytics import CUR_END, CUR_START, _line, seed_shopee_shop

D0, D1, D2, D3, D4 = (CUR_START + timedelta(days=i) for i in range(5))


def _sales(days, item, day):
    agg = days.get(item, {}).get(day)
    return None if agg is None else (agg.orders, agg.gmv)


async def test_pin_product_gmv_and_orders_on_days_without_a_cancelled_line(session):
    seeded = await seed_shopee_shop(session)
    days = await load_item_days(session, seeded.shop_id, D0, D3)
    got = {
        (item, day): _sales(days, item, day)
        for item in ("1001", "1002", "1003")
        for day in (D0, D1, D2, D3)
        if _sales(days, item, day) not in (None, (0, 0))
    }
    assert got == {
        ("1001", D0): (1, pytest.approx(180_000)),
        ("1002", D0): (1, pytest.approx(54_000)),
        ("1001", D1): (1, pytest.approx(100_000)),
        ("1003", D1): (1, pytest.approx(45_000)),
        ("1002", D2): (1, pytest.approx(54_000)),
        ("1001", D2): (1, pytest.approx(90_000)),
        ("1001", D3): (1, pytest.approx(255_000)),
        ("1003", D3): (1, pytest.approx(45_000)),
    }


async def test_d672_a_paid_then_cancelled_line_is_no_product_sale(session):
    seeded = await seed_shopee_shop(session)
    days = await load_item_days(session, seeded.shop_id, D4, D4)
    assert D4 in days.order_days  # a gold day: the lower value is the kept lines, not a gap
    # the fixture's day-5 N1 line is paid then cancelled (54 000 đ, 1 đơn): the order lines
    # counted it, the gold product row's kept lines do not; the unpaid G1 line never counted
    assert _sales(days, "1002", D4) in (None, (0, 0))
    assert _sales(days, "1001", D4) in (None, (0, 0))


async def test_a_day_without_a_gold_row_is_left_out_not_zero(session):
    seeded = await seed_shopee_shop(session)
    late = CUR_END + timedelta(days=1)
    session.add(_line(seeded.shop_id, 77, late, "G1", deal=90_000))  # no rebuild: no gold row
    await session.flush()
    days = await load_item_days(session, seeded.shop_id, CUR_END, late)
    assert late not in days.get("1001", {})
    assert days.order_days == frozenset({CUR_END})
    gmv = series_of(days.get("1001", {}), "gmv", CUR_END, late, order_days=days.order_days)
    assert late not in gmv and CUR_END in gmv
    # without the gold days a count series still reads a missing day as 0 (traffic metrics)
    assert series_of({}, "views", late, late) == {late: 0.0}
