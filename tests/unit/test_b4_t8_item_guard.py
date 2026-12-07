"""Batch 4 T8 round 3: ``sku:unmapped`` never overwrites an item id an order line already has.

A re-post of a line whose SKU the catalogue does not know yields the one unmapped id; over a
stored ``sku:<label>`` placeholder or a real item id it must keep the stored value (cost lookup,
learned fee rate and product grouping of an already-known order must not move). A genuinely new
line gets ``sku:unmapped``. SQLite; synthetic ids.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select, update

from juli_backend.models.shopee_profit import ShopeeOrderLine
from juli_backend.services.ingest.item_ids import UNMAPPED_ITEM
from juli_backend.services.ingest.schemas import ShopeeOrderLineRow
from juli_backend.services.ingest.writers import write_order_lines
from tests.support.builders import make_tenant
from tests.unit.test_t5_canonical_tables import _provenance

AT = datetime(2026, 10, 1, 9, 0)


def _row(n: int) -> ShopeeOrderLineRow:
    return ShopeeOrderLineRow.model_validate(
        {
            "order_ref": f"{n:032x}",
            "ordered_at": AT,
            "status": "delivered",
            "sku": "NOT-IN-CATALOGUE",
            "qty": 1,
            "original_price": 100_000,
            "deal_price": 100_000,
        }
    )


async def _item_of(session, n: int) -> str:
    row = (
        await session.execute(
            select(ShopeeOrderLine).where(ShopeeOrderLine.order_ref == f"{n:032x}")
        )
    ).scalar_one()
    return row.item_id


async def test_a_genuinely_new_line_with_an_unknown_sku_gets_the_unmapped_id(session):
    _, shop = await make_tenant(session)
    await write_order_lines(session, [_row(1)], None, _provenance(shop.id))
    assert await _item_of(session, 1) == UNMAPPED_ITEM


async def test_a_new_line_gets_the_unmapped_id_whatever_its_status(session):
    """The Postgres gateway test posts a refunded_accepted line with a SKU label and no item id:
    the status never changes the item id (new line: ``sku:unmapped``, label kept in the sku
    column)."""
    _, shop = await make_tenant(session)
    for n, status in ((11, "delivered"), (12, "refunded_accepted")):
        row = _row(n).model_copy(update={"status": status})
        await write_order_lines(session, [row], None, _provenance(shop.id))
        assert await _item_of(session, n) == UNMAPPED_ITEM


async def _repost_over(session, stored_item: str) -> str:
    _, shop = await make_tenant(session)
    await write_order_lines(session, [_row(2)], None, _provenance(shop.id))
    await session.execute(
        update(ShopeeOrderLine)
        .where(ShopeeOrderLine.order_ref == f"{2:032x}")
        .values(item_id=stored_item)
    )
    await session.commit()
    await write_order_lines(session, [_row(2)], None, _provenance(shop.id))
    await session.commit()
    return await _item_of(session, 2)


async def test_a_stored_sku_label_placeholder_survives_a_repost(session):
    assert await _repost_over(session, "sku:NOT-IN-CATALOGUE") == "sku:NOT-IN-CATALOGUE"


async def test_a_stored_real_item_id_survives_a_repost(session):
    assert await _repost_over(session, "1234567890") == "1234567890"


async def _status_after(session, first: str, second: str, n: int = 7) -> str | None:
    _, shop = await make_tenant(session)
    row = _row(n)
    for status in (first, second):
        post = [row.model_copy(update={"status": status})]
        await write_order_lines(session, post, None, _provenance(shop.id))
    await session.commit()
    query = select(ShopeeOrderLine).where(ShopeeOrderLine.order_ref == f"{n:032x}")
    stored = (await session.execute(query)).scalar_one()
    return stored.status


async def test_a_delivered_line_is_not_lowered_by_an_equal_rank_in_transit_repost(session):
    assert await _status_after(session, "delivered", "in_transit") == "delivered"


async def test_a_delivered_line_is_not_lowered_by_a_pending_or_unknown_repost(session):
    assert await _status_after(session, "delivered", "pending") == "delivered"
    assert await _status_after(session, "delivered", "no such status text", 8) == "delivered"


async def test_a_status_still_moves_forward_and_a_delivered_line_can_be_refunded(session):
    assert await _status_after(session, "in_transit", "delivered") == "delivered"
    assert await _status_after(session, "delivered", "returned", 9) == "returned"
