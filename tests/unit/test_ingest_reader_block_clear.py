"""B3: an accepted extension ingest clears the blocked reader of its dataset (t2-backend).

ETL-R2: the gateway clears nothing inline. The committed post emits ``shop.ingested`` with
``connector_read``; the chain's ``facts`` step clears the blocks. Each test runs the real
emitted events through ``shop_chain.apply_facts``.
"""

from __future__ import annotations

from datetime import datetime

from juli_backend.models.shopee_connector import ShopeeConnectorState
from juli_backend.services.ingest import events
from juli_backend.workers import shop_chain
from tests.unit.test_ingest_gateway import _body, _ingest, _shopee_tenant, _source_row

BLOCKS_AT = datetime(2026, 10, 12, 0, 0)
BLOCK = {"section": "phan_tich_ban_hang", "reason": "password_recheck", "readers": ["traffic"]}
OTHER = {"section": "seller_centre", "reason": "login", "readers": ["orders"]}


async def _blocked(session, shop, blocks):
    session.add(
        ShopeeConnectorState(shop_id=shop.id, reader_blocks=blocks, reader_blocks_at=BLOCKS_AT)
    )
    await session.flush()


async def _blocks(session, shop):
    row = await session.get(ShopeeConnectorState, shop.id)
    await session.refresh(row)
    return row.reader_blocks


async def _facts_step(session, shop) -> list[events.ShopIngested]:
    """The chain's facts step on the events the ingests emitted (taken off the session)."""
    emitted = events.take_pending(session)
    await shop_chain.apply_facts(session, shop.id, emitted)
    await session.flush()
    return emitted


async def test_an_extension_ingest_of_the_readers_dataset_clears_it(session):
    _, shop = await _shopee_tenant(session)
    await _blocked(session, shop, [BLOCK, OTHER])
    rows = [_source_row("psd_label_product_card")]
    await _ingest(session, shop, "traffic_overview", _body(rows))
    assert await _blocks(session, shop) == [BLOCK, OTHER], "ingest itself clears nothing"
    emitted = await _facts_step(session, shop)
    assert [(e.dataset, e.connector_read) for e in emitted] == [("traffic_overview", True)]
    assert await _blocks(session, shop) == [OTHER]


async def test_a_duplicate_with_a_later_capture_clears_too(session):
    _, shop = await _shopee_tenant(session)
    rows = [_source_row("psd_label_product_card")]
    await _ingest(session, shop, "traffic_overview", _body(rows))
    await _facts_step(session, shop)  # the first post's chain ran before the block
    await _blocked(session, shop, [BLOCK])
    again = await _ingest(
        session, shop, "traffic_overview", _body(rows, captured_at="2026-10-12T09:45:00+07:00")
    )
    assert again.duplicate is True
    emitted = await _facts_step(session, shop)
    assert [(e.changed, e.connector_read) for e in emitted] == [(False, True)]
    assert await _blocks(session, shop) == []


async def test_a_capture_before_the_block_or_another_dataset_leaves_it(session):
    _, shop = await _shopee_tenant(session)
    await _blocked(session, shop, [BLOCK])
    rows = [_source_row("psd_label_product_card")]
    old = _body(rows, captured_at="2026-10-11T09:30:00+07:00")
    await _ingest(session, shop, "traffic_overview", old)
    assert [e.connector_read for e in await _facts_step(session, shop)] == [True]
    assert await _blocks(session, shop) == [BLOCK]


async def test_a_shop_without_a_state_row_gets_none_created(session):
    _, shop = await _shopee_tenant(session)
    await _ingest(session, shop, "traffic_overview", _body([_source_row("psd_label_product_card")]))
    assert [e.connector_read for e in await _facts_step(session, shop)] == [True]
    assert await session.get(ShopeeConnectorState, shop.id) is None
