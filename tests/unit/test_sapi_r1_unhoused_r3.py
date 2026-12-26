"""batch-1224-w5-shopee-reads-2 t2 round 3 (Q269 = b), SQLite, through the real gateway.

The gateway drops a same-day identical post as a duplicate (content hash of period + rows) before
any writer runs. For a Shopee ``item_snapshot`` post that duplicates an API post, the duplicate now
confirms the API snapshots that original post wrote (``last_confirmed_at`` moves to the duplicate's
capture time, only forward, only on a snapshot that is still the latest of its item / model), so a
live hourly API pull with unchanged data keeps its precedence window
(``writers.API_PRECEDENCE_WINDOW``) and a disagreeing Connector read does not flip the values.
Nothing else changes: no writer run, no new row, the duplicate result as before; a duplicate of a
Connector post changes nothing. Every value is synthetic.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from juli_backend.models.ingest import IngestRawPayload
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from tests.unit.test_sapi_r1_unhoused import T1, _api_row, _connector_row, _ingest, _snaps
from tests.unit.test_shopee_file_datasets import _rows, _shop


@pytest.fixture(autouse=True)
def _gate():
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


def _after(hours: float) -> str:
    return (datetime.fromisoformat(T1) + timedelta(hours=hours)).isoformat()


def _naive_utc(iso: str) -> datetime:
    return datetime.fromisoformat(iso).astimezone(UTC).replace(tzinfo=None)


async def test_hourly_identical_api_reads_keep_precedence_no_flip_flop(session):
    """The flip-flop case (red before Q269): same-day identical API reads past 2 h, then a
    disagreeing Connector read; price and stock stay the API's."""
    shop = await _shop(session)
    await _ingest(session, shop, [_api_row(price=80000, stock=25)], T1, "api")
    for hours in (1, 2, 3):
        again = await _ingest(
            session, shop, [_api_row(price=80000, stock=25)], _after(hours), "api"
        )
        assert again.duplicate  # the duplicate result is unchanged
    await _ingest(session, shop, [_connector_row(price=90000, stock=30)], _after(3.5), "extension")
    (snap,) = await _snaps(session, shop)
    assert (snap.current_price, snap.stock, snap.source) == (Decimal(80000), 25, "api")
    assert snap.last_confirmed_at == _naive_utc(_after(3))


async def test_a_duplicate_writes_no_row_and_no_raw_copy(session):
    shop = await _shop(session)
    await _ingest(session, shop, [_api_row(price=80000, stock=25)], T1, "api")
    await _ingest(session, shop, [_api_row(price=80000, stock=25)], _after(1), "api")
    assert len(await _snaps(session, shop)) == 1
    assert len(await _rows(session, IngestRawPayload, shop)) == 1


async def test_a_duplicate_of_a_connector_post_changes_nothing(session):
    shop = await _shop(session)
    await _ingest(session, shop, [_connector_row(price=90000, stock=30)], T1, "extension")
    again = await _ingest(
        session, shop, [_connector_row(price=90000, stock=30)], _after(1), "extension"
    )
    assert again.duplicate
    (snap,) = await _snaps(session, shop)
    assert snap.last_confirmed_at is None


async def test_a_duplicate_never_confirms_a_snapshot_a_later_read_replaced(session):
    """A then B (a change), then a same-day copy of A: A's old snapshot is not the latest, so it
    is not confirmed (the store keeps saying B, as before)."""
    shop = await _shop(session)
    await _ingest(session, shop, [_api_row(price=80000, stock=25)], T1, "api")
    await _ingest(session, shop, [_api_row(price=70000, stock=25)], _after(1), "api")
    again = await _ingest(session, shop, [_api_row(price=80000, stock=25)], _after(2), "api")
    assert again.duplicate
    first, second = await _snaps(session, shop)
    assert first.last_confirmed_at is None
    assert second.last_confirmed_at is None


async def test_a_late_duplicate_never_moves_the_confirm_backwards(session):
    shop = await _shop(session)
    await _ingest(session, shop, [_api_row(price=80000, stock=25)], T1, "api")
    await _ingest(session, shop, [_api_row(price=80000, stock=25)], _after(3), "api")
    await _ingest(session, shop, [_api_row(price=80000, stock=25)], _after(2), "api")
    (snap,) = await _snaps(session, shop)
    assert snap.last_confirmed_at == _naive_utc(_after(3))
