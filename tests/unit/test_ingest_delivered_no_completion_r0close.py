"""B10-empty-completed-at-x (Q172): an order stored 'delivered' with no completion time, placed
over ``DELIVERED_NO_COMPLETION_DAYS`` ago, puts its order day back on the Connector's
``order_lines`` hole list (the order list answer carries ``complete_time`` once Shopee completes
the order), until a completion time arrives. Inside N days the routine settled re-read already
reads the day. A cancelled or completed order never does. Synthetic shop, no client data."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from juli_backend.services.ingest import read_days
from tests.unit.test_connector_b8_t2_settle_a7 import gate  # noqa: F401
from tests.unit.test_connector_read_days import _order_line
from tests.unit.test_shopee_file_datasets import _shop

TODAY = date(2026, 11, 20)
NOW = datetime(2026, 11, 20, 3, 0, tzinfo=UTC)
OLD = datetime(2026, 11, 5, 10, 0)  # placed 15 days ago
RECENT = datetime(2026, 11, 17, 10, 0)  # placed 3 days ago


async def _order_days(session, shop_id) -> set[date]:
    covered = await read_days.covered_days(session, shop_id, "shopee", TODAY, now=NOW, settle=True)
    return covered.get("order_lines", set())


def _read_post(shop_id, day: date):
    from tests.unit.test_connector_b8_t2_settle_a7 import _raw

    post = _raw(shop_id, "order_lines", datetime(2026, 11, 19, 23, 0))
    post.period_start = post.period_end = day
    return post


async def test_an_old_delivered_order_without_completion_is_read_again(session):
    shop = await _shop(session)
    session.add(_read_post(shop.id, OLD.date()))
    session.add(_order_line(shop.id, "o-old", OLD))
    await session.commit()
    assert OLD.date() not in await _order_days(session, shop.id)


async def test_a_completion_time_ends_the_re_read(session):
    shop = await _shop(session)
    session.add(_read_post(shop.id, OLD.date()))
    session.add(_order_line(shop.id, "o-old", OLD, completed=OLD + timedelta(days=5)))
    await session.commit()
    assert OLD.date() in await _order_days(session, shop.id)


async def test_a_recent_or_cancelled_order_does_not_trigger_it(session):
    shop = await _shop(session)
    session.add(_read_post(shop.id, OLD.date()))
    session.add(_read_post(shop.id, RECENT.date()))
    session.add(_order_line(shop.id, "o-cancel", OLD, status="cancelled"))
    session.add(_order_line(shop.id, "o-new", RECENT))
    await session.commit()
    days = await _order_days(session, shop.id)
    assert OLD.date() in days
    assert RECENT.date() in days
