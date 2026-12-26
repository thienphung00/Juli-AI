"""batch-1222-w4-reads-2 t2 (D665): listing text history, SQLite.

- Shopee title and variation (model) name history in ``platform_item_snapshots``. A product-list
  read posts ``item_catalog`` (the names) and then ``item_snapshot`` (prices, stock), with the same
  capture time. ``write_item_snapshots`` takes each title from THAT read's own catalog post (its
  stored raw copy), never from ``platform_items``, and ``title`` is a tracked field: a rename is one
  new snapshot of a real read (its prices, its capture time). No row is ever updated in place
  (``juli_app`` may update ``last_confirmed_at`` only) and no price is carried forward. An absent
  name never clears a stored title; a name read with no list read writes no snapshot.
- The shop chain's facts step (``jobs/shop_chain.record_title_edits``, Q261) turns an item title
  that changed between two snapshots into an ``external_changes`` row through
  ``product_history.store.record_title_change`` (``juli_writes`` + ``label_fields`` +
  ``record_change``). A title Juli wrote on Shopee is a saved ``shopee_fill_jobs`` title job (the
  Connector filled an approved card): labelled ``juli``, never external.
- TikTok ``product_snapshots``: attribute values and per-SKU stock stored as read; they add no
  snapshot on an unchanged read.

Every value is synthetic.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from juli_backend.models.history import (
    ATTRIBUTION_JULI,
    ATTRIBUTION_SELLER_CHANGE,
    KIND_CONTENT,
    SOURCE_RECONCILE,
    ExternalChange,
    ProductSnapshot,
)
from juli_backend.models.run_changes import RunWriteValue
from juli_backend.models.shopee_profit import PlatformItemSnapshot
from juli_backend.services.ingest import gateway as svc
from juli_backend.services.ingest import writers
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.product_history.normalize import normalize_detail
from juli_backend.services.product_history.overlap import external_changes_overlapping
from juli_backend.services.product_history.store import record_read, record_title_change
from tests.support.builders import make_product, make_tenant, make_workflow_run
from tests.unit.test_shopee_file_datasets import _rows, _shop

CONTRACT = Path(__file__).resolve().parents[2] / "tests/fixtures/web_parity/connector_contract"
T1 = "2026-10-30T09:30:00+07:00"
T2 = "2026-10-31T09:30:00+07:00"
T3 = "2026-11-01T09:30:00+07:00"
INGEST_NOW = datetime(2026, 11, 10, 3, 0)  # naive UTC, after every capture here


@pytest.fixture(autouse=True)
def generous_gate():
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


async def _ingest(session, shop, dataset: str, body: dict[str, Any]):
    return await svc.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset=dataset,
        body=svc.IngestBody.model_validate(body),
        token_id=None,
        now=INGEST_NOW,
    )


def _post(rows: list[dict[str, Any]], captured_at: str) -> dict[str, Any]:
    day = captured_at[:10]
    return {
        "source": "extension",
        "source_version": "0.3.52",
        "captured_at": captured_at,
        "period": {"start": day, "end": day, "granularity": "period"},
        "rows": rows,
    }


def _catalog(name: str | None = "Tên A", variation: str | None = "Hồng") -> list[dict[str, Any]]:
    item: dict[str, Any] = {"item_id": "1001", "seller_sku": "SKU-A"}
    if name is not None:
        item["item_name"] = name
    model: dict[str, Any] = {"item_id": "1001", "variation_id": "5001"}
    if variation is not None:
        model["variation_name"] = variation
    return [item, model]


def _snapshot(stock: int = 30, price: int = 90000) -> list[dict[str, Any]]:
    return [
        {
            "item_id": "1001",
            "price_min": 100000,
            "price_max": 150000,
            "selling_price_min": price,
            "total_available_stock": stock,
        },
        {"item_id": "1001", "model_id": "5001", "origin_price": 100000, "promotion_price": price},
    ]


async def _read(session, shop, captured_at: str, catalog=None, snapshot=None) -> None:
    """One product-list read as the Connector posts it: ``item_catalog`` then
    ``item_snapshot``, same capture time."""
    if catalog is not None:
        await _ingest(session, shop, "item_catalog", _post(catalog, captured_at))
    if snapshot is not None:
        await _ingest(session, shop, "item_snapshot", _post(snapshot, captured_at))


async def _snaps(session, shop, variation: str = "") -> list[PlatformItemSnapshot]:
    rows = await _rows(session, PlatformItemSnapshot, shop)
    return sorted((r for r in rows if r.variation_id == variation), key=lambda r: r.captured_at)


# -- Shopee title / variation-name history -----------------------------------------------


def test_title_is_a_tracked_snapshot_field():
    assert "title" in writers.TRACKED


async def test_a_rename_between_two_reads_gives_two_snapshots_with_both_titles(session):
    shop = await _shop(session)
    await _read(session, shop, T1, _catalog(), _snapshot())
    await _read(session, shop, T2, _catalog(), _snapshot())
    await _read(session, shop, T3, _catalog("Tên B", "Hồng nhạt"), _snapshot())

    items = await _snaps(session, shop)
    titled = [s.title for s in items if s.title is not None]
    assert titled == ["Tên A", "Tên B"]
    models = await _snaps(session, shop, "5001")
    assert [s.title for s in models if s.title is not None] == ["Hồng", "Hồng nhạt"]
    # every snapshot keeps the read's prices and stock (never NULLed by a name row)
    assert all(s.stock == 30 and s.current_price == Decimal("90000") for s in items)


async def test_an_unchanged_name_confirms_and_inserts_nothing(session):
    shop = await _shop(session)
    await _read(session, shop, T1, _catalog(), _snapshot())
    await _read(session, shop, T2, _catalog(), _snapshot())
    before = await _snaps(session, shop)
    await _read(session, shop, T3, _catalog(), _snapshot())
    after = await _snaps(session, shop)
    assert len(after) == len(before)
    assert after[-1].title == "Tên A"
    assert after[-1].last_confirmed_at == datetime(2026, 11, 1, 2, 30)


async def test_a_post_without_names_writes_as_before_and_never_clears_a_title(session):
    shop = await _shop(session)
    await _read(session, shop, T1, _catalog(), _snapshot())
    await _read(session, shop, T2, _catalog(), _snapshot())
    count = len(await _rows(session, PlatformItemSnapshot, shop))
    # names absent (an old Connector / a row with no name): nothing inserted, nothing cleared
    await _read(session, shop, T3, _catalog(None, None), _snapshot())
    rows = await _rows(session, PlatformItemSnapshot, shop)
    assert len(rows) == count
    assert (await _snaps(session, shop))[-1].title == "Tên A"
    # and an item_snapshot read that changed stock carries the stored title forward
    later = "2026-11-02T09:30:00+07:00"
    await _read(session, shop, later, None, _snapshot(stock=29))
    last = (await _snaps(session, shop))[-1]
    assert (last.stock, last.title) == (29, "Tên A")


async def test_a_name_read_alone_writes_no_snapshot_the_next_list_read_records_it(session):
    shop = await _shop(session)
    await _read(session, shop, T1, None, _snapshot(stock=12))
    # a name read with no item_snapshot of its own (a fill read-back page): no snapshot, so no
    # price is ever stamped with a time it was not read at
    await _read(session, shop, T2, _catalog("Tên mới"), None)
    assert [s.title for s in await _snaps(session, shop)] == [None]
    # the next product-list read records the name with the prices it really read
    await _read(session, shop, T3, _catalog("Tên mới"), _snapshot(stock=12))
    items = await _snaps(session, shop)
    assert [(s.title, s.stock) for s in items] == [(None, 12), ("Tên mới", 12)]
    assert items[1].captured_at == datetime(2026, 11, 1, 2, 30)


async def test_a_rename_and_a_price_change_in_one_read_give_one_row(session):
    shop = await _shop(session)
    await _read(session, shop, T1, _catalog(), _snapshot(price=90000))
    await _read(session, shop, T2, _catalog("Tên B"), _snapshot(price=85000))
    items = await _snaps(session, shop)
    assert [(s.title, s.current_price) for s in items] == [
        ("Tên A", Decimal("90000")),
        ("Tên B", Decimal("85000")),
    ]


async def test_a_rename_snapshot_holds_that_reads_prices_and_time_only(session):
    """A rename row is a real read: its prices, stock and capture time are the read's, nothing
    is confirmed by it, and the as-of answer for an order BEFORE it is still the earlier read's
    (``as_of_store.load_history`` + the strict rule, as ``as_of_store`` composes them)."""
    from types import SimpleNamespace

    from juli_backend.services.shopee_profit.as_of_list_price import (
        pick_snapshot,
        resolve_list_price,
    )
    from juli_backend.services.shopee_profit.as_of_store import load_history

    shop = await _shop(session)
    await _read(session, shop, T1, _catalog(), _snapshot(stock=30, price=90000))
    await _read(session, shop, T2, _catalog("Tên B"), _snapshot(stock=7, price=85000))
    first, renamed = await _snaps(session, shop)
    assert (renamed.title, renamed.current_price, renamed.stock) == ("Tên B", Decimal("85000"), 7)
    assert renamed.captured_at == datetime(2026, 10, 31, 2, 30)
    assert renamed.last_confirmed_at is None and first.last_confirmed_at is None

    async def answer(ordered: datetime, paid: int):
        line = SimpleNamespace(platform="shopee", item_id="1001", ordered_at=ordered)
        history = await load_history(session, shop.id, [line])
        found = pick_snapshot(history.get(("shopee", "1001", ""), []), ordered)
        return found, resolve_list_price(found, ordered, Decimal(paid))

    # an order between the two reads: answered by the T1 read (90 000), not by the rename row
    between, verdict = await answer(datetime(2026, 10, 30, 20, 0, tzinfo=UTC), 90000)
    assert between is not None and between.captured_at == datetime(2026, 10, 30, 2, 30, tzinfo=UTC)
    assert verdict.known and verdict.list_price == Decimal("150000")
    # an order after the rename read: answered by that read's own price
    after, verdict = await answer(datetime(2026, 10, 31, 20, 0, tzinfo=UTC), 85000)
    assert after is not None and after.current_price == Decimal("85000") and verdict.known


async def test_a_product_period_rename_never_fakes_a_title_change(session):
    """Verifier F2: list read; a product-period post renames the item in ``platform_items``; a
    later list read whose catalog body is a duplicate (so no catalog post of that capture) but
    whose snapshot differs. No fake rename, no external change."""
    from juli_backend.jobs import shop_chain
    from juli_backend.models.platform_data import PlatformItem
    from juli_backend.services.ingest import events

    shop = await _shop(session)
    events.take_pending(session)
    await _read(session, shop, T1, _catalog("Tên A"), _snapshot(stock=30))
    await shop_chain.apply_facts(session, shop.id, events.take_pending(session))
    period = _post(
        [{"item_id": "1001", "item_name": "Tên từ báo cáo", "sales": 100000}],
        "2026-10-30T11:00:00+07:00",
    )
    await _ingest(session, shop, "product_period", {**period, "order_type": "confirmed"})
    names = {(i.item_id, i.variation_id): i.name for i in await _rows(session, PlatformItem, shop)}
    assert names[("1001", "")] == "Tên từ báo cáo"  # platform_items took the file's name
    # the same day's later list read: the catalog body is identical -> a duplicate post
    later = "2026-10-30T14:00:00+07:00"
    out = await _ingest(session, shop, "item_catalog", {**_post(_catalog("Tên A"), later)})
    assert out.duplicate
    await _ingest(session, shop, "item_snapshot", _post(_snapshot(stock=29), later))
    await shop_chain.apply_facts(session, shop.id, events.take_pending(session))
    items = await _snaps(session, shop)
    assert [(s.title, s.stock) for s in items] == [("Tên A", 30), ("Tên A", 29)]
    assert await _changes(session, shop) == []


async def test_the_connector_contract_posts_produce_the_title_snapshot(session):
    """Producer side: the Connector's own fixtures through the real gateway."""
    shop = await _shop(session)
    catalog = json.loads((CONTRACT / "item_catalog.body.json").read_text("utf-8"))
    snapshot = json.loads((CONTRACT / "item_snapshot.body.json").read_text("utf-8"))
    await _ingest(session, shop, "item_catalog", catalog)
    await _ingest(session, shop, "item_snapshot", snapshot)
    # the first read is titled: its catalog post named the items just before its snapshot post
    first = {(r.item_id, r.variation_id): r.title for r in await _snaps_all(session, shop)}
    assert first[("1001", "")] == "Sản phẩm mẫu A"
    assert first[("1001", "5001")] == "Hồng"
    assert first[("1002", "")] == "Sản phẩm mẫu B"
    # an identical re-read is a duplicate post: no new row
    later = "2026-11-04T03:00:00.000Z"
    await _ingest(session, shop, "item_catalog", {**catalog, "captured_at": later})
    await _ingest(session, shop, "item_snapshot", {**snapshot, "captured_at": later})
    assert len(await _snaps_all(session, shop)) == len(first)
    # the seller renames item 1002 on Shopee: the next read adds its second title
    renamed = json.loads(json.dumps(catalog))
    renamed["rows"][3]["item_name"] = "Sản phẩm mẫu B (mới)"
    # (the next day's read: an item_snapshot body identical to one already stored for the same
    # day is a duplicate post, so a rename lands with the day's first new list read)
    latest = "2026-11-05T03:00:00.000Z"
    day = {"start": "2026-11-05", "end": "2026-11-05", "granularity": "period"}
    await _ingest(session, shop, "item_catalog", {**renamed, "captured_at": latest, "period": day})
    await _ingest(
        session, shop, "item_snapshot", {**snapshot, "captured_at": latest, "period": day}
    )
    rows = sorted(await _snaps_all(session, shop), key=lambda r: r.captured_at)
    assert [r.title for r in rows if (r.item_id, r.variation_id) == ("1002", "")] == [
        "Sản phẩm mẫu B",
        "Sản phẩm mẫu B (mới)",
    ]
    assert len(rows) == len(first) + 1


