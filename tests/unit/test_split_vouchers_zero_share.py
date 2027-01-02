"""GAP-split-vouchers-zero-share-bump (#2550 verify F1, S1 under D684): a voucher share that rounds
to 0 writes nothing. Before, the UPDATE wrote 0 over the stored 0 and still stamped updated_at (a
false change for EG-8b) and counted the line as filled."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import select, update

from juli_backend.models.shopee_profit import ShopeeOrderLine
from juli_backend.services.ingest.income import split_order_vouchers
from tests.support.shopee_analytics import _line
from tests.unit.test_shopee_file_datasets import _shop

OLD = datetime(2026, 1, 1, 0, 0)  # no write stamps this: "kept" = still this
STAMP = datetime(2026, 11, 7, 9, 0)
DAY = date(2026, 10, 1)


def _provenance(shop_id) -> dict:
    return {
        "shop_id": shop_id, "platform": "shopee", "source": "extension", "source_rank": 2,
        "source_version": "0.3.54", "raw_payload_id": None, "updated_at": STAMP,
    }  # fmt: skip


async def _order(session, shop, n: int) -> list[ShopeeOrderLine]:
    """Two equal Connector lines of one order, voucher shares 0, aged to OLD."""
    lines = []
    for line_no in (0, 1):
        line = _line(shop.id, n, DAY, f"S{line_no}", sku_only=False)
        line.line_no, line.source = line_no, "extension"
        lines.append(line)
    session.add_all(lines)
    await session.commit()
    ids = [line.id for line in lines]
    await session.execute(
        update(ShopeeOrderLine).where(ShopeeOrderLine.id.in_(ids)).values(updated_at=OLD)
    )
    await session.commit()
    return lines


async def _stored(session, line_id):
    got = (
        await session.execute(
            select(ShopeeOrderLine.shop_voucher_share, ShopeeOrderLine.updated_at).where(
                ShopeeOrderLine.id == line_id
            )
        )
    ).one()
    return got[0], got[1].replace(tzinfo=None)


async def test_a_zero_share_keeps_the_line_and_is_not_counted(session):
    shop = await _shop(session)
    first, last = await _order(session, shop, 11)
    # 0.01 over two equal lines: largest-remainder cents (split_amount) gives the cent to the
    # earlier line on a tie; the last line's share is 0
    row = SimpleNamespace(
        order_ref=first.order_ref, order_shop_voucher=Decimal("0.01"), order_platform_voucher=None
    )
    filled = await split_order_vouchers(session, [row], _provenance(shop.id))
    await session.commit()
    assert filled == 1  # before: 2
    assert await _stored(session, first.id) == (Decimal("0.01"), STAMP)
    assert await _stored(session, last.id) == (Decimal(0), OLD)  # before #2561: updated_at moved


async def test_non_zero_shares_are_written_and_move_the_change_time(session):
    shop = await _shop(session)
    first, last = await _order(session, shop, 12)
    row = SimpleNamespace(
        order_ref=first.order_ref, order_shop_voucher=Decimal(2_000), order_platform_voucher=None
    )
    filled = await split_order_vouchers(session, [row], _provenance(shop.id))
    await session.commit()
    assert filled == 2
    assert await _stored(session, first.id) == (Decimal(1_000), STAMP)
    assert await _stored(session, last.id) == (Decimal(1_000), STAMP)
