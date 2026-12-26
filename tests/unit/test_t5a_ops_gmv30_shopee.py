"""t5a item 2: Ops Tổng quan "GMV 30 ngày" of a Shopee shop is its window GMV from gold.

The window ends on the newest COMPLETE confirmed day (``facts.anchor.last_complete_day``) and is
the registry's stored-rows sum (``load_stored`` -> ``metrics.window_sum``) over the 30 days ending
there: a day without order data is no day of the window, a partial newest day lies past the
anchor, an incomplete day inside the window is summed like the seller's Tổng quan sums it.
SQLite, synthetic shops only.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import event
from sqlalchemy.engine import Engine

from juli_backend.core.windows import Window
from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily
from juli_backend.services.ops import overview
from juli_backend.services.shopee_analytics.stored import load_stored
from tests.support.builders import make_shop, make_user

AT = datetime(2026, 12, 17, 6, 0, tzinfo=UTC)
END = date(2026, 12, 15)


async def _shop(session):
    owner = await make_user(session, email=f"s-{uuid.uuid4().hex[:6]}@example.com")
    return await make_shop(
        session, owner, shop_name="Synthetic Shopee shop", platform="shopee", tiktok_shop_id=None
    )


def _day(shop_id, day, gmv, *, orders=1, complete=True):
    return ShopeeShopMetricsDaily(
        shop_id=shop_id,
        day=day,
        order_type="confirmed",
        gmv=None if gmv is None else Decimal(gmv),
        orders=orders,
        complete=complete,
    )


async def _seed(session, shop_id):
    rows = [
        _day(shop_id, END - timedelta(days=30), 999_000),  # before the window
        _day(shop_id, END - timedelta(days=29), 100_000),  # first day of the window
        _day(shop_id, END - timedelta(days=20), 200_000, complete=False),  # incomplete, in window
        _day(shop_id, END - timedelta(days=10), None, orders=None),  # no order data: no day
        # END - 5 .. END - 4: a gap, no row at all
        _day(shop_id, END, 300_000),  # the anchor: newest complete day
        _day(shop_id, END + timedelta(days=1), 50_000, complete=False),  # partial newest day
    ]
    session.add_all(rows)
    await session.flush()


async def test_the_ops_gmv_30d_of_a_shopee_shop_is_the_registry_window_gmv(session):
    shop = await _shop(session)
    await _seed(session, shop.id)
    stored = await load_stored(session, shop.id, Window(END - timedelta(days=29), END))
    assert stored is not None
    registry = stored.components["gmv"]  # metrics.window_sum.sum_days over the same days
    assert registry == Decimal(600_000)
    row = await overview._computed_row(session, shop.id, overview._naive_utc(AT))
    assert row.gmv_30d == float(registry)


async def test_a_shopee_shop_without_a_complete_day_keeps_the_dash(session):
    shop = await _shop(session)
    session.add(_day(shop.id, END, 300_000, complete=False))
    await session.flush()
    row = await overview._computed_row(session, shop.id, overview._naive_utc(AT))
    assert row.gmv_30d is None


def _gold_statements(seen: list[str]) -> list[str]:
    return [q for q in seen if "shop_metrics_daily" in q]


async def _statements(session, shop_id) -> list[str]:
    seen: list[str] = []

    def count(_conn, _cursor, statement, *_rest):
        seen.append(statement)

    event.listen(Engine, "before_cursor_execute", count)
    try:
        await overview._computed_row(session, shop_id, overview._naive_utc(AT))
    finally:
        event.remove(Engine, "before_cursor_execute", count)
    return seen


async def test_the_gold_read_goes_through_the_engine_reader(session):
    """w4-r4 (ETL-R4): Ops names no gold column; ``stored.window_gmv`` reads the anchor
    (``facts.anchor.last_complete_day``) and the window's rows: two statements of their own, none
    inside the shop's fused statement (G-SPEED: was one scalar subquery inside it)."""
    shop = await _shop(session)
    await _seed(session, shop.id)
    seen = await _statements(session, shop.id)
    gold = _gold_statements(seen)
    assert len(gold) == 2
    assert not any("tiktok_sync_state" in q for q in gold)


async def test_a_tiktok_shop_reads_no_gold_day(session):
    owner = await make_user(session, email=f"t-{uuid.uuid4().hex[:6]}@example.com")
    shop = await make_shop(session, owner, shop_name="Synthetic TikTok shop", platform="tiktok")
    session.add(_day(shop.id, END, 123))
    await session.flush()
    assert _gold_statements(await _statements(session, shop.id)) == []


async def test_a_tiktok_shop_with_a_gold_day_keeps_the_diagnosis_report_gmv(session):
    """``shop_metrics_daily`` holds TikTok shops too: the gold read is for Shopee shops only."""
    from juli_backend.models.shop_diagnosis import ShopDiagnosisReport

    owner = await make_user(session, email=f"t-{uuid.uuid4().hex[:6]}@example.com")
    shop = await make_shop(session, owner, shop_name="Synthetic TikTok shop", platform="tiktok")
    session.add(
        ShopDiagnosisReport(
            shop_id=shop.id,
            end_date=END,
            ranking="60d",
            report={"daily_gmv": {"2026-12-14": 700, "2026-12-15": 77}},
            built_at=datetime(2026, 12, 16),
        )
    )
    session.add(_day(shop.id, END, 123))
    await session.flush()
    row = await overview._computed_row(session, shop.id, overview._naive_utc(AT))
    assert row.gmv_30d == 777.0