async def _snaps_all(session, shop) -> list[PlatformItemSnapshot]:
    return await _rows(session, PlatformItemSnapshot, shop)


# -- Shopee title edits as external changes (product_history.store) -----------------------


NOW = datetime(2026, 10, 31, 2, 30)


async def test_a_title_edit_not_by_juli_is_a_seller_change(session):
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    row = await record_title_change(
        session,
        shop_id=shop.id,
        product_id="1001",
        before="Tên A",
        after="Tên B",
        occurred_at=NOW,
        detected_at=NOW,
        source="shopee_product_list",
        dedup_key="pis:abc:title",
    )
    assert row is not None
    assert (row.kind, row.fields, row.juli_write) == (KIND_CONTENT, ["title"], False)
    assert row.attribution == ATTRIBUTION_SELLER_CHANGE
    assert row.details["title"] == {"before": "Tên A", "after": "Tên B"}
    # the same reader TikTok's changes go through sees it
    seen = await external_changes_overlapping(
        session, shop.id, "1001", NOW - timedelta(hours=1), NOW + timedelta(hours=1)
    )
    assert [(c.kind, c.fields, c.tiktok_product_id) for c in seen] == [
        (KIND_CONTENT, ["title"], "1001")
    ]
    # idempotent on its dedup key
    again = await record_title_change(
        session,
        shop_id=shop.id,
        product_id="1001",
        before="Tên A",
        after="Tên B",
        occurred_at=NOW,
        detected_at=NOW,
        source="shopee_product_list",
        dedup_key="pis:abc:title",
    )
    assert again is None


