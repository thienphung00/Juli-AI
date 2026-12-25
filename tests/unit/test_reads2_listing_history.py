"""batch-1222-w4-reads-2 t2 (D665): listing text history, SQLite.

- Shopee title and variation (model) name history in ``platform_item_snapshots``: the names
  arrive in the ``item_catalog`` post (the same product-list read as ``item_snapshot``, posted
  first with the same capture time). A name change is a new snapshot that carries the latest
  snapshot's other tracked fields forward; the ``item_snapshot`` post of the same read completes
  that row in place. A NULL / absent name never clears a stored title.
- ``product_history.store.record_title_change``: a title change read outside a TikTok product
  read, attributed by the TikTok functions (``juli_writes`` + ``label_fields`` +
  ``record_change``).
- TikTok ``product_snapshots``: attribute values and per-SKU stock stored as read; they add no
  snapshot on an unchanged read.

Every value is synthetic.
"""

from __future__ import annotations

import json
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


async def test_a_name_only_read_carries_the_latest_tracked_fields_forward(session):
    shop = await _shop(session)
    await _read(session, shop, T1, None, _snapshot(stock=12))
    # a later name read with no item_snapshot of its own (a fill read-back page)
    await _read(session, shop, T2, _catalog("Tên mới"), None)
    items = await _snaps(session, shop)
    assert [s.title for s in items] == [None, "Tên mới"]
    assert items[1].stock == 12 and items[1].list_price == items[0].list_price
    assert items[1].last_confirmed_at is None


async def test_an_older_name_read_changes_nothing(session):
    shop = await _shop(session)
    await _read(session, shop, T2, None, _snapshot())
    await _read(session, shop, T1, _catalog("Tên cũ"), None)
    assert [s.title for s in await _snaps(session, shop)] == [None]


async def test_the_same_reads_snapshot_post_completes_the_name_row_in_place(session):
    shop = await _shop(session)
    await _read(session, shop, T1, _catalog(), _snapshot(price=90000))
    # rename AND a price change in one read: one row at T2 with both
    await _read(session, shop, T2, _catalog("Tên B"), _snapshot(price=85000))
    items = await _snaps(session, shop)
    assert [(s.title, s.current_price) for s in items] == [
        ("Tên A", Decimal("90000")),
        ("Tên B", Decimal("85000")),
    ]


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
    latest = "2026-11-05T03:00:00.000Z"
    await _ingest(session, shop, "item_catalog", {**renamed, "captured_at": latest})
    await _ingest(session, shop, "item_snapshot", {**snapshot, "captured_at": latest})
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
    assert 'down_revision: str | None = "163_etl_i2_pins_update"' in text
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
