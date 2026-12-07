"""Batch 6 T6-C (B6-6b) on real Postgres, as the runtime role (``juli_app``) under RLS.

The ordering risk: after the deploy the writer stores hashed refs, so a TikTok sync that runs
BEFORE the bulk re-key must not insert a hashed twin of a raw-keyed order.

- sync-before-rekey: a shop holds raw-keyed rows (the pre-batch-6 writer); a sync of one of
  those orders re-keys it first, under the shop's re-key lock, then writes: no duplicate;
- the bulk re-key then moves the rest; row counts are equal before and after, no order is
  stored twice, and a second run is a no-op;
- a sync that starts while the bulk re-key holds the shop's lock waits for it and then
  writes onto the hashed key (no duplicate).

Synthetic tenants and payloads only."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import text

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.services.ingest import order_ref as refs
from juli_backend.services.ingest import tiktok_canonical as tc
from juli_backend.services.ingest import tiktok_order_ref_rekey as rk
from tests.integration.test_ingest_two_tenant import juli_app_session
from tests.support.postgres import requires_postgres

pytestmark = [requires_postgres, pytest.mark.timeout(300)]

CREATED = 1_790_000_000
DAY = date(2026, 9, 21)


@pytest.fixture(autouse=True)
def _order_ref_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(refs.ENV_MASTER, "pg-test-order-ref-master-key-b6x2")


async def _no_days(session, shop_id, days) -> None:
    return None


def _order(order_id: str, status: str = "COMPLETED") -> dict:
    return {
        "id": order_id,
        "status": status,
        "create_time": CREATED,
        "paid_time": CREATED + 60,
        "payment": {"currency": "VND"},
        "line_items": [
            {
                "id": f"{order_id}1",
                "product_id": "p1",
                "sku_id": "s1",
                "original_price": "100000",
                "sale_price": "90000",
                "seller_discount": "10000",
                "platform_discount": "0",
                "currency": "VND",
            }
        ],
    }


def _seed_silver(owner_engine, shop: uuid.UUID, order_ids: list[str]) -> None:
    created = datetime.fromtimestamp(CREATED, tz=UTC).replace(tzinfo=None)
    with owner_engine.begin() as conn:
        for oid in order_ids:
            conn.execute(
                text(
                    "INSERT INTO silver.orders (id, shop_id, tiktok_order_id, status, "
                    "total_amount, currency, tiktok_created_at, update_time) VALUES "
                    "(:id, :shop, :oid, 'COMPLETED', 1, 'VND', :at, :at)"
                ),
                {"id": str(uuid.uuid4()), "shop": str(shop), "oid": oid, "at": created},
            )


async def _legacy(shop: uuid.UUID, order_ids: list[str]) -> None:
    """Rows as the pre-batch-6 writer left them: keyed by the RAW order id."""
    ref_of = refs.tiktok_ref_fn(shop)
    async with juli_app_session() as session:
        async with with_shop_scope(session, shop):
            await tc.apply_orders(session, shop, [_order(i) for i in order_ids], days_fn=_no_days)
            for oid in order_ids:
                await session.execute(
                    text(
                        "UPDATE public.order_lines SET order_ref = :raw, raw_payload_id = NULL "
                        "WHERE shop_id = :shop AND platform = 'tiktok' AND order_ref = :ref"
                    ),
                    {"raw": oid, "shop": str(shop), "ref": ref_of(oid)},
                )
        await session.commit()


async def _refs(shop: uuid.UUID, order_ids: list[str]) -> dict[str, int]:
    """order_ref -> line count, for these orders' raw ids and hashes."""
    ref_of = refs.tiktok_ref_fn(shop)
    wanted = [*order_ids, *(ref_of(i) for i in order_ids)]
    async with juli_app_session() as session:
        async with with_shop_scope(session, shop):
            rows = await session.execute(
                text(
                    "SELECT order_ref, count(*) FROM public.order_lines WHERE shop_id = :shop "
                    "AND platform = 'tiktok' AND order_ref = ANY(:refs) GROUP BY order_ref"
                ),
                {"shop": str(shop), "refs": wanted},
            )
            return {str(r): int(n) for r, n in rows}


async def _sync(shop: uuid.UUID, orders: list[dict]) -> tc.CanonicalApplyResult:
    async with juli_app_session() as session:
        async with with_shop_scope(session, shop):
            sync = tc.TikTokCanonicalSync(session, shop, days_fn=_no_days)
            result = await sync.on_orders(orders)
        await session.commit()
    return result


async def _rekey(shop: uuid.UUID) -> rk.RekeyResult:
    async with juli_app_session() as session:
        async with with_shop_scope(session, shop):
            result = await rk.rekey_shop(session, shop)
        await session.commit()
    return result


async def test_a_sync_before_the_rekey_never_stores_a_hashed_twin(two_tenants, owner_engine):
    shop = two_tenants[0].shop_id
    prefix = f"5{uuid.uuid4().int % 10**12:012d}"
    one, two = f"{prefix}01", f"{prefix}02"
    ref_of = refs.tiktok_ref_fn(shop)
    _seed_silver(owner_engine, shop, [one, two])
    await _legacy(shop, [one, two])
    assert await _refs(shop, [one, two]) == {one: 1, two: 1}

    # the deploy's first poll runs before the bulk re-key
    result = await _sync(shop, [_order(one, "CANCELLED")])

    assert result.failed == 0
    assert await _refs(shop, [one, two]) == {ref_of(one): 1, two: 1}

    # then the bulk re-key: complete, balanced, no duplicate; a re-run is a no-op
    first = await _rekey(shop)
    second = await _rekey(shop)

    assert await _refs(shop, [one, two]) == {ref_of(one): 1, ref_of(two): 1}
    assert first.balanced and first.before == first.after
    assert first.tables["order_lines"].rekeyed >= 1
    assert second.tables == {} and second.after == first.after
    async with juli_app_session() as session:
        async with with_shop_scope(session, shop):
            assert await rk.duplicate_orders(session, shop, ref_of) == 0


async def test_a_sync_during_the_bulk_rekey_waits_for_its_lock(two_tenants, owner_engine):
    shop = two_tenants[1].shop_id
    prefix = f"4{uuid.uuid4().int % 10**12:012d}"
    one = f"{prefix}01"
    ref_of = refs.tiktok_ref_fn(shop)
    _seed_silver(owner_engine, shop, [one])
    await _legacy(shop, [one])

    async with juli_app_session() as bulk:
        async with with_shop_scope(bulk, shop):
            await rk.rekey_shop(bulk, shop)  # holds the shop's lock, not committed yet
            racing = asyncio.create_task(_sync(shop, [_order(one, "CANCELLED")]))
            await asyncio.sleep(1.0)
            assert not racing.done()  # the sync's guard waits on the lock
        await bulk.commit()
    result = await asyncio.wait_for(racing, timeout=60)

    assert result.failed == 0
    assert await _refs(shop, [one]) == {ref_of(one): 1}