async def test_a_title_juli_wrote_is_juli_not_external(session):
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    product = await make_product(session, shop, tiktok_product_id="1001")
    run = await make_workflow_run(session, shop, product=product)
    session.add(
        RunWriteValue(
            shop_id=shop.id,
            workflow_run_id=run.id,
            tool_call_id="call-1",
            tool_name="update_product_listing",
            tiktok_product_id="1001",
            field="title",
            before_value="Tên A",
            after_value="Tên Juli",
            after_source="read_back",
            recorded_at=NOW - timedelta(hours=2),
        )
    )
    await session.flush()
    row = await record_title_change(
        session,
        shop_id=shop.id,
        product_id="1001",
        before="Tên A",
        after="Tên Juli",
        occurred_at=NOW,
        detected_at=NOW,
        source="shopee_product_list",
        dedup_key="pis:def:title",
    )
    assert row is not None
    assert row.juli_write is True and row.attribution == ATTRIBUTION_JULI
    # not external: the overlap reader leaves Juli's own write out
    seen = await external_changes_overlapping(
        session, shop.id, "1001", NOW - timedelta(hours=1), NOW + timedelta(hours=1)
    )
    assert seen == []


# -- the chain step: committed item_snapshot posts -> external_changes (Q261) -----------------


async def _chain_read(session, shop, captured_at: str, name: str) -> list[Any]:
    """One product-list read through the gateway, then its held events (what the chain gets)."""
    from juli_backend.services.ingest import events

    events.take_pending(session)
    await _read(session, shop, captured_at, _catalog(name), _snapshot())
    return events.take_pending(session)


