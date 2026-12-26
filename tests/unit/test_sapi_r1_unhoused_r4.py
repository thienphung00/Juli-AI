"""batch-1224-w5-shopee-reads-2 t2 round 4 (verifier H1, H2, L1), SQLite, through the real gateway.

- H1: a same-day duplicate API ``item_snapshot`` post confirms by content, not by raw id: the
  latest snapshot of each item / model in its rows, when it is the API's and its API-carried
  values equal the row's (latest only, forward only, captured before the read). So a live hourly
  pull keeps its precedence on day 2 and later, and when another item of the shop changed.
- H2: source precedence holds only the columns the API carries (``writers.API_COLUMNS``: list and
  current price, stock, gallery URLs and image ids). A fresh API snapshot never holds the
  Connector's likes, status or other columns, and a change there is a new snapshot.
- L1: the API freshness window counts from the API's own capture or confirm, never from a
  Connector capture (a fill snapshot keeps the API's provenance but not its freshness; a
  Connector read never confirms an API snapshot).

Every value is synthetic.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from juli_backend.services.ingest import writers
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from tests.unit.test_sapi_r1_unhoused import T1, _api_row, _connector_row, _ingest, _snaps
from tests.unit.test_shopee_file_datasets import _shop


@pytest.fixture(autouse=True)
def _gate():
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


#: day 1 00:30 Vietnam time; day 2 starts 24 h later (a new period, so not a duplicate)
B0 = "2026-12-19T00:30:00+07:00"


def _at(hours: float) -> str:
    return (datetime.fromisoformat(B0) + timedelta(hours=hours)).isoformat()


def _after(hours: float) -> str:
    return (datetime.fromisoformat(T1) + timedelta(hours=hours)).isoformat()


def _naive_utc(iso: str) -> datetime:
    return datetime.fromisoformat(iso).astimezone(UTC).replace(tzinfo=None)


def _item(row: dict[str, Any], item_id: str) -> dict[str, Any]:
    return {**row, "item_id": item_id}


def _of(snaps, item_id: str):
    return [s for s in snaps if s.item_id == item_id]


def test_the_api_columns_are_the_columns_the_api_row_states():
    assert writers.API_COLUMNS == (
        "list_price",
        "current_price",
        "stock",
        "image_urls",
        "image_hashes",
    )
    assert set(writers.API_COLUMNS) <= set(writers.TRACKED)


# -- H1: the duplicate confirms by content ----------------------------------------------------


async def test_day_two_hourly_identical_api_reads_keep_precedence(session):
    """The verifier's day-2 flip-flop: day 2's first identical read confirms through the writer
    (a new period); its same-day duplicates then confirm too, so a disagreeing Connector read
    past 2 h from day 2's first read moves nothing."""
    shop = await _shop(session)
    await _ingest(session, shop, [_api_row(price=80000, stock=25)], _at(0), "api")
    first = await _ingest(session, shop, [_api_row(price=80000, stock=25)], _at(24), "api")
    assert not first.duplicate
    for hours in (25, 26, 27):
        again = await _ingest(session, shop, [_api_row(price=80000, stock=25)], _at(hours), "api")
        assert again.duplicate
    await _ingest(session, shop, [_connector_row(price=90000, stock=30)], _at(27.5), "extension")
    (snap,) = await _snaps(session, shop)
    assert (snap.current_price, snap.stock, snap.source) == (Decimal(80000), 25, "api")
    assert snap.last_confirmed_at == _naive_utc(_at(27))


async def test_a_duplicate_confirms_items_an_earlier_post_wrote_when_another_item_changed(
    session,
):
    """Item 1002 changed at +1 h, so the +1 h post is a new raw payload; item 1001's snapshot
    keeps the first post's raw id. The +2/+3 h duplicates of the +1 h post still confirm 1001."""
    shop = await _shop(session)
    one = _api_row(price=80000, stock=25)
    await _ingest(
        session, shop, [one, _item(_api_row(price=50000, stock=10), "1002")], _at(0), "api"
    )
    changed = [one, _item(_api_row(price=51000, stock=10), "1002")]
    assert not (await _ingest(session, shop, changed, _at(1), "api")).duplicate
    for hours in (2, 3):
        assert (await _ingest(session, shop, changed, _at(hours), "api")).duplicate
    await _ingest(session, shop, [_connector_row(price=90000, stock=30)], _at(3.5), "extension")
    snaps = await _snaps(session, shop)
    (snap,) = _of(snaps, "1001")
    assert (snap.current_price, snap.stock, snap.source) == (Decimal(80000), 25, "api")
    assert snap.last_confirmed_at == _naive_utc(_at(3))
    # the changed item: its latest snapshot (written at +1 h) is confirmed by the duplicates too
    old, new = _of(snaps, "1002")
    assert (old.last_confirmed_at, new.current_price) == (None, Decimal(51000))
    assert new.last_confirmed_at == _naive_utc(_at(3))


async def test_a_duplicate_never_confirms_a_latest_snapshot_with_other_values(session):
    """A Connector snapshot after a stale API one is the latest: a duplicate of the API post
    confirms neither (latest only, the API's only, equal values only). Round 5 (L4): it writes
    the API's values back as a new snapshot instead (``test_sapi_r1_unhoused_r5.py``)."""
    shop = await _shop(session)
    await _ingest(session, shop, [_api_row(price=80000, stock=25)], _at(0), "api")
    await _ingest(session, shop, [_connector_row(price=90000, stock=30)], _at(3), "extension")
    again = await _ingest(session, shop, [_api_row(price=80000, stock=25)], _at(4), "api")
    assert again.duplicate
    api, connector, retaken = await _snaps(session, shop)
    assert (api.last_confirmed_at, connector.last_confirmed_at) == (None, None)
    assert (retaken.source, retaken.current_price) == ("api", Decimal(80000))


