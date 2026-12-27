"""D490 (option A): a TikTok shop's headline GMV / đơn / AOV on every day are Juli's paid order
lines (a paid-then-cancelled order kept on its placed day, refunds and never-paid orders out);
the analytics day no longer overrides them. A synthetic TikTok shop, no client data."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily
from juli_backend.services.shopee_analytics import materialize, tiktok_days
from tests.support.builders import make_shop, make_user
from tests.unit.test_w3_t1_tiktok_layer4 import (
    _line,
    _shop_grain,
)


@pytest.fixture(autouse=True)
def _own_platform_reads(monkeypatch):
    """Every TikTok shop here reads its own rows (same stand-in as the layer-4 tests)."""
    from juli_backend.repositories import shopee_analytics as repo

    monkeypatch.setattr(repo, "PLATFORM_SHOPEE", "tiktok")


DAY = date(2026, 11, 10)
DAY2 = DAY + timedelta(days=1)


def _never_paid(line):
    line.paid_at = None
    return line


def _zero_qty(line):
    line.qty = 0
    return line


async def _seed(session):
    shop = await make_shop(session, await make_user(session), platform="tiktok")
    sid = shop.id
    session.add_all(
        [
            _line(sid, 1, DAY, "p1", deal=100_000),  # paid, delivered
            _line(sid, 2, DAY, "p1", status="cancelled", deal=200_000),  # paid-then-cancelled
            _never_paid(_line(sid, 3, DAY, "p1", status="cancelled", deal=400_000)),
            _line(sid, 4, DAY, "p1", status="returned", deal=800_000),  # refund: out
            _zero_qty(_line(sid, 5, DAY, "p1", deal=1_600_000)),  # qty 0: out
            _line(sid, 6, DAY2, "p1", status="cancelled", deal=50_000),  # a day without analytics
        ]
    )
    # the analytics day says something else entirely and must no longer override the headline
    await _shop_grain(session, sid, DAY, gmv=9_000_000, orders=40, items=45)
    await session.flush()
    return shop


async def _days(session, shop_id):
    rows = (
        await session.execute(
            select(ShopeeShopMetricsDaily).where(ShopeeShopMetricsDaily.shop_id == shop_id)
        )
    ).scalars()
    return {r.day: r for r in rows}


async def test_per_day_golden_headline_is_the_paid_order_lines(session):
    shop = await _seed(session)
    await materialize.backfill_shop(session, shop.id)
    days = await _days(session, shop.id)
    d = days[DAY]
    # paid + paid-then-cancelled only: 100k + 200k, 2 đơn; never-paid, refund, qty 0 are out
    assert (d.gmv, d.orders) == (Decimal(300_000), 2)
    assert d.aov == Decimal(150_000)
    # traffic-side analytics fields still come from the analytics day, the headline tags do not
    assert d.units == 45
    assert d.complete
    assert d.sources["gmv"] != tiktok_days.ROW_SOURCE
    assert d.sources["orders"] != tiktok_days.ROW_SOURCE
    # a day without analytics: the same rule, the paid-then-cancelled order on its placed day
    assert (days[DAY2].gmv, days[DAY2].orders) == (Decimal(50_000), 1)


async def test_the_headline_equals_the_shopee_order_line_rule(session):
    """One function for both platforms: the day's headline is ``gmv_window``'s paid-line rule."""
    shop = await _seed(session)
    await materialize.backfill_shop(session, shop.id)
    days = await _days(session, shop.id)
    assert days[DAY].gmv + days[DAY2].gmv == Decimal(350_000)
    assert days[DAY].orders + days[DAY2].orders == 3


async def test_the_shop_sources_still_add_up_to_the_headline(session):
    from juli_backend.models.shopee_metrics import ShopeeSourceMetricsDaily

    shop = await _seed(session)
    await materialize.backfill_shop(session, shop.id)
    rows = (
        await session.execute(
            select(ShopeeSourceMetricsDaily).where(
                ShopeeSourceMetricsDaily.shop_id == shop.id,
                ShopeeSourceMetricsDaily.day == DAY,
                ShopeeSourceMetricsDaily.item_id.is_(None),
                ShopeeSourceMetricsDaily.source != tiktok_days.SHOP_TAB_SOURCE,
            )
        )
    ).scalars()
    rows = list(rows)
    assert sum(r.gmv for r in rows) == Decimal(300_000)
    assert sum(r.orders for r in rows) == 2


def test_the_rows_version_is_bumped_so_stored_tiktok_days_rebuild():
    assert (
        materialize.ROWS_VERSION == 24
    )  # D747 gate line figures (§6.7: 23, ETL-B8: 22, G3: 21, D490: 20)
    assert materialize._is_outdated({materialize.ROWS_VERSION_KEY: 20}, "none")
    assert materialize._is_outdated({materialize.ROWS_VERSION_KEY: 21}, "none")  # ETL-B8, D663
    assert materialize._is_outdated({materialize.ROWS_VERSION_KEY: 22}, "none")  # §6.7 channels
    assert materialize._is_outdated({materialize.ROWS_VERSION_KEY: 23}, "none")  # D747 gate keys
    assert not materialize._is_outdated({materialize.ROWS_VERSION_KEY: 24}, "none")


async def test_a_day_stored_at_the_old_version_is_rebuilt_to_the_new_headline(session):
    shop = await _seed(session)
    sid = shop.id
    await materialize.backfill_shop(session, sid)
    row = (await _days(session, sid))[DAY]
    # a stored day from before D490: analytics headline, old version
    row.gmv, row.orders = Decimal(9_000_000), 40
    row.detail = {**row.detail, materialize.ROWS_VERSION_KEY: 19}
    await session.flush()
    assert await materialize.outdated_days(session, sid) == [DAY]
    await materialize.rebuild_outdated(session, sid)
    session.expire_all()
    fixed = (await _days(session, sid))[DAY]
    assert (fixed.gmv, fixed.orders) == (Decimal(300_000), 2)
    assert fixed.detail[materialize.ROWS_VERSION_KEY] == materialize.ROWS_VERSION


@pytest.mark.parametrize("name", ["gmv", "orders"])
async def test_the_analytics_day_never_sets_the_headline(session, name):
    """The analytics day says 9,000,000 / 40; the stored headline must be neither (fails on the
    pre-D490 overlay, which wrote the analytics figures)."""
    shop = await _seed(session)
    await materialize.backfill_shop(session, shop.id)
    d = (await _days(session, shop.id))[DAY]
    assert getattr(d, name) not in (Decimal(9_000_000), 40)
    assert d.sources[name] != tiktok_days.ROW_SOURCE


async def test_the_residual_product_row_is_never_negative(session):
    """N1: the products' analytics GMV (900k on D1) add up to more than the order-line headline
    (270k): the residual is clamped to 0, the real product rows keep their analytics GMV, and no
    source row is negative."""
    from juli_backend.models.shopee_metrics import (
        RESIDUAL_ITEM,
        ShopeeProductMetricsDaily,
        ShopeeSourceMetricsDaily,
    )
    from tests.unit.test_w3_t1_tiktok_layer4 import D1, seed_tiktok_shop

    shop = await seed_tiktok_shop(session)
    await materialize.backfill_shop(session, shop.id)
    prods = (
        await session.execute(
            select(ShopeeProductMetricsDaily).where(
                ShopeeProductMetricsDaily.shop_id == shop.id, ShopeeProductMetricsDaily.day == D1
            )
        )
    ).scalars()
    prods = list(prods)
    real = [p for p in prods if p.item_id != RESIDUAL_ITEM]
    assert sum(p.gmv for p in real) > Decimal(270_000)
    assert next(p for p in prods if p.item_id == RESIDUAL_ITEM).gmv == Decimal(0)
    assert all(p.gmv > 0 for p in real)
    srcs = (
        await session.execute(
            select(ShopeeSourceMetricsDaily).where(
                ShopeeSourceMetricsDaily.shop_id == shop.id, ShopeeSourceMetricsDaily.day == D1
            )
        )
    ).scalars()
    assert all(r.gmv >= 0 and r.orders >= 0 for r in srcs)


async def _span_seed(session):
    """Lines on DAY and DAY+3 (the order sync's span is DAY..DAY+3); analytics on DAY+1 (inside
    the span, no line: a stated 0) and on DAY+6 (after the last line: not covered, unknown)."""
    shop = await make_shop(session, await make_user(session), platform="tiktok")
    sid = shop.id
    session.add_all(
        [_line(sid, 1, DAY, "p1", deal=100_000), _line(sid, 2, DAY + timedelta(days=3), "p1")]
    )
    await _shop_grain(session, sid, DAY + timedelta(days=1), gmv=7_000_000, orders=30, items=33)
    await _shop_grain(session, sid, DAY + timedelta(days=6), gmv=8_000_000, orders=35, items=38)
    await session.flush()
    return shop


async def test_a_covered_day_with_no_paid_line_is_a_stated_zero(session):
    """Shopee's rule: inside the order sync's span a day without a line is 0, whatever the
    analytics say."""
    shop = await _span_seed(session)
    await materialize.rebuild_days(session, shop.id, [DAY + timedelta(days=1)])
    d = (await _days(session, shop.id))[DAY + timedelta(days=1)]
    assert (d.gmv, d.orders) == (Decimal(0), 0)
    assert d.units == 33  # the traffic-side analytics fields are unchanged


async def test_an_analytics_day_outside_the_order_span_is_unknown_not_zero(session):
    """Analytics being active does not make a day covered: no line and past the span = unknown
    (NULL), never 0 and never the analytics figure; and a window with such a day has no total."""
    from juli_backend.services.metrics.gmv_window import DayFigure, gmv_window

    shop = await _span_seed(session)
    late = DAY + timedelta(days=6)
    await materialize.rebuild_days(session, shop.id, [late])
    d = (await _days(session, shop.id))[late]
    assert d.gmv is None and d.orders is None
    assert d.units == 38
    window = gmv_window([DAY, late], {}, {DAY: DayFigure(Decimal(100_000), Decimal(1))}, [DAY])
    assert window.gmv is None and window.missing_days == (late,)
