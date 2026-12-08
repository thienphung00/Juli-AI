"""B7-tiktok-live-gap (D381 / D382): a TikTok COD order has no ``paid_time``, yet it is a
confirmed order. The mapper confirms it at its create time (as Shopee does past "Chờ thanh
toán"), the lines an older mapper left unpaid are re-mapped from bronze, and the affected
days are rebuilt. Synthetic payloads and ids only."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import delete, select, update

from juli_backend.models.models import BronzeOrderRawPayload, Order
from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily
from juli_backend.models.shopee_profit import ShopeeOrderLine
from juli_backend.services.ingest import order_ref as refs
from juli_backend.services.ingest import tiktok_canonical as tc
from juli_backend.services.ingest.tiktok_mapper import map_order
from juli_backend.services.shopee_analytics import materialize
from juli_backend.services.shopee_analytics.engine import Catalog, RawLine, to_shop_lines
from tests.support.builders import make_tenant
from tests.unit.test_tiktok_canonical_apply import CREATED, DAY, _Days, _lines, _order
from tests.unit.test_w3_t1_tiktok_layer4 import D1, seed_tiktok_shop

SHOP = uuid.UUID("00000000-0000-4000-8000-0000000000d7")


def _mapped(**over: Any) -> list[Any]:
    order = _order(**over)
    if over.get("paid_time", 1) is None:
        del order["paid_time"]
    return list(map_order(order, shop_id=SHOP).lines)


@pytest.fixture(autouse=True)
def _order_ref_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(refs.ENV_MASTER, "unit-test-order-ref-master-key-0001")


# ---------------------------------------------------------------------------- the mapper
def test_a_cod_order_in_transit_with_no_paid_time_is_confirmed_at_its_create_time() -> None:
    lines = _mapped(status="IN_TRANSIT", paid_time=None)
    assert {ln.status for ln in lines} == {"in_transit"}
    assert {ln.paid_at.timestamp() for ln in lines} == {float(CREATED)}


@pytest.mark.parametrize(
    "status", ["AWAITING_SHIPMENT", "AWAITING_COLLECTION", "DELIVERED", "ON_HOLD"]
)
def test_every_status_past_payment_with_no_paid_time_is_confirmed(status: str) -> None:
    # no paid_time past awaiting-payment: paid_at is the create time (D382)
    assert {ln.paid_at.timestamp() for ln in _mapped(status=status, paid_time=None)} == {
        float(CREATED)
    }


@pytest.mark.parametrize("status", ["UNPAID", "AWAITING_PAYMENT", "SOMETHING_NEW"])
def test_an_unpaid_or_unknown_order_with_no_paid_time_stays_unpaid(status: str) -> None:
    assert {ln.paid_at for ln in _mapped(status=status, paid_time=None)} == {None}


def test_cancelled_before_payment_stays_unpaid_and_after_payment_keeps_paid_at() -> None:
    before = _mapped(status="CANCELLED", paid_time=None)
    after = _mapped(status="CANCELLED")  # paid_time stated
    assert {ln.paid_at for ln in before} == {None}
    assert {ln.paid_at.timestamp() for ln in after} == {float(CREATED + 60)}


def test_a_stated_paid_time_is_never_replaced() -> None:
    assert {ln.paid_at.timestamp() for ln in _mapped(status="IN_TRANSIT")} == {float(CREATED + 60)}


def _raw(paid_at: datetime | None) -> RawLine:
    return RawLine(
        order_ref="o", line_no=0, ordered_at=datetime(2026, 9, 21), paid_at=paid_at,
        status="in_transit", item_id="i", sku="s", variation_sku=None, qty=1,
        original_price=Decimal(100), deal_price=Decimal(100), shop_voucher_share=Decimal(0),
        bundle_discount=Decimal(0), promo_kind="none", voucher_code=None, affiliate=False,
        commission=None, fee_fixed=None, fee_service=None, fee_payment=None,
        fee_other=None, buyer_shipping_fee=None, bank_promo=None, ad_attributed=None,
    )  # fmt: skip


def test_the_shared_engine_is_unchanged_and_now_keeps_the_confirmed_cod_line() -> None:
    """The engine still drops a never-paid line (so no Shopee number moves); the TikTok COD line
    now carries a paid_at, so it is kept."""
    line = _mapped(status="IN_TRANSIT", paid_time=None)[0]
    catalog = Catalog()
    assert len(to_shop_lines([_raw(None)], catalog)) == 0
    assert len(to_shop_lines([_raw(line.paid_at)], catalog)) == 1


# ---------------------------------------------------------------------------- the re-map
async def _seed_cod_order(session, shop, order_id: str) -> str:
    """A bronze payload of a COD order, and the line an OLDER mapper stored for it (no paid_at)."""
    at = datetime(2026, 9, 21, 14, 13, 20)
    session.add(
        Order(
            shop_id=shop.id,
            tiktok_order_id=order_id,
            status="IN_TRANSIT",
            total_amount=Decimal("1"),
            currency="VND",
            tiktok_created_at=at,
            update_time=at,
        )
    )
    payload = _order(order_id, status="IN_TRANSIT")
    del payload["paid_time"]
    session.add(
        BronzeOrderRawPayload(
            shop_id=shop.id,
            ingest_source="targeted_fetch",
            payload=payload,
            tiktok_order_id=order_id,
            received_at=datetime(2026, 9, 22, 1, 0),
        )
    )
    await session.flush()
    return refs.tiktok_ref_fn(shop.id)(order_id)


async def test_reconcile_remaps_the_unpaid_lines_an_older_mapper_stored(session) -> None:
    _, shop = await make_tenant(session, platform="tiktok")
    ref = await _seed_cod_order(session, shop, "900000000000000011")
    await tc.apply_orders(
        session,
        shop.id,
        [_order("900000000000000011")],
        days_fn=_Days(),
        captured={"900000000000000011": datetime(2026, 9, 21, tzinfo=UTC)},
    )
    await session.execute(  # the state prod holds: an older version, no paid_at, same ref
        update(ShopeeOrderLine)
        .where(ShopeeOrderLine.order_ref == ref)
        .values(paid_at=None, source_version="tiktok:order/202309")
    )
    days = _Days()

    result = await tc.reconcile_shop(
        session, shop.id, start=DAY, end=DAY, queue=tc.InMemoryRefetchQueue(), days_fn=days
    )

    rows = [r for r in await _lines(session) if r.order_ref == ref]
    assert result.unpaid_remapped == 1
    assert rows and all(r.paid_at is not None for r in rows)
    assert {r.source_version for r in rows} == {tc.ORDER_SOURCE_VERSION}
    assert DAY in days.touched  # the day is queued for rebuild


async def test_a_still_unpaid_order_is_remapped_once_not_every_night(session) -> None:
    _, shop = await make_tenant(session, platform="tiktok")
    ref = await _seed_cod_order(session, shop, "900000000000000012")
    payload = (await session.execute(select(BronzeOrderRawPayload))).scalars().one()
    payload.payload = {**payload.payload, "status": "UNPAID"}
    await tc.apply_orders(session, shop.id, [payload.payload], days_fn=_Days())
    await session.execute(
        update(ShopeeOrderLine)
        .where(ShopeeOrderLine.order_ref == ref)
        .values(source_version="tiktok:order/202309")
    )

    first = await tc.reconcile_shop(
        session, shop.id, start=DAY, end=DAY, queue=tc.InMemoryRefetchQueue(), days_fn=_Days()
    )
    second = await tc.reconcile_shop(
        session, shop.id, start=DAY, end=DAY, queue=tc.InMemoryRefetchQueue(), days_fn=_Days()
    )

    assert (first.unpaid_remapped, second.unpaid_remapped) == (1, 0)
    assert all(r.paid_at is None for r in await _lines(session))


# ---------------------------------------------------------------------------- materialize
async def test_a_rebuild_after_the_remap_changes_line_orders(session) -> None:
    shop = await seed_tiktok_shop(session)
    await materialize.backfill_shop(session, shop.id)
    day = (
        await session.execute(
            select(ShopeeShopMetricsDaily).where(
                ShopeeShopMetricsDaily.shop_id == shop.id, ShopeeShopMetricsDaily.day == D1
            )
        )
    ).scalar_one()
    before = day.line_orders
    victim = (
        await session.execute(
            select(ShopeeOrderLine)
            .where(ShopeeOrderLine.shop_id == shop.id, ShopeeOrderLine.day == D1)
            .limit(1)
        )
    ).scalar_one()
    await session.execute(
        update(ShopeeOrderLine)
        .where(ShopeeOrderLine.order_ref == victim.order_ref)
        .values(paid_at=None)
    )
    await materialize.rebuild_days(session, shop.id, [D1])
    await session.refresh(day)
    assert day.line_orders == before - 1
    await session.execute(  # the remap sets paid_at again
        update(ShopeeOrderLine)
        .where(ShopeeOrderLine.order_ref == victim.order_ref)
        .values(paid_at=victim.ordered_at)
    )
    await materialize.after_ingest(
        session, shop.id, platform="tiktok", dataset="order_lines", start=D1, end=D1
    )
    await session.refresh(day)
    assert day.line_orders == before


async def test_a_failed_inline_rebuild_leaves_the_day_queued_for_rebuild_outdated(
    session, monkeypatch, caplog
) -> None:
    shop = await seed_tiktok_shop(session)
    await materialize.backfill_shop(session, shop.id)
    assert await materialize.outdated_days(session, shop.id) == []

    async def broken(*_a: Any, **_k: Any) -> int:
        raise RuntimeError("boom")

    monkeypatch.setattr(materialize, "rebuild_days", broken)
    with caplog.at_level(logging.WARNING):
        await materialize.after_ingest(
            session, shop.id, platform="tiktok", dataset="order_lines", start=D1, end=D1
        )
    assert D1 in await materialize.outdated_days(session, shop.id)
    monkeypatch.undo()
    assert await materialize.rebuild_outdated(session, shop.id) >= 1
    assert D1 not in await materialize.outdated_days(session, shop.id)


async def test_a_successful_inline_rebuild_clears_the_mark(session) -> None:
    shop = await seed_tiktok_shop(session)
    await materialize.backfill_shop(session, shop.id)
    await materialize.after_ingest(
        session, shop.id, platform="tiktok", dataset="order_lines", start=D1, end=D1 + timedelta(1)
    )
    assert await materialize.outdated_days(session, shop.id) == []


async def test_an_old_unpaid_line_with_no_bronze_is_queued_for_refetch(session) -> None:
    """The poll keeps no bronze: such an order is re-fetched by id (the gap path's queue)."""
    _, shop = await make_tenant(session, platform="tiktok")
    order_id = "900000000000000021"
    ref = await _seed_cod_order(session, shop, order_id)
    await session.execute(delete(BronzeOrderRawPayload))
    await tc.apply_orders(
        session, shop.id, [_order(order_id, status="IN_TRANSIT")], days_fn=_Days()
    )
    await session.execute(
        update(ShopeeOrderLine)
        .where(ShopeeOrderLine.order_ref == ref)
        .values(paid_at=None, source_version="tiktok:order/202309")
    )
    queue = tc.InMemoryRefetchQueue()

    first = await tc.reconcile_shop(
        session, shop.id, start=DAY, end=DAY, queue=queue, days_fn=_Days()
    )
    second = await tc.reconcile_shop(
        session, shop.id, start=DAY, end=DAY, queue=queue, days_fn=_Days()
    )

    assert queue.ids[shop.id] == {order_id}
    assert (first.unpaid_remapped, first.unpaid_queued, second.unpaid_queued) == (0, 1, 0)
    # the queued id is re-fetched through the new mapper and is then confirmed
    payload = _order(order_id, status="IN_TRANSIT")
    del payload["paid_time"]
    sync = tc.TikTokCanonicalSync(session, shop.id, days_fn=_Days())
    await sync.finish(fetch_details=lambda ids: [payload], queue=queue)
    rows = [r for r in await _lines(session) if r.order_ref == ref]
    assert rows and all(r.paid_at is not None for r in rows)
    third = await tc.reconcile_shop(
        session, shop.id, start=DAY, end=DAY, queue=queue, days_fn=_Days()
    )
    assert third.unpaid_queued == 0 and not queue.ids[shop.id]


async def test_a_bronze_remap_is_captured_at_its_received_at(session) -> None:
    _, shop = await make_tenant(session, platform="tiktok")
    ref = await _seed_cod_order(session, shop, "900000000000000022")
    await tc.apply_orders(session, shop.id, [_order("900000000000000022")], days_fn=_Days())
    await session.execute(
        update(ShopeeOrderLine)
        .where(ShopeeOrderLine.order_ref == ref)
        .values(paid_at=None, source_version="tiktok:order/202309")
    )
    seen: dict[str, Any] = {}
    real = tc.apply_orders

    async def spy(*args: Any, **kwargs: Any) -> Any:
        seen.update(kwargs.get("captured") or {})
        return await real(*args, **kwargs)

    setattr(tc, "apply_orders", spy)
    try:
        await tc.reconcile_shop(
            session, shop.id, start=DAY, end=DAY, queue=tc.InMemoryRefetchQueue(), days_fn=_Days()
        )
    finally:
        setattr(tc, "apply_orders", real)
    assert seen["900000000000000022"].replace(tzinfo=None) == datetime(2026, 9, 22, 1, 0)


async def test_a_bronze_payload_older_than_the_stored_read_leaves_the_order_queued(session) -> None:
    _, shop = await make_tenant(session, platform="tiktok")
    order_id = "900000000000000023"
    ref = await _seed_cod_order(session, shop, order_id)
    await tc.apply_orders(session, shop.id, [_order(order_id)], days_fn=_Days())  # read "now"
    await session.execute(
        update(ShopeeOrderLine)
        .where(ShopeeOrderLine.order_ref == ref)
        .values(paid_at=None, source_version="tiktok:order/202309")
    )
    queue = tc.InMemoryRefetchQueue()

    result = await tc.reconcile_shop(
        session, shop.id, start=DAY, end=DAY, queue=queue, days_fn=_Days()
    )

    assert result.unpaid_remapped == 1 and queue.ids[shop.id] == {order_id}


async def test_no_stale_order_is_skipped_across_pages(session, monkeypatch) -> None:
    """More stale orders than one page, some with bronze, some without: every one is handled."""
    monkeypatch.setattr(tc, "REMAP_PAGE", 2)
    _, shop = await make_tenant(session, platform="tiktok")
    ids = [f"9000000000000001{n:02d}" for n in range(7)]
    refs_by_id = {}
    for n, order_id in enumerate(ids):
        refs_by_id[order_id] = await _seed_cod_order(session, shop, order_id)
        if n % 2:  # no bronze: a poll-only order
            await session.execute(
                delete(BronzeOrderRawPayload).where(
                    BronzeOrderRawPayload.tiktok_order_id == order_id
                )
            )
        await tc.apply_orders(
            session,
            shop.id,
            [_order(order_id)],
            days_fn=_Days(),
            captured={order_id: datetime(2026, 9, 21, tzinfo=UTC)},
        )
    await session.execute(
        update(ShopeeOrderLine).values(paid_at=None, source_version="tiktok:order/202309")
    )
    queue = tc.InMemoryRefetchQueue()

    result = await tc.reconcile_shop(
        session, shop.id, start=DAY, end=DAY, queue=queue, days_fn=_Days()
    )

    assert result.unpaid_remapped == 4 and result.unpaid_queued == 3
    assert queue.ids[shop.id] == {ids[1], ids[3], ids[5]}
    stale = [r for r in await _lines(session) if r.paid_at is None]
    assert {r.order_ref for r in stale} == {refs_by_id[i] for i in (ids[1], ids[3], ids[5])}


async def test_a_poison_id_is_dropped_and_the_rest_of_its_batch_is_fetched(session) -> None:
    from juli_backend.integrations.tiktok.exceptions import TikTokAPIError

    _, shop = await make_tenant(session, platform="tiktok")
    good, bad = "900000000000000201", "900000000000000202"
    queue = tc.InMemoryRefetchQueue()
    queue.push(shop.id, [good, bad, "900000000000000203"])
    calls: list[list[str]] = []

    def fetch(batch: list[str]) -> list[dict]:
        calls.append(list(batch))
        if bad in batch:
            raise TikTokAPIError(code=12052, message="invalid order id")
        return [_order(i) for i in batch]

    sync = tc.TikTokCanonicalSync(session, shop.id, days_fn=_Days())
    await sync.finish(fetch_details=fetch, queue=queue)

    assert calls[0] == [good, bad, "900000000000000203"]
    assert [good] in calls and [bad] in calls
    assert not queue.ids[shop.id]  # the poison id is dropped, not re-queued
    assert len({r.order_ref for r in await _lines(session)}) == 2


async def test_a_transient_failure_requeues_every_id(session) -> None:
    from juli_backend.integrations.tiktok.exceptions import RateLimitError

    _, shop = await make_tenant(session, platform="tiktok")
    ids = [f"9000000000000003{n:02d}" for n in range(60)]
    queue = tc.InMemoryRefetchQueue()
    queue.push(shop.id, ids)
    calls: list[int] = []

    def fetch(batch: list[str]) -> list[dict]:
        calls.append(len(batch))
        if len(calls) == 2:
            raise RateLimitError(code=36009002, message="slow down")
        return [_order(i) for i in batch]

    sync = tc.TikTokCanonicalSync(session, shop.id, days_fn=_Days())
    await sync.finish(fetch_details=fetch, queue=queue)

    assert calls == [50, 10]  # no single-id retries on a transient error
    assert queue.ids[shop.id] == set(ids[50:])


async def test_a_transient_failure_during_single_retries_requeues_the_untried(session) -> None:
    from juli_backend.integrations.tiktok.exceptions import TikTokAPIError

    _, shop = await make_tenant(session, platform="tiktok")
    ids = ["900000000000000401", "900000000000000402", "900000000000000403"]
    queue = tc.InMemoryRefetchQueue()
    queue.push(shop.id, ids)

    def fetch(batch: list[str]) -> list[dict]:
        if len(batch) > 1 or batch == [ids[0]]:
            raise TikTokAPIError(code=1, message="bad request")
        raise OSError("network down")

    sync = tc.TikTokCanonicalSync(session, shop.id, days_fn=_Days())
    await sync.finish(fetch_details=fetch, queue=queue)

    assert queue.ids[shop.id] == {ids[1], ids[2]}  # ids[0] dropped alone; the rest retried later


async def test_a_poison_id_at_position_37_is_found_by_bisection_within_two_cycles(session) -> None:
    from juli_backend.integrations.tiktok.exceptions import TikTokAPIError

    _, shop = await make_tenant(session, platform="tiktok")
    ids = [f"9000000000000005{n:02d}" for n in range(50)]
    bad = ids[37]
    queue = tc.InMemoryRefetchQueue()
    queue.push(shop.id, ids)
    cycle_calls: list[int] = []

    def fetch(batch: list[str]) -> list[dict]:
        cycle_calls[-1] += 1
        if bad in batch:
            raise TikTokAPIError(code=1, message="bad request")
        return [_order(i) for i in batch]

    for _ in range(2):
        cycle_calls.append(0)
        sync = tc.TikTokCanonicalSync(session, shop.id, days_fn=_Days())
        await sync.finish(fetch_details=fetch, queue=queue)

    assert cycle_calls[0] <= 1 + tc.BISECT_CALLS_PER_CYCLE  # the cap holds
    assert not queue.ids[shop.id] and not queue.tail[shop.id]  # found and dropped
    assert len({r.order_ref for r in await _lines(session)}) == 49


async def test_a_cycle_that_hits_the_cap_does_not_block_other_queued_ids(session) -> None:
    from juli_backend.integrations.tiktok.exceptions import TikTokAPIError

    _, shop = await make_tenant(session, platform="tiktok")
    ids = [f"9000000000000006{n:02d}" for n in range(50)]
    bad = ids[1]  # sorts first: it would head the queue every cycle
    queue = tc.InMemoryRefetchQueue()
    queue.push(shop.id, ids)
    fetched: list[str] = []

    def fetch(batch: list[str]) -> list[dict]:
        if bad in batch:
            raise TikTokAPIError(code=1, message="bad request")
        fetched.extend(batch)
        return [_order(i) for i in batch]

    sync = tc.TikTokCanonicalSync(session, shop.id, days_fn=_Days())
    await sync.finish(fetch_details=fetch, queue=queue, refetch_limit=50)
    leftover = set(queue.tail[shop.id])
    assert bad in leftover  # still untried: deferred to the tail, not dropped, not at the head
    assert not queue.ids[shop.id]
    late = "900000000000000699"  # a new id queued after the capped cycle
    queue.push(shop.id, [late])
    popped = queue.pop(shop.id, 1)
    assert popped == [late]  # the deferred ids wait behind it


async def test_a_single_failing_id_is_fetched_once_and_logged_with_its_hashed_ref(
    session, caplog
) -> None:
    from juli_backend.integrations.tiktok.exceptions import TikTokAPIError

    _, shop = await make_tenant(session, platform="tiktok")
    bad = "900000000000000701"
    queue = tc.InMemoryRefetchQueue()
    queue.push(shop.id, [bad])
    calls: list[list[str]] = []

    def fetch(batch: list[str]) -> list[dict]:
        calls.append(list(batch))
        raise TikTokAPIError(code=1, message="bad request")

    sync = tc.TikTokCanonicalSync(session, shop.id, days_fn=_Days())
    with caplog.at_level(logging.WARNING):
        await sync.finish(fetch_details=fetch, queue=queue)

    assert calls == [[bad]]
    dropped = [r for r in caplog.records if r.getMessage() == "tiktok_canonical_refetch_dropped"]
    assert len(dropped) == 1
    assert dropped[0].order_ref == refs.tiktok_ref_fn(shop.id)(bad)
    assert bad not in str(dropped[0].__dict__)


async def test_ids_that_cannot_be_queued_are_logged_not_lost_silently(session, caplog) -> None:
    from juli_backend.integrations.tiktok.exceptions import RateLimitError

    _, shop = await make_tenant(session, platform="tiktok")
    sync = tc.TikTokCanonicalSync(session, shop.id, days_fn=_Days())

    def fetch(batch: list[str]) -> list[dict]:
        raise RateLimitError(code=36009002, message="slow down")

    with caplog.at_level(logging.WARNING):
        await sync._refetch(["900000000000000801", "900000000000000802"], fetch, None, (Exception,))

    warned = [r for r in caplog.records if r.getMessage() == "tiktok_canonical_refetch_not_queued"]
    assert [r.orders for r in warned] == [2]