# -- H2: precedence holds only the API's columns ----------------------------------------------


async def test_a_fresh_api_snapshot_never_holds_the_connector_likes(session):
    """The verifier's likes case: the Connector's like count moves while the API is fresh; the
    API's price stays."""
    shop = await _shop(session)
    await _ingest(session, shop, [_connector_row(price=90000, stock=30, likes=7)], T1, "extension")
    await _ingest(session, shop, [_api_row(price=80000, stock=30)], _after(1), "api")
    await _ingest(
        session, shop, [_connector_row(price=80000, stock=30, likes=9)], _after(1.5), "extension"
    )
    *_, latest = await _snaps(session, shop)
    assert (latest.likes, latest.current_price, latest.stock) == (9, Decimal(80000), 30)


async def test_a_connector_like_change_is_kept_while_its_price_disagreement_is_held(session):
    shop = await _shop(session)
    await _ingest(session, shop, [_connector_row(price=90000, stock=30, likes=7)], T1, "extension")
    await _ingest(session, shop, [_api_row(price=80000, stock=30)], _after(1), "api")
    await _ingest(
        session, shop, [_connector_row(price=95000, stock=30, likes=9)], _after(1.5), "extension"
    )
    *_, latest = await _snaps(session, shop)
    assert (latest.likes, latest.current_price, latest.source) == (9, Decimal(80000), "api")


async def test_a_connector_relist_is_not_held_by_a_fresh_api_snapshot(session):
    shop = await _shop(session)
    unlisted = {**_connector_row(price=90000, stock=30), "unlisted": True}
    await _ingest(session, shop, [unlisted], T1, "extension")
    await _ingest(session, shop, [_api_row(price=80000, stock=30)], _after(1), "api")
    relisted = {**_connector_row(price=80000, stock=30), "unlisted": False}
    await _ingest(session, shop, [relisted], _after(1.5), "extension")
    snaps = await _snaps(session, shop)
    assert [s.status for s in snaps] == ["unlisted", "unlisted", None]
    assert snaps[-1].current_price == Decimal(80000)


# -- L1: the window counts from the API's own reads -------------------------------------------


async def test_a_connector_fill_does_not_extend_the_api_window(session):
    """A Connector fill at +1.5 h keeps the API's provenance; the window still counts from the
    API's read at T1, so a disagreeing Connector read at +3 h moves the values."""
    shop = await _shop(session)
    await _ingest(session, shop, [_api_row(price=80000, stock=25)], T1, "api")
    await _ingest(
        session, shop, [_connector_row(price=80000, stock=25, likes=7)], _after(1.5), "extension"
    )
    filled = (await _snaps(session, shop))[-1]
    assert (filled.likes, filled.source) == (7, "api")
    await _ingest(
        session, shop, [_connector_row(price=90000, stock=30, likes=7)], _after(3), "extension"
    )
    latest = (await _snaps(session, shop))[-1]
    assert (latest.current_price, latest.stock, latest.source) == (Decimal(90000), 30, "extension")


async def test_an_agreeing_connector_read_does_not_confirm_an_api_snapshot(session):
    """The Connector at +1.5 h sees exactly the API snapshot's state (its likes came from the
    Connector's own earlier read): it confirms nothing, so the window still counts from T1."""
    shop = await _shop(session)
    await _ingest(
        session, shop, [_connector_row(price=90000, stock=30, likes=7)], _after(-1), "extension"
    )
    await _ingest(session, shop, [_api_row(price=80000, stock=25)], T1, "api")
    agreeing = _connector_row(price=80000, stock=25, likes=7)
    assert not (await _ingest(session, shop, [agreeing], _after(1.5), "extension")).duplicate
    connector, api = await _snaps(session, shop)
    assert (api.source, api.likes, api.last_confirmed_at) == ("api", 7, None)
    moved = _connector_row(price=95000, stock=31, likes=7)
    assert not (await _ingest(session, shop, [moved], _after(3), "extension")).duplicate
    latest = (await _snaps(session, shop))[-1]
    assert (latest.current_price, latest.source) == (Decimal(95000), "extension")


async def test_an_api_confirm_before_a_fill_still_counts_for_the_fill(session):
    """The API confirmed its state at +1.5 h (a duplicate), the Connector filled likes at +1.6 h:
    the window counts from the API's +1.5 h confirm, so a disagreeing read at +3 h is held."""
    shop = await _shop(session)
    await _ingest(session, shop, [_api_row(price=80000, stock=25)], T1, "api")
    again = await _ingest(session, shop, [_api_row(price=80000, stock=25)], _after(1.5), "api")
    assert again.duplicate
    await _ingest(
        session, shop, [_connector_row(price=80000, stock=25, likes=7)], _after(1.6), "extension"
    )
    await _ingest(
        session, shop, [_connector_row(price=90000, stock=30, likes=7)], _after(3), "extension"
    )
    latest = (await _snaps(session, shop))[-1]
    assert (latest.current_price, latest.stock, latest.source) == (Decimal(80000), 25, "api")
