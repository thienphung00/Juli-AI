"""Batch 7 G5-1: a given-up SKU-less order line no longer hands its day out for re-read.

Batch 5 T7-1 made the Connector post a line it could not name after its last order-page read
with no SKU at all, so the backend filed it as ``sku:unknown`` -- the read-days hole that is handed
out for a re-read every day, forever. From Connector 0.3.39 the line carries ``extra.sku_given_up``
(the backend signal): such a line is filed as ``sku:unresolved_item`` (out of the re-read hand-out,
still a hole in the "Đang đọc đến" status), and a later ``sku:unknown`` read of the same line never
moves it back. A line with no signal, or from an older Connector, is the re-read hole as before.
Synthetic values only.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from juli_backend.models.ingest import IngestRawPayload
from juli_backend.models.shopee_profit import ShopeeOrderLine
from juli_backend.services.ingest import read_days
from juli_backend.services.ingest.schemas import ShopeeOrderLineRow
from juli_backend.services.ingest.writers import (
    GIVEN_UP_VERSION,
    _line_item,
    honours_given_up,
    write_order_lines,
)
from tests.unit.test_ingest_gateway import _shopee_tenant

TODAY = date(2026, 11, 19)
ORDER = "c" * 32
AT = datetime(2026, 11, 10, 3, 0)


def _row(**over: object) -> ShopeeOrderLineRow:
    base: dict[str, object] = {
        "order_ref": ORDER,
        "ordered_at": AT,
        "status": "completed",
        "qty": 1,
        "original_price": 1000,
        "deal_price": 1000,
    }
    return ShopeeOrderLineRow.model_validate({**base, **over})


def test_the_signal_is_honoured_from_0_3_39_only():
    assert GIVEN_UP_VERSION == (0, 3, 39)
    assert honours_given_up("0.3.39") and honours_given_up("0.3.40")
    assert not honours_given_up("0.3.38")
    assert not honours_given_up(None) and not honours_given_up("extension-1")


def test_a_given_up_line_is_filed_out_of_the_re_read_hand_out():
    row = _row(extra={"sku_given_up": True})
    assert _line_item(row, {}, given_up_ok=True)[0] == "sku:unresolved_item"


def test_an_older_connector_or_no_signal_keeps_the_re_read_hole():
    assert _line_item(_row(extra={"sku_given_up": True}), {}, given_up_ok=False)[0] == (
        "sku:unknown"
    )
    assert _line_item(_row(), {}, given_up_ok=True)[0] == "sku:unknown"
    # only a real ``true`` is the signal
    assert _line_item(_row(extra={"sku_given_up": 1}), {}, given_up_ok=True)[0] == "sku:unknown"


def test_a_line_that_names_a_sku_ignores_the_signal():
    known = {"G1": [("9001", "9002", None)]}
    row = _row(sku="G1", extra={"sku_given_up": True})
    assert _line_item(row, known, given_up_ok=True) == ("9001", "9002")


async def _payload(session, shop_id, captured: datetime, version: str) -> uuid.UUID:
    raw = IngestRawPayload(
        id=uuid.uuid4(),
        shop_id=shop_id,
        platform="shopee",
        dataset="order_lines",
        source="extension",
        source_version=version,
        # read after the period ended (D379: a post read before a day ended does not cover it);
        # the order of the reads is kept
        captured_at=captured + timedelta(days=9),
        received_at=captured + timedelta(days=9),
        period_start=date(2026, 10, 20),
        period_end=date(2026, 11, 18),
        granularity="day",
        order_type="placed",
        content_hash=hashlib.sha256(f"{version}{captured}".encode()).hexdigest(),
        row_count=1,
        payload={},
    )
    session.add(raw)
    await session.flush()
    return raw.id


async def _write(session, shop_id, captured: datetime, version: str, **over: Any) -> None:
    provenance = {
        "shop_id": shop_id,
        "platform": "shopee",
        "source": "extension",
        "source_rank": 3,
        "source_version": version,
        "raw_payload_id": await _payload(session, shop_id, captured, version),
        "updated_at": captured,
    }
    await write_order_lines(session, [_row(**over)], None, provenance)


async def _item(session) -> str:
    stmt = select(ShopeeOrderLine.item_id).execution_options(populate_existing=True)
    return (await session.execute(stmt)).scalar_one()


async def test_a_given_up_day_leaves_the_hand_out_and_stays_a_status_hole(session, monkeypatch):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    _, shop = await _shopee_tenant(session)
    await _write(session, shop.id, datetime(2026, 11, 10, 4), "0.3.39")  # not detailed yet
    covered = await read_days.covered_days(session, shop.id, "shopee", TODAY)
    assert read_days.missing_by_dataset(covered, TODAY)["order_lines"] == {
        "missing": ["2026-11-10"]
    }
    # the last order-page read gave up on naming the line
    await _write(
        session, shop.id, datetime(2026, 11, 11, 4), "0.3.39", extra={"sku_given_up": True}
    )
    assert await _item(session) == "sku:unresolved_item"
    covered = await read_days.covered_days(session, shop.id, "shopee", TODAY)
    assert "order_lines" not in read_days.missing_by_dataset(covered, TODAY)
    status = await read_days.covered_days(
        session, shop.id, "shopee", TODAY, unresolved_is_hole=True
    )
    assert date(2026, 11, 10) not in status["order_lines"]


async def test_a_later_unknown_read_never_moves_a_given_up_line_back(session, monkeypatch):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    _, shop = await _shopee_tenant(session)
    await _write(
        session, shop.id, datetime(2026, 11, 11, 4), "0.3.39", extra={"sku_given_up": True}
    )
    # a newer list read of the same order (no detail, no signal) says less
    await _write(session, shop.id, datetime(2026, 11, 12, 4), "0.3.39", deal_price=Decimal(900))
    assert await _item(session) == "sku:unresolved_item"
    covered = await read_days.covered_days(session, shop.id, "shopee", TODAY)
    assert "order_lines" not in read_days.missing_by_dataset(covered, TODAY)


async def test_a_real_item_still_replaces_a_given_up_line(session, monkeypatch):
    from tests.unit.test_ingest_composed_precedence import _catalogue

    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    _, shop = await _shopee_tenant(session)
    await _catalogue(session, shop.id)
    await _write(
        session, shop.id, datetime(2026, 11, 11, 4), "0.3.39", extra={"sku_given_up": True}
    )
    await _write(session, shop.id, datetime(2026, 11, 12, 4), "0.3.39", sku="G1")
    assert await _item(session) == "9001"


async def test_an_older_connector_signal_is_ignored_and_the_day_is_read_again(session, monkeypatch):
    monkeypatch.setattr(read_days, "vietnam_today", lambda now=None: TODAY)
    _, shop = await _shopee_tenant(session)
    await _write(
        session, shop.id, datetime(2026, 11, 11, 4), "0.3.38", extra={"sku_given_up": True}
    )
    assert await _item(session) == "sku:unknown"
    covered = await read_days.covered_days(session, shop.id, "shopee", TODAY)
    assert read_days.missing_by_dataset(covered, TODAY)["order_lines"] == {
        "missing": ["2026-11-10"]
    }
