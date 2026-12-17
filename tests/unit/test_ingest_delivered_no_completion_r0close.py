"""B10-empty-completed-at-x (Q172): an order stored 'delivered' with no completion time, placed
over ``DELIVERED_NO_COMPLETION_DAYS`` ago, puts its order day on the read-days answer's
``order_lines_completion`` list (a Connector >= 0.3.45 reads the order list back to it; Shopee's
list answer carries ``complete_time`` once the order completes), until a completion time arrives.
A settlement does not matter. A cancelled, completed or recent order never does; the order lines
hole list is unchanged. Synthetic shop, no client data."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from juli_backend.services.ingest import read_days
from tests.unit import test_connector_b8_t2_settle_a7 as _settle
from tests.unit.test_connector_read_days import _order_line
from tests.unit.test_shopee_file_datasets import _shop

#: the module's own fixture, re-exported under its name so pytest collects it here
gate = _settle.gate

NOW = datetime(2026, 11, 20, 3, 0, tzinfo=UTC)  # the gate fixture pins today to 2026-11-20
OLD = datetime(2026, 11, 5, 10, 0)  # placed 15 days ago
RECENT = datetime(2026, 11, 17, 10, 0)  # placed 3 days ago
KEY = "order_lines_completion"


async def _answer(session, shop_id, version: str = "0.3.45") -> dict:
    answer = await read_days.read_days(
        session, shop_id, "shopee", now=NOW, connector_version=version
    )
    return answer["datasets"]


async def test_an_old_delivered_order_without_completion_is_listed_for_the_order_read(session):
    shop = await _shop(session)
    session.add(_order_line(shop.id, "o-old", OLD))
    await session.commit()
    datasets = await _answer(session, shop.id)
    assert datasets[KEY]["missing"] == [OLD.date().isoformat()]
    assert KEY == read_days.ORDER_LINES_COMPLETION


async def test_a_completion_time_ends_it(session):
    shop = await _shop(session)
    session.add(_order_line(shop.id, "o-old", OLD, completed=OLD + timedelta(days=5)))
    await session.commit()
    assert KEY not in await _answer(session, shop.id)


async def test_a_recent_or_cancelled_order_does_not_trigger_it(session):
    shop = await _shop(session)
    session.add(_order_line(shop.id, "o-cancel", OLD, status="cancelled"))
    session.add(_order_line(shop.id, "o-new", RECENT))
    await session.commit()
    assert KEY not in await _answer(session, shop.id)


async def test_an_older_connector_never_gets_the_list(session):
    shop = await _shop(session)
    session.add(_order_line(shop.id, "o-old", OLD))
    await session.commit()
    assert KEY not in await _answer(session, shop.id, version="0.3.44")


def test_n_is_the_existing_delivered_without_completion_age():
    assert read_days.DELIVERED_NO_COMPLETION_DAYS == 7
    assert date(2026, 11, 20) - OLD.date() > timedelta(days=read_days.DELIVERED_NO_COMPLETION_DAYS)