async def _changes(session, shop) -> list[ExternalChange]:
    found = await session.execute(select(ExternalChange).where(ExternalChange.shop_id == shop.id))
    return list(found.scalars())


async def test_the_chain_records_a_shopee_title_edit_juli_did_not_make_once(session):
    from juli_backend.jobs import shop_chain

    shop = await _shop(session)
    first = await _chain_read(session, shop, T1, "Tên A")
    await shop_chain.apply_facts(session, shop.id, first)
    assert await _changes(session, shop) == []  # a first title is not an edit
    renamed = await _chain_read(session, shop, T2, "Tên B")
    await shop_chain.apply_facts(session, shop.id, renamed)
    await shop_chain.apply_facts(session, shop.id, renamed)  # the chain re-run: no second row
    (row,) = await _changes(session, shop)
    assert (row.tiktok_product_id, row.kind, row.fields) == ("1001", KIND_CONTENT, ["title"])
    assert (row.juli_write, row.attribution) == (False, ATTRIBUTION_SELLER_CHANGE)
    assert row.source == shop_chain.TITLE_EDIT_SOURCE
    assert row.details["title"] == {"before": "Tên A", "after": "Tên B"}
    assert row.occurred_at == datetime(2026, 10, 31, 2, 30)
    seen = await external_changes_overlapping(
        session, shop.id, "1001", datetime(2026, 10, 31), datetime(2026, 11, 1)
    )
    assert [(c.kind, c.fields) for c in seen] == [(KIND_CONTENT, ["title"])]


