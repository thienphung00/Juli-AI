"""batch-1220-w3 ETL-G2 gap 4 (owner Q206 = R1, 2026-12-21): Shopee order lines follow Seller
Centre's CONFIRMED basis. An order Shopee cancelled before confirming it is not a sale on any day.

The Connector marks such a line ``extra.unconfirmed`` (get_one_order without
``shipping_confirm_time``) and posts no ``paid_at``. A NULL alone never clears a stored column
(``upsert_line_values``), so the flag is what clears a ``paid_at`` an earlier read stored: the
line stops counting as paid. A confirmed-then-cancelled line keeps its ``paid_at``. Synthetic
orders only.
"""

from __future__ import annotations

import pytest

from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from tests.unit.test_ingest_order_discounts_1124a import (
    _ingest,
    _line,
    _lines,
    _lines_body,
)
from tests.unit.test_shopee_file_datasets import _shop


@pytest.fixture(autouse=True)
def generous_gate():
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


PAID = "2026-11-02T09:00:00"


async def _stored_paid(session, shop):
    return [(ln.status, ln.paid_at is not None) for ln in await _lines(session, shop)]


async def test_an_unconfirmed_cancelled_line_never_counts_as_paid(session):
    shop = await _shop(session)
    await _ingest(session, shop, "order_lines", _lines_body([_line(0, 100_000, paid_at=PAID)]))
    unconfirmed = _line(0, 100_000, status="cancelled", extra={"unconfirmed": True})
    await _ingest(session, shop, "order_lines", _lines_body([unconfirmed]))
    assert await _stored_paid(session, shop) == [("cancelled", False)]


async def test_a_confirmed_then_cancelled_line_keeps_its_paid_at(session):
    shop = await _shop(session)
    await _ingest(session, shop, "order_lines", _lines_body([_line(0, 100_000, paid_at=PAID)]))
    confirmed = _line(0, 100_000, status="cancelled", paid_at=PAID)
    await _ingest(session, shop, "order_lines", _lines_body([confirmed]))
    assert await _stored_paid(session, shop) == [("cancelled", True)]


async def test_the_flag_on_a_line_that_is_not_cancelled_clears_nothing(session):
    shop = await _shop(session)
    first = _line(0, 100_000, status="in_transit", paid_at=PAID)
    await _ingest(session, shop, "order_lines", _lines_body([first]))
    odd = _line(0, 100_000, status="in_transit", extra={"unconfirmed": True})
    await _ingest(session, shop, "order_lines", _lines_body([odd]))
    assert await _stored_paid(session, shop) == [("in_transit", True)]
