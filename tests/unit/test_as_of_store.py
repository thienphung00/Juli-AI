"""Batch-1204 T1-1 / T1-5 / T1-6: the as-of list price on stored lines (SQLite).

- the snapshot post stores the campaign fields (type, window, lowest price, count) and the post
  itself triggers the recompute of the earlier unknown Connector lines of that item;
- the recompute is idempotent, never touches a file row or a line that states its own list price,
  counts what it cannot resolve as unknown (never a 0 discount) and writes ``promo_kind``
  ``discount`` (the value the table allows) with ``price_source`` ``as_of_snapshot``;
- ``load_order_lines`` resolves an unresolved Connector line in memory too, so a rebuild is right
  before the job ran, and reports how many it could not resolve.

Synthetic ids and prices only."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from typing import Any

import pytest
from sqlalchemy import select

from juli_backend.models.shopee_profit import PlatformItemSnapshot, ShopeeOrderLine
from juli_backend.services import ingest as svc
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.shopee_analytics import loaders
from juli_backend.services.shopee_analytics.windows import Window
from juli_backend.services.shopee_profit import as_of_store
from tests.support.builders import make_tenant
from tests.support.consent import grant_service_consent

ITEM, MODEL = "9001", "9101"
#: the order, GMT+7 wall clock (naive = Vietnam local)
ORDERED = datetime(2026, 11, 20, 10, 0)
READ_AT = datetime(2026, 11, 30, 0, 0)  # naive UTC, the ingest clock (after every capture here)


@pytest.fixture(autouse=True)
def generous_gate():
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


async def _shop(session):
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await grant_service_consent(session, shop.id)
    return shop


def _line(shop, ref: str, **over: Any) -> ShopeeOrderLine:
    base: dict[str, Any] = {
        "id": uuid.uuid4(),
        "shop_id": shop.id,
        "platform": "shopee",
        "order_ref": ref,
        "line_no": 0,
        "ordered_at": ORDERED,
        "status": "delivered",
        "item_id": ITEM,
        "variation_id": MODEL,
        "qty": 2,
        "original_price": D(80000),
        "deal_price": D(80000),
        "promo_kind": "none",
        "source": "extension",
        "source_version": "0.3.37",
    }
    return ShopeeOrderLine(**{**base, **over})


def _snapshot_body(model_row: dict[str, Any], captured: str) -> dict[str, Any]:
    return {
        "source": "extension",
        "source_version": "0.3.37",
        "captured_at": captured,
        "period": {
            "start": captured[:10],
            "end": captured[:10],
            "granularity": "period",
        },  # the read day
        "order_type": None,
        "rows": [{"item_id": ITEM, "model_id": MODEL, **model_row}],
    }


async def _post(session, shop, body: dict[str, Any]):
    return await svc.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset="item_snapshot",
        body=svc.IngestBody.model_validate(body),
        token_id=None,
        now=READ_AT,
    )


def _campaign_row(**over: Any) -> dict[str, Any]:
    row = {
        "origin_price": 100000,
        "promotion_price": 80000,
        "promo_campaign_type": 3,
        "promo_start": "2026-11-20T00:00:00Z",
        "promo_end": "2026-11-21T00:00:00Z",
        "promo_campaign_price": 80000,
        "promo_campaign_count": 2,
    }
    return {**row, **over}


async def _lines(session, shop) -> dict[str, ShopeeOrderLine]:
    stmt = (
        select(ShopeeOrderLine)
        .where(ShopeeOrderLine.shop_id == shop.id)
        .execution_options(populate_existing=True)
    )
    return {r.order_ref: r for r in (await session.execute(stmt)).scalars()}


# -- T1-5: the snapshot post stores the campaign fields --


async def test_the_snapshot_post_stores_the_campaign_fields(session):
    shop = await _shop(session)
    await _post(session, shop, _snapshot_body(_campaign_row(), "2026-11-20T09:00:00+07:00"))
    snap = (await session.execute(select(PlatformItemSnapshot))).scalars().one()
    assert (snap.list_price, snap.current_price) == (D(100000), D(80000))
    assert snap.promo_campaign_type == 3
    assert snap.promo_campaign_price == D(80000)
    assert snap.promo_campaign_count == 2
    assert snap.promo_start == datetime(2026, 11, 20, 0, 0)  # naive UTC like captured_at
    assert snap.promo_end == datetime(2026, 11, 21, 0, 0)


async def test_a_changed_campaign_makes_a_new_snapshot_an_unchanged_one_does_not(session):
    shop = await _shop(session)
    await _post(session, shop, _snapshot_body(_campaign_row(), "2026-11-20T09:00:00+07:00"))
    await _post(session, shop, _snapshot_body(_campaign_row(), "2026-11-20T10:00:00+07:00"))
    assert len((await session.execute(select(PlatformItemSnapshot))).scalars().all()) == 1
    await _post(
        session,
        shop,
        _snapshot_body(_campaign_row(promo_campaign_count=1), "2026-11-20T11:00:00+07:00"),
    )
    assert len((await session.execute(select(PlatformItemSnapshot))).scalars().all()) == 2


# -- T1-6: the recompute, triggered by the snapshot post --


async def test_the_snapshot_post_resolves_the_earlier_unknown_connector_lines(session):
    shop = await _shop(session)
    session.add_all(
        [
            _line(shop, "A"),  # eligible, paid 80 000 = the campaign price
            _line(shop, "B", deal_price=D(75000), original_price=D(75000)),  # price mismatch
            _line(shop, "C", source="file"),  # a file row keeps its own price
            _line(shop, "D", original_price=D(120000)),  # states its own list price
            _line(shop, "E", promo_kind="flash_sale"),  # a programme already stated
        ]
    )
    await session.flush()
    await _post(session, shop, _snapshot_body(_campaign_row(), "2026-11-20T09:00:00+07:00"))
    rows = await _lines(session, shop)
    a = rows["A"]
    assert (a.original_price, a.deal_price) == (D(100000), D(80000))
    assert (a.promo_kind, a.price_source) == ("discount", "as_of_snapshot")
    for ref, original in (("B", D(75000)), ("C", D(80000)), ("D", D(120000)), ("E", D(80000))):
        assert rows[ref].original_price == original, ref
        assert rows[ref].price_source is None, ref
    assert rows["E"].promo_kind == "flash_sale"


async def test_a_line_before_the_first_snapshot_stays_unknown_until_one_exists(session):
    shop = await _shop(session)
    session.add(_line(shop, "A", ordered_at=datetime(2026, 11, 20, 8, 0)))  # 01:00 UTC
    await session.flush()
    await _post(session, shop, _snapshot_body(_campaign_row(), "2026-11-20T09:00:00+07:00"))
    a = (await _lines(session, shop))["A"]
    assert a.original_price == D(80000) and a.price_source is None  # read AFTER the order


async def test_a_combo_line_is_judged_on_the_price_before_the_combo(session):
    shop = await _shop(session)
    # deal price 70 000 holds the combo (10 000 a unit: 20 000 for 2 units) -> before: 80 000
    session.add(
        _line(
            shop,
            "A",
            promo_kind="bundle",
            deal_price=D(70000),
            original_price=D(70000),
            bundle_discount=D(20000),
        )
    )
    session.add(
        _line(
            shop,
            "B",
            promo_kind="bundle",
            deal_price=D(80000),
            original_price=D(80000),
            bundle_discount=D(0),
        )
    )
    await session.flush()
    await _post(session, shop, _snapshot_body(_campaign_row(), "2026-11-20T09:00:00+07:00"))
    rows = await _lines(session, shop)
    assert rows["A"].original_price == D(100000)
    assert rows["A"].promo_kind == "bundle"  # still a combo line
    assert rows["A"].price_source == "as_of_snapshot"
    assert rows["B"].original_price == D(80000)  # no price before the combo: unknown
    assert rows["B"].price_source is None


async def test_the_recompute_is_idempotent_and_counts_the_unknown(session):
    shop = await _shop(session)
    session.add_all(
        [_line(shop, "A"), _line(shop, "B", deal_price=D(75000), original_price=D(75000))]
    )
    await session.flush()
    await _post(session, shop, _snapshot_body(_campaign_row(), "2026-11-20T09:00:00+07:00"))
    again = await as_of_store.recompute_as_of_prices(session, shop.id)
    assert again.derived == 0  # already derived: skipped
    assert again.unknown == 1  # B: counted as unknown, not as a 0 discount
    # B paid 75 000, not the lowest of the 2 campaigns (80 000): which one applied is unknown
    assert again.unknown_by_reason == {"ambiguous_campaigns": 1}


async def test_a_dry_run_changes_nothing_and_reports_what_it_would_do(session):
    shop = await _shop(session)
    session.add(_line(shop, "A"))
    await session.flush()
    await _post(session, shop, _snapshot_body(_campaign_row(), "2026-11-20T09:00:00+07:00"))
    row = (await _lines(session, shop))["A"]
    row.original_price, row.promo_kind, row.price_source = D(80000), "none", None
    await session.flush()
    result = await as_of_store.recompute_as_of_prices(session, shop.id, dry_run=True)
    assert result.derived == 1
    assert (await _lines(session, shop))["A"].original_price == D(80000)  # untouched


async def test_no_shop_id_appears_in_the_module_source():
    import inspect

    source = inspect.getsource(as_of_store)
    assert "uuid.UUID(" not in source


# -- the loader resolves an unresolved Connector line in memory --


async def test_load_order_lines_resolves_in_memory_and_counts_the_unknown(session):
    shop = await _shop(session)
    session.add_all(
        [_line(shop, "A"), _line(shop, "B", deal_price=D(75000), original_price=D(75000))]
    )
    session.add(
        PlatformItemSnapshot(
            shop_id=shop.id,
            platform="shopee",
            item_id=ITEM,
            variation_id=MODEL,
            captured_at=ORDERED.replace(tzinfo=None) - timedelta(hours=8),  # 02:00 UTC
            list_price=D(100000),
            current_price=D(80000),
            source="extension",
            source_rank=3,
        )
    )
    await session.flush()
    day = date(2026, 11, 20)
    load = await loaders.load_order_lines(session, shop.id, Window(day, day))
    by_ref = {line.order_ref: line for line in load.lines}
    assert (by_ref["A"].original_price, by_ref["A"].deal_price) == (D(100000), D(80000))
    assert by_ref["A"].promo_kind == "discount"
    assert by_ref["B"].original_price == D(75000)
    assert load.unknown_list_price_lines == 1
    stored = (await _lines(session, shop))["A"]
    assert stored.original_price == D(80000)  # the read path writes nothing


def test_utc_helper_marks_naive_snapshot_times_as_utc():
    naive = datetime(2026, 11, 20, 2, 0)
    assert as_of_store.utc(naive) == naive.replace(tzinfo=UTC)


async def test_the_dry_run_read_path_lists_one_shop_id_per_line_it_would_derive(
    session, monkeypatch
):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    shop = await _shop(session)
    session.add_all([_line(shop, "A"), _line(shop, "B", line_no=1)])
    await session.flush()
    await _post(session, shop, _snapshot_body(_campaign_row(), "2026-11-20T09:00:00+07:00"))
    for row in (await _lines(session, shop)).values():  # as if the job had not run
        row.original_price, row.promo_kind, row.price_source = D(80000), "none", None
    await session.flush()

    async def _shops(_session):
        return [SimpleNamespace(shop_id=shop.id, platform="shopee")]

    @asynccontextmanager
    async def _scope(_session, _shop_id):
        yield

    monkeypatch.setattr("juli_backend.services.ops.overview.list_shops", _shops)
    monkeypatch.setattr("juli_backend.database.tenant_context.with_shop_scope", _scope)
    assert await as_of_store.dry_run_read_path(session) == [shop.id, shop.id]
    assert {r.original_price for r in (await _lines(session, shop)).values()} == {D(80000)}


# -- last_confirmed_at: an unchanged read confirms the snapshot instead of inserting --


async def test_an_unchanged_read_confirms_the_latest_snapshot_instead_of_inserting(session):
    shop = await _shop(session)
    await _post(session, shop, _snapshot_body(_campaign_row(), "2026-11-20T09:00:00+07:00"))
    await _post(session, shop, _snapshot_body(_campaign_row(), "2026-11-21T09:00:00+07:00"))
    (snap,) = (await session.execute(select(PlatformItemSnapshot))).scalars().all()
    assert snap.captured_at == datetime(2026, 11, 20, 2, 0)  # the first sighting stays
    assert snap.last_confirmed_at == datetime(2026, 11, 21, 2, 0)
    # an older late post never moves the confirm backwards
    await _post(session, shop, _snapshot_body(_campaign_row(), "2026-11-20T20:00:00+07:00"))
    await session.refresh(snap)
    assert snap.last_confirmed_at == datetime(2026, 11, 21, 2, 0)


async def test_a_changed_read_inserts_a_new_row_and_leaves_the_old_confirm_alone(session):
    shop = await _shop(session)
    await _post(session, shop, _snapshot_body(_campaign_row(), "2026-11-20T09:00:00+07:00"))
    await _post(
        session,
        shop,
        _snapshot_body(_campaign_row(promotion_price=70000), "2026-11-22T09:00:00+07:00"),
    )
    rows = (
        (
            await session.execute(
                select(PlatformItemSnapshot).order_by(PlatformItemSnapshot.captured_at)
            )
        )
        .scalars()
        .all()
    )
    assert [r.current_price for r in rows] == [D(80000), D(70000)]
    assert rows[0].last_confirmed_at is None and rows[1].last_confirmed_at is None


async def test_a_confirm_after_the_order_resolves_a_line_the_first_read_left_stale(session):
    shop = await _shop(session)
    # ordered 20/11 10:00 VN; first read 15/11 (5 days before): stale on its own
    session.add(_line(shop, "A"))
    await session.flush()
    body = _snapshot_body(
        _campaign_row(promo_start="2026-11-15T00:00:00Z"), "2026-11-15T09:00:00+07:00"
    )
    await _post(session, shop, body)
    assert (await _lines(session, shop))["A"].price_source is None  # stale: unknown, counted
    await _post(
        session,
        shop,
        _snapshot_body(
            _campaign_row(promo_start="2026-11-15T00:00:00Z"), "2026-11-21T09:00:00+07:00"
        ),
    )
    a = (await _lines(session, shop))["A"]
    assert (a.original_price, a.price_source) == (D(100000), "as_of_snapshot")


async def test_load_order_lines_uses_an_old_snapshot_that_was_confirmed_recently(session):
    shop = await _shop(session)
    session.add(_line(shop, "A"))
    session.add(
        PlatformItemSnapshot(
            shop_id=shop.id,
            platform="shopee",
            item_id=ITEM,
            variation_id=MODEL,
            captured_at=datetime(2026, 10, 1, 2, 0),
            last_confirmed_at=datetime(2026, 11, 20, 2, 0),
            list_price=D(100000),
            current_price=D(80000),
            source="extension",
            source_rank=3,
        )
    )
    await session.flush()
    day = date(2026, 11, 20)
    load = await loaders.load_order_lines(session, shop.id, Window(day, day))
    assert load.lines[0].original_price == D(100000)
    assert load.unknown_list_price_lines == 0


# -- one consistent handling of unknown / partial (owner standard, batch 4) --


async def test_unknown_is_counted_only_for_lines_that_count_in_the_sales_basis(session):
    shop = await _shop(session)
    mismatch = {"deal_price": D(75000), "original_price": D(75000)}  # no snapshot matches this
    session.add_all(
        [
            _line(shop, "DELIVERED", **mismatch),
            _line(shop, "TRANSIT", status="in_transit", **mismatch),  # counted in đơn / GMV
            _line(shop, "CANCELLED", status="cancelled", **mismatch),  # outside the basis
            _line(shop, "RETURNED", status="returned", **mismatch),  # not a sale
            _line(shop, "REFUND", status="refunded_accepted", **mismatch),  # not a sale
        ]
    )
    await session.flush()
    await _post(session, shop, _snapshot_body(_campaign_row(), "2026-11-20T09:00:00+07:00"))
    result = await as_of_store.recompute_as_of_prices(session, shop.id)
    assert result.unknown == 2  # DELIVERED and TRANSIT only
    day = date(2026, 11, 20)
    load = await loaders.load_order_lines(session, shop.id, Window(day, day))
    assert load.unknown_list_price_lines == 2


async def test_a_resolved_line_is_resolved_whatever_its_status(session):
    shop = await _shop(session)
    session.add_all([_line(shop, "A", status="cancelled"), _line(shop, "B", status="in_transit")])
    await session.flush()
    await _post(session, shop, _snapshot_body(_campaign_row(), "2026-11-20T09:00:00+07:00"))
    rows = await _lines(session, shop)
    # the list price is a fact of the line, not of its status; the readers' basis decides use
    assert {r.original_price for r in rows.values()} == {D(100000)}


async def test_the_low_confidence_lines_are_counted_beside_the_unknown(session):
    shop = await _shop(session)
    session.add(_line(shop, "A"))
    session.add(
        PlatformItemSnapshot(
            shop_id=shop.id,
            platform="shopee",
            item_id=ITEM,
            variation_id=MODEL,
            captured_at=datetime(2026, 11, 20, 2, 0),
            list_price=D(100000),
            current_price=D(80000),  # no campaign fields: price equality alone
            source="extension",
            source_rank=3,
        )
    )
    await session.flush()
    day = date(2026, 11, 20)
    load = await loaders.load_order_lines(session, shop.id, Window(day, day))
    assert load.unknown_list_price_lines == 0
    assert load.low_confidence_list_price_lines == 1