async def _juli_title_job(
    session, seeded, title: str, saved_at: datetime, *, before: str | None = None
):
    """Juli's Shopee title write, made by the real producers: an approved ``title`` card (the
    planned-changes import), its fill job queued by ``fill_queue.enqueue_for_approval``, and the
    Connector's reports up to ``saved`` (the person pressed Shopee's save). Returns the card id
    and the job."""
    from juli_backend.models.shop_proposals import ShopProposal
    from juli_backend.services.shopee_recommendations import fill_queue
    from tests.unit.test_connector_fill import _approved, _import

    codes = await _import(session, seeded, _approved("TD1", after=title))
    card = await session.scalar(select(ShopProposal.id).where(ShopProposal.code == codes["TD1"]))
    (job,) = await fill_queue.enqueue_for_approval(
        session, shop_id=seeded.shop_id, proposal_id=card, version=1, now=saved_at
    )
    seen = {"title": before} if before is not None else None
    await fill_queue.report(
        session, seeded.shop_id, job.id, status="opened", before_values=seen, now=saved_at
    )
    for status in ("filled", "saved"):
        await fill_queue.report(session, seeded.shop_id, job.id, status=status, now=saved_at)
    assert (job.kind, job.status, job.target) == ("title", "saved", {"item_id": "1001"})
    return card, job


