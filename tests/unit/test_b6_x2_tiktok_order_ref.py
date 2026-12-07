"""Batch 6 T6-C (B6-6a/b/c): TikTok canonical rows are keyed by the keyed hash, carry a
``raw_payload_id``, and the stored raw-keyed rows are re-keyed (SQLite; the Postgres
sync-before-rekey case is ``tests/integration/test_b6_x2_rekey_pg.py``).

Synthetic payloads only: no real shop, order or amount."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import func, select

from juli_backend.models.ingest import IngestRawPayload
from juli_backend.models.models import BronzeOrderRawPayload, Order
from juli_backend.models.order_costs import ORDER_LEVEL, OrderFinanceTransaction
from juli_backend.models.shopee_profit import ShopeeOrderIncome, ShopeeOrderLine
from juli_backend.services.ingest import order_ref as refs
from juli_backend.services.ingest import tiktok_canonical as tc
from juli_backend.services.ingest import tiktok_order_ref_rekey as rk
from tests.support.builders import make_tenant

CREATED = 1_790_000_000
DAY = date(2026, 9, 21)
ID1, ID2, ID3 = "900000000000000101", "900000000000000102", "900000000000000103"


@pytest.fixture(autouse=True)
def _key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(refs.ENV_MASTER, "unit-test-order-ref-master-key-b6x2")


async def _no_days(session, shop_id, days) -> None:
    return None


def _order(order_id: str, status: str = "COMPLETED", **over: Any) -> dict[str, Any]:
    order: dict[str, Any] = {
        "id": order_id,
        "status": status,
        "create_time": CREATED,
        "update_time": CREATED + 3600,
        "paid_time": CREATED + 60,
        "payment": {"currency": "VND"},
        "line_items": [
            {
                "id": f"{order_id}1",
                "product_id": "700000000000000001",
                "sku_id": "600000000000000001",
                "seller_sku": "SYN-A",
                "original_price": "200000",
                "sale_price": "170000",
                "seller_discount": "20000",
                "platform_discount": "10000",
                "currency": "VND",
            }
        ],
    }
    order.update(over)
    return order


def _ref(shop, order_id: str) -> str:
    return refs.tiktok_ref_fn(shop.id)(order_id)


async def _lines(session) -> list[ShopeeOrderLine]:
    stmt = select(ShopeeOrderLine).execution_options(populate_existing=True)
    return list((await session.execute(stmt)).scalars())


async def _settlements(session) -> list[ShopeeOrderIncome]:
    stmt = select(ShopeeOrderIncome).execution_options(populate_existing=True)
    return list((await session.execute(stmt)).scalars())


async def _silver(session, shop, *order_ids: str) -> None:
    for i in order_ids:
        session.add(
            Order(
                shop_id=shop.id,
                tiktok_order_id=i,
                status="COMPLETED",
                total_amount=Decimal("1"),
                currency="VND",
                tiktok_created_at=datetime.fromtimestamp(CREATED, UTC).replace(tzinfo=None),
                update_time=datetime.fromtimestamp(CREATED, UTC).replace(tzinfo=None),
            )
        )
    await session.flush()


async def _finance(session, shop, order_id: str) -> None:
    session.add(
        OrderFinanceTransaction(
            shop_id=shop.id,
            tiktok_order_id=order_id,
            tiktok_sku_id="600000000000000001",
            statement_id="st-1",
            currency="VND",
            quantity=1,
            settlement_amount=Decimal("150000"),
            subtotal_before_discount_amount=Decimal("200000"),
            order_create_time=datetime(2026, 9, 21, 14, 13, 20),
            fetched_at=datetime(2026, 9, 30, 1, 5),
        )
    )
    session.add(
        OrderFinanceTransaction(
            shop_id=shop.id,
            tiktok_order_id=order_id,
            tiktok_sku_id=ORDER_LEVEL,
            statement_id=ORDER_LEVEL,
            currency="VND",
            settlement_amount=Decimal("150000"),
            order_create_time=datetime(2026, 9, 21, 14, 13, 20),
            fetched_at=datetime(2026, 9, 30, 1, 5),
        )
    )
    await session.flush()


async def _legacy_rows(session, shop, *order_ids: str) -> None:
    """The pre-batch-6 state: rows written by the old writer under the RAW order id."""
    import os

    saved = os.environ.get(refs.ENV_MASTER)
    await tc.apply_orders(session, shop.id, [_order(i) for i in order_ids], days_fn=_no_days)
    # move the freshly hashed rows back to their raw id (what the old writer stored)
    for model in (ShopeeOrderLine, ShopeeOrderIncome):
        for row in (await session.execute(select(model))).scalars():
            raw = {_ref(shop, i): i for i in order_ids}.get(row.order_ref)
            if raw is not None:
                row.order_ref = raw
                row.raw_payload_id = None
    await session.flush()
    assert saved == os.environ.get(refs.ENV_MASTER)


# -- B6-6a: hashed ref, no raw id -------------------------------------------------------------


async def test_a_synced_order_is_stored_under_its_keyed_hash_only(session) -> None:
    _, shop = await make_tenant(session, platform="tiktok")
    await _finance(session, shop, ID1)

    await tc.apply_orders(session, shop.id, [_order(ID1)], days_fn=_no_days)

    lines, settlements = await _lines(session), await _settlements(session)
    assert {r.order_ref for r in lines} == {_ref(shop, ID1)}
    assert [r.order_ref for r in settlements] == [_ref(shop, ID1)]
    stored = [str(getattr(r, c.key)) for r in [*lines, *settlements] for c in r.__table__.columns]
    payloads = (await session.execute(select(IngestRawPayload.payload))).scalars().all()
    assert not [v for v in stored if ID1 in v]
    assert not [p for p in payloads if ID1 in str(p)]


async def test_without_a_master_key_nothing_is_written_and_it_is_counted(
    session, monkeypatch
) -> None:
    _, shop = await make_tenant(session, platform="tiktok")
    monkeypatch.delenv(refs.ENV_MASTER)

    result = await tc.apply_orders(session, shop.id, [_order(ID1)], days_fn=_no_days)
    settled = await tc.apply_settlements(session, shop.id, order_ids=[ID1], days_fn=_no_days)

    assert (result.failed, result.lines_written) == (1, 0)
    assert settled.failed == 1
    assert await _lines(session) == []


# -- B6-6c: raw_payload_id + capture time -----------------------------------------------------


async def test_rows_carry_a_capture_row_and_a_rerun_reuses_it(session) -> None:
    _, shop = await make_tenant(session, platform="tiktok")
    await _finance(session, shop, ID1)

    first = await tc.apply_orders(session, shop.id, [_order(ID1)], days_fn=_no_days)
    again = await tc.apply_orders(session, shop.id, [_order(ID1)], days_fn=_no_days)

    (line,) = await _lines(session)
    (settlement,) = await _settlements(session)
    assert line.raw_payload_id is not None and settlement.raw_payload_id is not None
    capture = await session.get(IngestRawPayload, line.raw_payload_id)
    assert (capture.platform, capture.dataset, capture.source) == (
        "tiktok",
        tc.ORDER_CAPTURE_DATASET,
        "api",
    )
    assert capture.payload == {"order_ref": _ref(shop, ID1)}
    assert first.lines_written == 1
    assert (again.lines_written, again.settlements_written, again.days) == (0, 0, set())
    count = (await session.execute(select(func.count()).select_from(IngestRawPayload))).scalar()
    assert count == 2  # one order capture, one statement capture


async def test_an_older_bronze_read_never_overwrites_a_newer_one(session) -> None:
    _, shop = await make_tenant(session, platform="tiktok")
    await tc.apply_orders(session, shop.id, [_order(ID1, "CANCELLED")], days_fn=_no_days)
    session.add(
        BronzeOrderRawPayload(
            shop_id=shop.id,
            tiktok_order_id=ID1,
            ingest_source="targeted_fetch",
            payload=_order(ID1, "IN_TRANSIT"),
            received_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(days=3),
        )
    )
    await session.flush()

    sync = tc.TikTokCanonicalSync(session, shop.id, days_fn=_no_days)
    await sync._remap_from_bronze([ID1])

    assert {r.status for r in await _lines(session)} == {"cancelled"}


# -- B6-6b: the writer's guard (sync before the re-key) and the bulk re-key ---------------------


async def test_a_sync_before_the_rekey_rekeys_what_it_touches_no_duplicate(session) -> None:
    _, shop = await make_tenant(session, platform="tiktok")
    await _finance(session, shop, ID1)
    await _legacy_rows(session, shop, ID1, ID2)
    assert {r.order_ref for r in await _lines(session)} == {ID1, ID2}

    await tc.apply_orders(session, shop.id, [_order(ID1, "CANCELLED")], days_fn=_no_days)

    by_ref = {r.order_ref: r.status for r in await _lines(session)}
    assert by_ref == {_ref(shop, ID1): "cancelled", ID2: "delivered"}  # ID2 waits for the bulk run
    assert [r.order_ref for r in await _settlements(session)] == [_ref(shop, ID1)]


async def test_the_bulk_rekey_is_complete_balanced_and_idempotent(session) -> None:
    _, shop = await make_tenant(session, platform="tiktok")
    await _silver(session, shop, ID1, ID2)
    await _finance(session, shop, ID1)
    await _legacy_rows(session, shop, ID1, ID2)
    before = await rk.row_counts(session, shop.id)

    first = await rk.rekey_shop(session, shop.id)
    second = await rk.rekey_shop(session, shop.id)

    assert {r.order_ref for r in await _lines(session)} == {_ref(shop, ID1), _ref(shop, ID2)}
    assert [r.order_ref for r in await _settlements(session)] == [_ref(shop, ID1)]
    assert first.before == before == first.after and first.balanced
    assert first.tables["order_lines"].rekeyed == 2
    assert second.tables == {} and second.hashed == 2 and second.after == before
    assert await rk.duplicate_orders(session, shop.id, refs.tiktok_ref_fn(shop.id)) == 0


async def test_a_twin_keeps_the_hashed_row_and_counts_the_merge(session) -> None:
    _, shop = await make_tenant(session, platform="tiktok")
    await _silver(session, shop, ID1)
    await _legacy_rows(session, shop, ID1)
    raw_line = (await _lines(session))[0]
    session.add(
        ShopeeOrderLine(
            **{
                c.key: getattr(raw_line, c.key)
                for c in ShopeeOrderLine.__table__.columns
                if c.key not in {"id", "order_ref", "created_at", "updated_at"}
            },
            order_ref=_ref(shop, ID1),
        )
    )
    await session.flush()

    result = await rk.rekey_shop(session, shop.id)

    assert [r.order_ref for r in await _lines(session)] == [_ref(shop, ID1)]
    assert result.tables["order_lines"].merged == 1 and result.balanced
    assert result.after["order_lines"] == result.before["order_lines"] - 1


async def test_an_orphan_ref_is_counted_and_never_rewritten(session) -> None:
    _, shop = await make_tenant(session, platform="tiktok")
    await _silver(session, shop, ID1)
    await _legacy_rows(session, shop, ID1, ID3)  # ID3 has no silver/finance/bronze row

    result = await rk.rekey_shop(session, shop.id)

    assert {r.order_ref for r in await _lines(session)} == {_ref(shop, ID1), ID3}
    assert result.orphans == 1


def test_classify_uses_recomputation_not_the_ref_shape() -> None:
    ref_of = refs.tiktok_ref_fn(uuid.UUID(int=7))
    hex_raw = "a" * 32  # a raw id that LOOKS like a hash is still raw
    stored = {hex_raw, ref_of("1"), "999"}

    plan = rk.classify(stored, {hex_raw, "1"}, ref_of)

    assert (plan.raw, plan.hashed, plan.orphans) == ([hex_raw], 1, 1)


async def test_reconcile_finds_no_gap_for_keyed_rows(session) -> None:
    _, shop = await make_tenant(session, platform="tiktok")
    await _silver(session, shop, ID1)
    await _finance(session, shop, ID1)
    await tc.apply_orders(session, shop.id, [_order(ID1)], days_fn=_no_days)

    queue = tc.InMemoryRefetchQueue()
    result = await tc.reconcile_shop(
        session, shop.id, start=DAY, end=DAY, queue=queue, days_fn=_no_days
    )

    assert (result.remapped, result.queued, result.settlements_written) == (0, 0, 0)
    assert result.gap_days == {}
