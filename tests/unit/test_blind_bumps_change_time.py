"""GAP-updated-at-blind-bumps: the affiliate order-line update and the combo parent status move
keep ``order_lines.updated_at`` as the row's change time (S1 restate, D831).

Before: both stamped ``updated_at`` with no value compare, so the daily affiliate report and a
repeated combo status read moved it with nothing changed (a false change for EG-8b).
Per writer: an identical re-post keeps the time, a real change moves it.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import select, update

from juli_backend.models.shopee_profit import ShopeeOrderLine
from juli_backend.services.ingest.combo_parent import _move_status
from juli_backend.services.ingest.writers import write_affiliate_lines
from tests.support.shopee_analytics import _line
from tests.unit.test_p96_kol_affiliate_lines import _report
from tests.unit.test_shopee_file_datasets import _shop

OLD = datetime(2026, 1, 1, 0, 0)  # no write stamps this: "kept" = still this
FIRST = datetime(2026, 11, 6, 9, 0)
SECOND = datetime(2026, 11, 7, 9, 0)
DAY = date(2026, 10, 1)


def _provenance(shop_id, stamp: datetime) -> dict:
    return {
        "shop_id": shop_id,
        "platform": "shopee",
        "source": "extension",
        "source_rank": 2,
        "source_version": "0.3.54",
        "raw_payload_id": None,
        "updated_at": stamp,
    }


async def _stored(session, shop, n: int, **over) -> ShopeeOrderLine:
    line = _line(shop.id, n, DAY, "1001", sku_only=False, **over)
    session.add(line)
    await session.commit()
    await _age(session, line.id)
    return line


async def _age(session, line_id) -> None:
    await session.execute(
        update(ShopeeOrderLine).where(ShopeeOrderLine.id == line_id).values(updated_at=OLD)
    )
    await session.commit()


async def _time(session, line_id) -> datetime:
    got = await session.scalar(
        select(ShopeeOrderLine.updated_at).where(ShopeeOrderLine.id == line_id)
    )
    assert got is not None
    return got.replace(tzinfo=None)


# -- the affiliate order-line update ---------------------------------------------------------


async def test_an_identical_affiliate_report_keeps_the_change_time(session):
    shop = await _shop(session)
    line = await _stored(session, shop, 1)
    await write_affiliate_lines(session, [_report(1)], None, _provenance(shop.id, FIRST))
    await session.commit()
    assert await _time(session, line.id) == FIRST  # affiliate, commission: a real first change
    await _age(session, line.id)
    await write_affiliate_lines(session, [_report(1)], None, _provenance(shop.id, SECOND))
    await session.commit()
    assert await _time(session, line.id) == OLD  # before: SECOND (the daily re-post)


async def test_a_changed_affiliate_commission_moves_the_change_time(session):
    shop = await _shop(session)
    line = await _stored(session, shop, 2)
    await write_affiliate_lines(session, [_report(2)], None, _provenance(shop.id, FIRST))
    await session.commit()
    await _age(session, line.id)
    changed = _report(2, cost=Decimal(6_000))
    await write_affiliate_lines(session, [changed], None, _provenance(shop.id, SECOND))
    await session.commit()
    assert await _time(session, line.id) == SECOND
    got = await session.scalar(
        select(ShopeeOrderLine.commission).where(ShopeeOrderLine.id == line.id)
    )
    assert got == Decimal(6_000)


# -- the combo parent status move ------------------------------------------------------------


def _posted(status: str, line: ShopeeOrderLine) -> SimpleNamespace:
    """The three fields _move_status reads of the post's first row."""
    return SimpleNamespace(status=status, paid_at=line.paid_at, completed_at=line.completed_at)


async def test_an_identical_combo_status_read_keeps_the_change_time(session):
    shop = await _shop(session)
    line = await _stored(session, shop, 3, status="delivered", promo_kind="bundle")
    await _move_status(
        session, [_posted("delivered", line)], [line], {}, _provenance(shop.id, SECOND)
    )
    await session.commit()
    assert await _time(session, line.id) == OLD  # before: SECOND


async def test_a_new_combo_status_moves_the_change_time(session):
    shop = await _shop(session)
    line = await _stored(session, shop, 4, status="in_transit", promo_kind="bundle")
    await _move_status(
        session, [_posted("delivered", line)], [line], {}, _provenance(shop.id, SECOND)
    )
    await session.commit()
    assert await _time(session, line.id) == SECOND
    got = await session.scalar(select(ShopeeOrderLine.status).where(ShopeeOrderLine.id == line.id))
    assert got == "delivered"