async def _fill_shop(session, monkeypatch):
    from tests.support.consent import grant_service_consent
    from tests.support.shopee_reco import seed_reco_shop

    monkeypatch.setenv("CONNECTOR_FILL_LISTING", "1")
    seeded = await seed_reco_shop(session)
    await grant_service_consent(session, seeded.shop_id)
    await session.commit()
    return seeded


async def test_a_title_juli_filled_on_shopee_is_never_an_external_change(session, monkeypatch):
    """Verifier F1: the Juli write comes from the real Shopee card execution record (the saved
    fill job), not a hand-made ``run_write_values`` row. A later seller edit with no matching
    card is still external."""
    from juli_backend.jobs import shop_chain

    seeded = await _fill_shop(session, monkeypatch)
    shop = seeded.shop
    await shop_chain.apply_facts(session, shop.id, await _chain_read(session, shop, T1, "Tên A"))
    # the seeded shop already held a title for 1001: T1's rename of it is not this test's subject
    seen_before = {c.id for c in await _changes(session, shop)}
    juli_title = "Găng tay tự hủy loại mới"
    await _juli_title_job(session, seeded, juli_title, datetime(2026, 10, 31, 1, 0, tzinfo=UTC))
    await shop_chain.apply_facts(session, shop.id, await _chain_read(session, shop, T2, juli_title))
    changes = [c for c in await _changes(session, shop) if c.id not in seen_before]
    assert [(c.juli_write, c.attribution, c.fields) for c in changes] == [
        (True, ATTRIBUTION_JULI, ["title"])
    ]
    window = (datetime(2026, 10, 31), datetime(2026, 11, 1))  # the Juli-written read's day
    assert await external_changes_overlapping(session, shop.id, "1001", *window) == []
    # the seller edits the title by hand afterwards: no card matches -> external
    await shop_chain.apply_facts(
        session, shop.id, await _chain_read(session, shop, T3, "Seller tự sửa")
    )
    seller = [
        c for c in await _changes(session, shop) if not c.juli_write and c.id not in seen_before
    ]
    assert [(c.attribution, c.details["title"]["after"]) for c in seller] == [
        (ATTRIBUTION_SELLER_CHANGE, "Seller tự sửa")
    ]


