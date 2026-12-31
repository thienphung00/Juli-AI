"""GAP-updated-at-not-bumped-by-fills (batch-1228-egress, D831 step 1): a settlement or order
line's ``updated_at`` is its CHANGE time. It moves when a write changes a stored value (a lower
rank's NULL fill, a voucher re-split, a paid-at clear) and stays when a write changes nothing (a
no-op re-post, a lower rank's value the guard refuses). Real write paths, no doubles."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

import pytest
from sqlalchemy import select, update

from juli_backend.models.shopee_profit import ShopeeOrderIncome, ShopeeOrderLine
from juli_backend.services.ingest import income, writers
from juli_backend.services.ingest import tiktok_order_ref_rekey as rekey
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.ingest.schemas import ShopeeOrderLineRow
from tests.unit.test_ingest_order_discounts_1124a import (
    REF,
    _income,
    _ingest,
    _line,
    _lines,
    _lines_body,
)
from tests.unit.test_shopee_file_datasets import _shop

#: a change time no write in these tests stamps: "moved" = no longer this
OLD = datetime(2026, 1, 1, 0, 0)
LATER = "2026-11-05T03:00:00.000Z"
#: a second order in a re-post: the gateway skips a post whose content hash it already holds
#: (``captured_at`` is not in the hash), so a re-post of the SAME rows never reaches the writer;
#: another order makes the post new while the order under test posts the same values again
OTHER = "fedcba9876543210fedcba9876543210"


@pytest.fixture(autouse=True)
def generous_gate():
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


async def _age(session, model, shop) -> None:
    await session.execute(update(model).where(model.shop_id == shop.id).values(updated_at=OLD))
    await session.flush()


async def _times(session, model, shop) -> list[datetime]:
    got = await session.execute(
        select(model.updated_at)
        .where(model.shop_id == shop.id)
        .execution_options(populate_existing=True)
    )
    return [t.replace(tzinfo=None) for t in got.scalars().all()]


async def _time_of(session, model, shop, ref: str = REF) -> list[datetime]:
    got = await session.execute(
        select(model.updated_at)
        .where(model.shop_id == shop.id, model.order_ref == ref)
        .execution_options(populate_existing=True)
    )
    return [t.replace(tzinfo=None) for t in got.scalars().all()]


def _post(*, source: str = "extension", captured_at: str | None = None, **row):
    body = _income(**row)
    body["source"] = source
    if captured_at:
        body["captured_at"] = captured_at
    return body


async def _settlement(session, shop) -> ShopeeOrderIncome:
    got = await session.execute(
        select(ShopeeOrderIncome)
        .where(ShopeeOrderIncome.shop_id == shop.id)
        .execution_options(populate_existing=True)
    )
    return got.scalars().one()


# -- settlements: income.upsert_settlement_values (rank_guard.ranked_set) ----------------------


async def test_a_lower_rank_fill_of_a_settlement_moves_its_change_time(session):
    shop = await _shop(session)
    await _ingest(session, shop, "order_income", _post(product_price=None))
    await _age(session, ShopeeOrderIncome, shop)
    filler = _post(source="file", captured_at=LATER)
    await _ingest(session, shop, "order_income", filler)
    row = await _settlement(session, shop)
    assert row.product_price == Decimal(130_000) and row.source == "extension"
    assert await _times(session, ShopeeOrderIncome, shop) != [OLD]


async def test_a_refused_lower_rank_settlement_value_keeps_its_change_time(session):
    shop = await _shop(session)
    await _ingest(session, shop, "order_income", _post())
    await _age(session, ShopeeOrderIncome, shop)
    other = _post(source="file", captured_at=LATER, payout=1, product_price=1)
    await _ingest(session, shop, "order_income", other)
    row = await _settlement(session, shop)
    assert (row.payout, row.product_price) == (Decimal(100_000), Decimal(130_000))
    assert await _times(session, ShopeeOrderIncome, shop) == [OLD]


async def test_a_no_op_settlement_re_post_keeps_its_change_time(session):
    shop = await _shop(session)
    await _ingest(session, shop, "order_income", _post())
    await _age(session, ShopeeOrderIncome, shop)
    again = _post(captured_at=LATER)  # same rank, newer capture: it wins, and changes nothing
    again["rows"].append({**again["rows"][0], "order_ref": OTHER})
    result = await _ingest(session, shop, "order_income", again)
    assert not result.duplicate  # the post reaches the writer
    assert await _time_of(session, ShopeeOrderIncome, shop) == [OLD]
    assert await _time_of(session, ShopeeOrderIncome, shop, OTHER) != [OLD]  # inserted


# -- order lines: writers.upsert_line_values (_ranked_set) ---------------------------------------


async def test_a_lower_rank_fill_of_a_line_moves_its_change_time(session):
    shop = await _shop(session)
    await _ingest(session, shop, "order_lines", _lines_body([_line(0, 100_000)]))
    await _age(session, ShopeeOrderLine, shop)
    filled = _line(0, 100_000, completed_at="2026-11-04T10:00:00")
    await _ingest(
        session, shop, "order_lines", _lines_body([filled], source="file", captured_at=LATER)
    )
    (line,) = await _lines(session, shop)
    assert line.completed_at is not None and line.source == "extension"
    assert await _times(session, ShopeeOrderLine, shop) != [OLD]


async def test_a_refused_lower_rank_line_value_keeps_its_change_time(session):
    shop = await _shop(session)
    await _ingest(session, shop, "order_lines", _lines_body([_line(0, 100_000)]))
    await _age(session, ShopeeOrderLine, shop)
    other = _line(0, 1)
    await _ingest(
        session, shop, "order_lines", _lines_body([other], source="file", captured_at=LATER)
    )
    (line,) = await _lines(session, shop)
    assert line.deal_price == Decimal(100_000)
    assert await _times(session, ShopeeOrderLine, shop) == [OLD]


async def test_a_no_op_line_re_post_keeps_its_change_time(session):
    shop = await _shop(session)
    await _ingest(session, shop, "order_lines", _lines_body([_line(0, 100_000)]))
    await _age(session, ShopeeOrderLine, shop)
    rows = [_line(0, 100_000), _line(0, 100_000, order_ref=OTHER)]
    again = _lines_body(rows, captured_at=LATER)
    result = await _ingest(session, shop, "order_lines", again)
    assert not result.duplicate  # the post reaches the writer
    assert await _time_of(session, ShopeeOrderLine, shop) == [OLD]
    assert await _time_of(session, ShopeeOrderLine, shop, OTHER) != [OLD]  # inserted


async def test_a_status_the_guard_keeps_leaves_the_change_time(session):
    """The change time reads the FINAL SET, after ``_keep_forward_status``: a newer equal-rank
    re-post that says ``in_transit`` over a stored ``delivered`` keeps ``delivered``, so nothing
    changed (comparing the post's own value would call it a change)."""
    shop = await _shop(session)
    await _ingest(session, shop, "order_lines", _lines_body([_line(0, 100_000)]))
    await _age(session, ShopeeOrderLine, shop)
    rows = [_line(0, 100_000, status="in_transit"), _line(0, 100_000, order_ref=OTHER)]
    result = await _ingest(session, shop, "order_lines", _lines_body(rows, captured_at=LATER))
    assert not result.duplicate
    (line,) = [ln for ln in await _lines(session, shop) if ln.order_ref == REF]
    assert line.status == "delivered"
    assert await _time_of(session, ShopeeOrderLine, shop) == [OLD]


# -- the voucher re-split (income.resplit_order_vouchers) ----------------------------------------


async def test_a_voucher_re_split_moves_the_change_time_of_the_lines_it_changes(session):
    shop = await _shop(session)
    two = [_line(0, 100_000), _line(1, 100_000)]
    await _ingest(session, shop, "order_lines", _lines_body(two))
    await session.execute(
        update(ShopeeOrderLine)
        .where(ShopeeOrderLine.shop_id == shop.id, ShopeeOrderLine.line_no == 0)
        .values(shop_voucher_share=Decimal(10_000))
    )
    await _age(session, ShopeeOrderLine, shop)
    assert await income.resplit_order_vouchers(session, shop.id, "shopee", {REF}) == 2
    lines = await _lines(session, shop)
    assert [ln.shop_voucher_share for ln in lines] == [Decimal(5_000), Decimal(5_000)]
    assert OLD not in await _times(session, ShopeeOrderLine, shop)
    await _age(session, ShopeeOrderLine, shop)
    assert await income.resplit_order_vouchers(session, shop.id, "shopee", {REF}) == 0
    assert await _times(session, ShopeeOrderLine, shop) == [OLD, OLD]


# -- the paid-at clear (writers._clear_unconfirmed_paid) -----------------------------------------


async def test_a_paid_at_clear_moves_the_change_time(session):
    shop = await _shop(session)
    paid = _line(0, 100_000, status="cancelled", paid_at="2026-11-02T09:00:00")
    await _ingest(session, shop, "order_lines", _lines_body([paid]))
    raw_id = uuid.uuid4()
    await session.execute(
        update(ShopeeOrderLine)
        .where(ShopeeOrderLine.shop_id == shop.id)
        .values(raw_payload_id=raw_id)
    )
    await _age(session, ShopeeOrderLine, shop)
    row = ShopeeOrderLineRow.model_validate(
        _line(0, 100_000, status="cancelled", extra={"unconfirmed": True})
    )
    provenance = {"shop_id": shop.id, "platform": "shopee", "raw_payload_id": raw_id}
    assert await writers._clear_unconfirmed_paid(session, [row], provenance) == 1
    (line,) = await _lines(session, shop)
    assert line.paid_at is None
    assert await _times(session, ShopeeOrderLine, shop) != [OLD]


# -- the TikTok order_ref re-key (tiktok_order_ref_rekey._rekey_table) ---------------------------


async def test_a_re_keyed_line_moves_its_change_time(session):
    shop = await _shop(session)
    await _ingest(session, shop, "order_lines", _lines_body([_line(0, 100_000)]))
    await session.execute(
        update(ShopeeOrderLine)
        .where(ShopeeOrderLine.shop_id == shop.id)
        .values(platform=rekey.PLATFORM, order_ref="577000111")
    )
    await _age(session, ShopeeOrderLine, shop)
    done = await rekey._rekey_table(
        session, shop.id, ShopeeOrderLine, ("line_no",), ["577000111"], lambda r: f"h-{r}"
    )
    assert done.rekeyed == 1
    assert await _times(session, ShopeeOrderLine, shop) != [OLD]
