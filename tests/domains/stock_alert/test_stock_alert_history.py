"""Part S: the stock history written on ``item_snapshot`` ingest (SQLite, the Connector body)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select

from juli_backend.models.stock_alert import ShopeeStockHistory
from juli_backend.services import ingest as svc
from juli_backend.services.ingest import events
from juli_backend.workers import shop_chain
from tests.support.builders import make_tenant
from tests.support.consent import grant_service_consent

CONTRACT = Path(__file__).resolve().parents[3] / "tests/fixtures/web_parity/connector_contract"
READ_AT = datetime(2026, 11, 3, 5, 0)


def _body() -> svc.IngestBody:
    raw = json.loads((CONTRACT / "item_snapshot.body.json").read_text("utf-8"))
    return svc.IngestBody.model_validate(raw)


async def _ingest(session, shop, body=None):
    """Post the read, then run the shop's chain ``facts`` step on what the post emitted (ETL-R2:
    the history is written by the chain, the gateway only emits ``shop.ingested``)."""
    out = await svc.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset="item_snapshot",
        body=body or _body(),
        token_id=None,
        now=READ_AT,
    )
    await shop_chain.apply_facts(session, shop.id, events.take_pending(session))
    return out


async def test_each_variation_read_is_stored_once(session):
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await grant_service_consent(session, shop.id)
    await _ingest(session, shop)
    rows = (
        (
            await session.execute(
                select(ShopeeStockHistory).where(ShopeeStockHistory.shop_id == shop.id)
            )
        )
        .scalars()
        .all()
    )
    by_key = {(r.item_id, r.variation_id): r for r in rows}  # model_id until migration 134
    assert set(by_key) == {
        ("1001", ""),
        ("1001", "5001"),
        ("1001", "5002"),
        ("1002", ""),
        ("1003", ""),
    }
    m = by_key[("1001", "5001")]
    assert (m.sellable, m.available, m.listing_status) == (8, 10, "active")
    assert by_key[("1002", "")].listing_status == "unlisted"
    assert m.read_at == datetime(2026, 11, 3, 3, 0, tzinfo=UTC)  # timestamptz since 134

    # the same read posted again adds nothing
    await _ingest(session, shop, _body().model_copy(update={"source_version": "0.3.19"}))
    again = (
        (
            await session.execute(
                select(ShopeeStockHistory).where(ShopeeStockHistory.shop_id == shop.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(again) == 5