async def test_a_title_juli_reverted_on_shopee_is_a_juli_write_not_external(session, monkeypatch):
    """Verifier R2-1: Juli fills title B (saved), then the person presses Hoàn tác and the
    Connector types back A (``revert_fill``'s real job, saved). The list read that shows A is
    Juli's write, never a seller revert."""
    from juli_backend.jobs import shop_chain
    from juli_backend.models.shop_proposals import ShopProposal
    from juli_backend.models.shopee_fill import ShopeeFillJob
    from juli_backend.services.shopee_recommendations import fill_queue, revert_fill

    seeded = await _fill_shop(session, monkeypatch)
    shop = seeded.shop
    await shop_chain.apply_facts(session, shop.id, await _chain_read(session, shop, T1, "Tên A"))
    seen_before = {c.id for c in await _changes(session, shop)}
    juli_title = "Găng tay tự hủy loại mới"
    card, _ = await _juli_title_job(
        session, seeded, juli_title, datetime(2026, 10, 31, 1, 0, tzinfo=UTC), before="Tên A"
    )
    await shop_chain.apply_facts(session, shop.id, await _chain_read(session, shop, T2, juli_title))
    assert (await session.get(ShopProposal, card)).status == "executed"
    reverted_at = datetime(2026, 11, 1, 1, 0, tzinfo=UTC)
    out = await revert_fill.revert_fill(session, seeded.shop_id, card, now=reverted_at)
    (served,) = out["jobs"]
    undo = await session.get(ShopeeFillJob, uuid.UUID(served["id"]))
    assert (undo.kind, undo.target_key) == ("title", "revert:title:1001")
    assert undo.payload["fields"][0]["value"] == "Tên A"
    for status in ("opened", "filled", "saved"):
        await fill_queue.report(session, seeded.shop_id, undo.id, status=status, now=reverted_at)
    await shop_chain.apply_facts(session, shop.id, await _chain_read(session, shop, T3, "Tên A"))
    changes = [c for c in await _changes(session, shop) if c.id not in seen_before]
    assert [(c.juli_write, c.attribution, c.details["title"]["after"]) for c in changes] == [
        (True, ATTRIBUTION_JULI, juli_title),
        (True, ATTRIBUTION_JULI, "Tên A"),
    ]
    window = (datetime(2026, 10, 31), datetime(2026, 11, 2))
    assert await external_changes_overlapping(session, shop.id, "1001", *window) == []


async def test_a_captured_report_after_the_read_still_dates_the_juli_title_before_it(
    session, monkeypatch
):
    """Verifier R2-3: ``fill_queue.report`` re-stamps ``updated_at``; a ``captured`` report a
    minute after the list read (the save was before it) must not turn the title external."""
    from juli_backend.jobs import shop_chain
    from juli_backend.services.shopee_recommendations import fill_queue

    seeded = await _fill_shop(session, monkeypatch)
    shop = seeded.shop
    await shop_chain.apply_facts(session, shop.id, await _chain_read(session, shop, T1, "Tên A"))
    seen_before = {c.id for c in await _changes(session, shop)}
    juli_title = "Găng tay tự hủy loại mới"
    read_at = datetime(2026, 10, 31, 2, 30, tzinfo=UTC)  # T2
    _, job = await _juli_title_job(session, seeded, juli_title, read_at - timedelta(minutes=1))
    await fill_queue.report(
        session, seeded.shop_id, job.id, status="captured", now=read_at + timedelta(minutes=1)
    )
    assert job.status == "captured" and job.updated_at > read_at.replace(tzinfo=None)
    await shop_chain.apply_facts(session, shop.id, await _chain_read(session, shop, T2, juli_title))
    changes = [c for c in await _changes(session, shop) if c.id not in seen_before]
    assert [(c.juli_write, c.attribution) for c in changes] == [(True, ATTRIBUTION_JULI)]


def test_the_revert_prefix_matches_the_fill_queue():
    from juli_backend.services.product_history import store
    from juli_backend.services.shopee_recommendations import fill_queue

    assert store.FILL_REVERT_PREFIX == fill_queue.REVERT_PREFIX


# -- TikTok attribute values + stock -------------------------------------------------------


TNOW = datetime(2026, 10, 12, 3, 0)


def _detail(**over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "id": "p1",
        "title": "Sản phẩm",
        "description": "<p>Mô tả</p>",
        "main_images": [{"uri": "tos/img-1"}],
        "product_attributes": [
            {"id": "100149", "name": "Chất liệu", "values": [{"id": "1", "name": "Cotton"}]},
            {"id": "100150", "name": "Màu", "values": [{"name": "Đỏ"}, {"name": "Xanh"}]},
        ],
        "category_chains": [{"id": "601693", "is_leaf": True}],
        "skus": [
            {
                "id": "sku-1",
                "price": {"currency": "VND", "tax_exclusive_price": "72000"},
                "inventory": [{"warehouse_id": "w1", "quantity": 7}, {"quantity": 3}],
            },
            {
                "id": "sku-2",
                "price": {"currency": "VND", "tax_exclusive_price": "72000"},
                "inventory": [{"warehouse_id": "w1", "quantity": 0}],
            },
        ],
        "status": "ACTIVATE",
        "update_time": int(datetime(2026, 10, 11, tzinfo=UTC).timestamp()),
    }
    body.update(over)
    return body


async def _record(session, shop_id, detail, previous=None, now=TNOW):
    return await record_read(
        session,
        shop_id=shop_id,
        new=normalize_detail(detail),
        previous=previous,
        source=SOURCE_RECONCILE,
        now=now,
        baseline=previous is None,
    )


def test_normalize_keeps_attribute_values_and_sku_stock_as_read():
    new = normalize_detail(_detail())
    assert new.attribute_values == {"Chất liệu": ["Cotton"], "Màu": ["Đỏ", "Xanh"]}
    assert new.sku_stock == {"sku-1": 10, "sku-2": 0}
    bare = normalize_detail(_detail(product_attributes=[], skus=[{"id": "sku-1"}]))
    assert bare.attribute_values is None and bare.sku_stock is None


async def test_attribute_values_and_stock_are_stored_and_an_unchanged_read_adds_no_row(session):
    _, shop = await make_tenant(session)
    first = await _record(session, shop.id, _detail())
    snap = first.snapshot
    assert snap is not None
    assert snap.attribute_values == {"Chất liệu": ["Cotton"], "Màu": ["Đỏ", "Xanh"]}
    assert snap.sku_stock == {"sku-1": 10, "sku-2": 0}
    # unchanged read on a later day: no new snapshot (values hash as the attributes_hash did)
    again = await _record(session, shop.id, _detail(), previous=snap, now=TNOW + timedelta(days=1))
    assert again.snapshot is None
    count = await session.execute(select(ProductSnapshot).where(ProductSnapshot.shop_id == shop.id))
    assert len(list(count.scalars())) == 1
    # an attribute value change is a new snapshot carrying the new values
    changed = _detail(
        product_attributes=[
            {"id": "100149", "name": "Chất liệu", "values": [{"id": "2", "name": "Lụa"}]}
        ]
    )
    out = await _record(session, shop.id, changed, previous=snap, now=TNOW + timedelta(days=2))
    assert out.snapshot is not None
    assert out.snapshot.attribute_values == {"Chất liệu": ["Lụa"]}
    assert [c.fields for c in out.changes if c.kind == KIND_CONTENT] == [["attributes"]]
    stored = await session.execute(select(ExternalChange).where(ExternalChange.shop_id == shop.id))
    assert len(list(stored.scalars())) == 1


# -- migration 167 -------------------------------------------------------------------------


VERSIONS = Path(__file__).resolve().parents[2] / "backend/src/juli_backend/database/migrations"
MIGRATION_167 = VERSIONS / "versions/167_reads2_listing_history.py"


def _comment(text: str, column: str) -> str:
    import ast

    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            prefix = f"COMMENT ON COLUMN public.product_snapshots.{column} IS '"
            if node.value.startswith(prefix):
                return node.value[len(prefix) : -1]
    raise AssertionError(f"no comment for {column}")


def test_migration_167_is_additive_reversible_and_matches_the_model():
    import sys

    text = MIGRATION_167.read_text("utf-8")
    assert len("167_reads2_listing_history") <= 32
    assert 'revision: str = "167_reads2_listing_history"' in text
    assert 'down_revision: str | None = "162_b18_metric_windows"' in text
    assert "DROP COLUMN IF EXISTS sku_stock" in text
    assert "DROP COLUMN IF EXISTS attribute_values" in text
    columns = ProductSnapshot.__table__.columns
    for name in ("attribute_values", "sku_stock"):
        assert columns[name].nullable
        assert columns[name].comment == _comment(text, name)
    sys.path.insert(0, str(VERSIONS.parents[4] / "infra/scripts"))
    from migration_additive_gate import evaluate_migration_paths

    result = evaluate_migration_paths([MIGRATION_167])
    assert result.accepted, result.report()
