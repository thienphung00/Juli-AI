"""batch-1224-w5-shopee-reads-2 t2 (SAPI-R1-unhoused + GAP-shopee-image-history, D666), SQLite.

- The products pull posts ``item_snapshot`` (``source="api"``) from the reads it already makes
  (``get_item_base_info`` / ``get_model_list``): price, stock and the gallery, as read.
- Partial-source rule in ``write_item_snapshots``: an API row fills only the columns it states; a
  column it does not state is carried from the latest snapshot and never compared (an API read
  without stock adds no "stock changed" snapshot and never clears the Connector's stock).
- Source precedence (API > Connector, GLOSSARY): a Connector post after an API snapshot only
  fills the columns the API snapshot holds empty; it never overwrites an API value, and a fill
  keeps the API's provenance.
- Gallery (D666 Q1): the gallery URLs in ``image_urls`` and Shopee's own image ids in
  ``image_hashes`` (no fetch, no bytes); a gallery change is a new snapshot; one writer adds a
  ``product_image_assets`` row per (shop, image id).
- The promotions pull maps ``bundle_deal.get_bundle_deal_list`` to ``combo_settings``.

Answers come from the saved fixtures (``tests/fixtures/shopee_api``: SAPI-V0 sandbox field paths,
or Shopee's API reference where the sandbox list was empty) through the real allowlist. Every value
is synthetic.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from juli_backend.ingest.adapters import shopee_api
from juli_backend.ingest.adapters.shopee_api import endpoints as ep
from juli_backend.ingest.adapters.shopee_api.products import map_item_snapshots
from juli_backend.ingest.adapters.shopee_api.promotions import map_combos
from juli_backend.integrations.shopee import ShopeeError
from juli_backend.models.platform_data import PlatformPromotion
from juli_backend.models.shopee_profit import (
    PlatformItemSnapshot,
    ProductImageAsset,
    ShopeeOrderLine,
)
from juli_backend.services.ingest import gateway as svc
from juli_backend.services.ingest import writers
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.ingest.schemas import ShopeeComboSettingRow, ShopeeItemSnapshotRow
from juli_backend.services.privacy.payload_allowlist import (
    SHOPEE,
    allowlist_payload,
    shopee_api_endpoint,
)
from juli_backend.services.shopee_profit.as_of_store import load_history
from tests.unit.test_shopee_api_puller import FakeShopee, product_answers, promotion_answers
from tests.unit.test_shopee_file_datasets import _rows, _shop

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "shopee_api"
T1 = "2026-12-20T09:30:00+07:00"
T2 = "2026-12-20T10:30:00+07:00"
T3 = "2026-12-20T11:30:00+07:00"
INGEST_NOW = datetime(2026, 12, 21, 3, 0)  # naive UTC, after every capture here
PULL_NOW = datetime(2026, 12, 21, 3, 0, tzinfo=UTC)
URLS = ["https://cf.shopee.vn/file/vn-img-aaa", "https://cf.shopee.vn/file/vn-img-bbb"]
IDS = ["vn-img-aaa", "vn-img-bbb"]


@pytest.fixture(autouse=True)
def generous_gate():
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


def _answer(name: str, path: str) -> dict[str, Any]:
    raw = json.loads((FIXTURES / name).read_text("utf-8"))
    return allowlist_payload(SHOPEE, shopee_api_endpoint(path), raw)


async def _ingest(session, shop, rows: list[dict[str, Any]], captured_at: str, source: str):
    day = captured_at[:10]
    return await svc.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset="item_snapshot",
        body=svc.IngestBody.model_validate(
            {
                "source": source,
                "source_version": "shopee-api-1" if source == "api" else "0.3.53",
                "captured_at": captured_at,
                "period": {"start": day, "end": day, "granularity": "period"},
                "rows": rows,
            }
        ),
        token_id=None,
        now=INGEST_NOW,
    )


def _connector_row(
    *, price: int = 90000, stock: int = 30, likes: int | None = None, cover: str | None = None
):
    row: dict[str, Any] = {
        "item_id": "1001",
        "price_min": 100000,
        "price_max": 100000,
        "selling_price_min": price,
        "total_available_stock": stock,
    }
    if cover is not None:
        row["image"] = cover
    if likes is not None:
        row["liked_count"] = likes
    return row


def _api_row(*, price: int | None = 90000, stock: int | None = None, gallery=None):
    row: dict[str, Any] = {"item_id": "1001"}
    if price is not None:
        row.update(price_min=100000, price_max=100000, selling_price_min=price)
    if stock is not None:
        row["total_available_stock"] = stock
    if gallery is not None:
        urls, ids = gallery
        row.update(image=urls[0], image_urls=urls, image_ids=ids)
    return row


async def _snaps(session, shop) -> list[PlatformItemSnapshot]:
    rows = await _rows(session, PlatformItemSnapshot, shop)
    return sorted((r for r in rows if r.variation_id == ""), key=lambda r: r.captured_at)


# -- mapping (fixtures through the real allowlist) --------------------------------------------


def _base_item(**over: Any) -> dict[str, Any]:
    base = _answer("product.get_item_base_info.json", ep.ITEM_BASE_INFO)
    item = copy.deepcopy(base["response"]["item_list"][0])
    item.update(
        item_id=1001,
        has_model=False,
        price_info=[{"currency": "VND", "original_price": 150000.0, "current_price": 120000.0}],
        stock_info_v2={"summary_info": {"total_available_stock": 30}},
        image={"image_url_list": URLS, "image_id_list": IDS},
    )
    item.update(over)
    return item


def _model(**over: Any) -> dict[str, Any]:
    models = _answer("product.get_model_list.json", ep.MODEL_LIST)
    model = copy.deepcopy(models["response"]["model"][0])
    model.update(
        model_id=2002,
        price_info=[{"currency": "VND", "original_price": 80000.0, "current_price": 70000.0}],
        stock_info_v2={"summary_info": {"total_available_stock": 12}},
    )
    model.update(over)
    return model


def test_the_allowlist_keeps_the_price_stock_and_gallery_the_snapshot_needs():
    raw = json.loads((FIXTURES / "product.get_item_base_info.json").read_text("utf-8"))
    raw["response"]["item_list"][0].update(_base_item())
    kept = allowlist_payload(SHOPEE, shopee_api_endpoint(ep.ITEM_BASE_INFO), raw)
    item = kept["response"]["item_list"][0]
    assert item["price_info"] == [{"original_price": 150000.0, "current_price": 120000.0}]
    assert item["stock_info_v2"] == {"summary_info": {"total_available_stock": 30}}
    assert item["image"] == {"image_url_list": URLS, "image_id_list": IDS}
    raw_models = json.loads((FIXTURES / "product.get_model_list.json").read_text("utf-8"))
    kept_model = allowlist_payload(SHOPEE, shopee_api_endpoint(ep.MODEL_LIST), raw_models)
    model = kept_model["response"]["model"][0]
    assert set(model["price_info"][0]) == {"original_price", "current_price"}
    assert set(model["stock_info_v2"]) == {"summary_info"}
    assert set(model["stock_info_v2"]["summary_info"]) == {"total_available_stock"}


def test_item_snapshot_rows_carry_price_stock_and_gallery_as_read():
    rows = map_item_snapshots([_base_item()], {})
    (item,) = rows
    assert item == {
        "item_id": "1001",
        "price_min": 150000,
        "price_max": 150000,
        "selling_price_min": 120000,
        "selling_price_max": 120000,
        "total_available_stock": 30,
        "image": URLS[0],
        "image_urls": URLS,
        "image_ids": IDS,
    }
    parsed = ShopeeItemSnapshotRow.model_validate(item)
    fields = writers.snapshot_fields(parsed)
    assert (fields["list_price"], fields["current_price"], fields["stock"]) == (
        Decimal(150000),
        Decimal(120000),
        30,
    )
    assert (fields["image_urls"], fields["image_hashes"]) == (URLS, IDS)


def test_a_model_row_carries_its_own_price_and_stock():
    rows = map_item_snapshots([_base_item(has_model=True, price_info=None)], {"1001": [_model()]})
    item, model = rows
    assert "price_min" not in item and "selling_price_min" not in item
    assert model == {
        "item_id": "1001",
        "model_id": "2002",
        "origin_price": 80000,
        "promotion_price": 70000,
        "total_available_stock": 12,
    }
    fields = writers.snapshot_fields(ShopeeItemSnapshotRow.model_validate(model))
    assert (fields["list_price"], fields["current_price"], fields["stock"]) == (
        Decimal(80000),
        Decimal(70000),
        12,
    )


def test_a_field_the_answer_does_not_state_is_absent_never_zero():
    rows = map_item_snapshots([_base_item(price_info=None, stock_info_v2=None, image=None)], {})
    assert rows == [{"item_id": "1001"}]
    # a malformed gallery (the ids and URLs do not pair) is not posted
    odd = map_item_snapshots(
        [_base_item(image={"image_url_list": URLS, "image_id_list": IDS[:1]})], {}
    )
    assert "image_urls" not in odd[0] and "image_ids" not in odd[0]


def _bundle(rule: dict[str, Any], **over: Any) -> dict[str, Any]:
    answer = _answer(
        "bundle_deal.get_bundle_deal_list_docschema.json",
        "/api/v2/bundle_deal/get_bundle_deal_list",
    )
    entry = copy.deepcopy(answer["response"]["bundle_deal_list"][0])
    entry.update(
        bundle_deal_id=3001,
        name="Mua 2 giảm 10%",
        start_time=1_797_733_800,
        end_time=1_797_733_800 + 86400,
        bundle_deal_rule=rule,
        purchase_limit=3,
    )
    entry.update(over)
    return entry


def test_the_allowlist_keeps_the_combo_name_and_rule():
    raw = json.loads(
        (FIXTURES / "bundle_deal.get_bundle_deal_list_docschema.json").read_text("utf-8")
    )
    kept = allowlist_payload(SHOPEE, "api.bundle_deal.get_bundle_deal_list", raw)
    (entry,) = kept["response"]["bundle_deal_list"]
    assert set(entry) == {
        "bundle_deal_id",
        "name",
        "start_time",
        "end_time",
        "bundle_deal_rule",
        "purchase_limit",
    }
    assert set(entry["bundle_deal_rule"]["additional_tiers"][0]) == {
        "min_amount",
        "fix_price",
        "discount_value",
        "discount_percentage",
    }


def test_a_percent_combo_maps_to_its_tiers():
    rule = {
        "rule_type": 2,
        "discount_percentage": 10,
        "min_amount": 2,
        "additional_tiers": [{"min_amount": 3, "discount_percentage": 15}],
    }
    (row,) = map_combos([_bundle(rule)])
    assert row == {
        "combo_id": "3001",
        "program_name": "Mua 2 giảm 10%",
        "starts_at": "2026-12-20T09:30:00",
        "ends_at": "2026-12-21T09:30:00",
        "discount_type": "pct",
        "tiers": [{"qty": 2, "value": 10}, {"qty": 3, "value": 15}],
        "usage_limit": 3,
    }
    ShopeeComboSettingRow.model_validate(row)


@pytest.mark.parametrize(
    ("rule", "kind", "value"),
    [
        ({"rule_type": 1, "fix_price": 99000.0, "min_amount": 2}, "special_price", 99000),
        ({"rule_type": 3, "discount_value": 15000.0, "min_amount": 2}, "amount", 15000),
    ],
)
def test_a_fixed_price_or_amount_combo_maps_to_its_kind(rule, kind, value):
    (row,) = map_combos([_bundle(rule)])
    assert (row["discount_type"], row["tiers"]) == (kind, [{"qty": 2, "value": value}])
    ShopeeComboSettingRow.model_validate(row)


def test_a_combo_with_an_unknown_rule_posts_no_tiers_and_never_a_status():
    (row,) = map_combos([_bundle({"rule_type": 9, "min_amount": 2})])
    assert "tiers" not in row and "discount_type" not in row
    # the API's time_status numbers differ from the Connector's: no status is posted
    assert "status" not in row
    ShopeeComboSettingRow.model_validate(row)
    assert map_combos([_bundle({"rule_type": 2}, name="")]) == []


# -- partial-source rule and precedence (real gateway + writer) ------------------------------


async def test_an_api_read_without_stock_keeps_the_connector_stock_and_adds_no_snapshot(session):
    shop = await _shop(session)
    await _ingest(session, shop, [_connector_row(price=90000, stock=30)], T1, "extension")
    await _ingest(session, shop, [_api_row(price=90000, stock=None)], T2, "api")
    (snap,) = await _snaps(session, shop)
    assert (snap.stock, snap.source) == (30, "extension")
    # the API read saw the same state: it confirms it instead of inserting
    assert snap.last_confirmed_at is not None


async def test_an_api_price_change_adds_one_snapshot_and_keeps_the_connector_stock(session):
    shop = await _shop(session)
    await _ingest(session, shop, [_connector_row(price=90000, stock=30)], T1, "extension")
    await _ingest(session, shop, [_api_row(price=80000, stock=None)], T2, "api")
    first, second = await _snaps(session, shop)
    assert (second.current_price, second.stock, second.source) == (Decimal(80000), 30, "api")
    assert first.stock == 30  # never cleared


async def test_a_connector_post_after_an_api_post_does_not_overwrite_api_columns(session):
    shop = await _shop(session)
    await _ingest(session, shop, [_api_row(price=80000, stock=25)], T1, "api")
    await _ingest(session, shop, [_connector_row(price=90000, stock=30)], T2, "extension")
    (snap,) = await _snaps(session, shop)
    assert (snap.current_price, snap.stock, snap.source) == (Decimal(80000), 25, "api")
    # a disagreeing lower-ranked read does not confirm the API state either
    assert snap.last_confirmed_at is None


async def test_a_connector_post_fills_what_the_api_snapshot_holds_empty(session):
    shop = await _shop(session)
    await _ingest(session, shop, [_api_row(price=80000, stock=25)], T1, "api")
    await _ingest(session, shop, [_connector_row(price=90000, stock=30, likes=7)], T2, "extension")
    first, second = await _snaps(session, shop)
    assert second.likes == 7
    # the API's columns and provenance stay with the higher writer
    assert (second.current_price, second.stock) == (Decimal(80000), 25)
    assert (second.source, second.source_rank, second.raw_payload_id) == (
        "api",
        first.source_rank,
        first.raw_payload_id,
    )


async def test_an_api_snapshot_is_read_back_by_the_as_of_price_reader(session):
    shop = await _shop(session)
    await _ingest(session, shop, [_api_row(price=80000, stock=25)], T1, "api")
    line = ShopeeOrderLine(
        shop_id=shop.id,
        platform="shopee",
        item_id="1001",
        variation_id="",
        ordered_at=datetime.fromisoformat(T3),
    )
    history = await load_history(session, shop.id, [line])
    (snap,) = history[("shopee", "1001", "")]
    assert (snap.list_price, snap.current_price) == (Decimal(100000), Decimal(80000))


# -- gallery history -------------------------------------------------------------------------


async def test_the_gallery_is_stored_with_shopee_image_ids_and_a_change_is_a_new_snapshot(
    session,
):
    shop = await _shop(session)
    await _ingest(session, shop, [_api_row(gallery=(URLS, IDS))], T1, "api")
    await _ingest(session, shop, [_api_row(gallery=(URLS, IDS))], T2, "api")
    reordered = (list(reversed(URLS)), list(reversed(IDS)))
    await _ingest(session, shop, [_api_row(gallery=reordered)], T3, "api")
    first, second = await _snaps(session, shop)
    assert (first.image_urls, first.image_hashes) == (URLS, IDS)
    assert (second.image_urls, second.image_hashes) == reordered
    assets = await _rows(session, ProductImageAsset, shop)
    assert sorted((a.image_hash, a.storage_path) for a in assets) == sorted(zip(IDS, URLS))


async def test_a_connector_read_keeps_the_cover_only_rule_and_never_clears_the_api_gallery(
    session,
):
    shop = await _shop(session)
    await _ingest(session, shop, [_connector_row(cover="vn-img-cover")], T1, "extension")
    (snap,) = await _snaps(session, shop)
    assert (snap.image_urls, snap.image_hashes) == (["vn-img-cover"], [])
    await _ingest(session, shop, [_api_row(gallery=(URLS, IDS))], T2, "api")
    await _ingest(session, shop, [_connector_row(cover="vn-img-cover")], T3, "extension")
    latest = (await _snaps(session, shop))[-1]
    assert (latest.image_urls, latest.image_hashes, latest.source) == (URLS, IDS, "api")
    assert len(await _snaps(session, shop)) == 2  # the Connector's cover moved nothing
    assert await _rows(session, ProductImageAsset, shop) != []


# -- the pulls ---------------------------------------------------------------------------------


def _priced_products() -> dict[str, Any]:
    answers = product_answers()
    item = answers[ep.ITEM_BASE_INFO]["response"]["item_list"][0]
    item.update(
        price_info=None,
        stock_info_v2={"summary_info": {"total_available_stock": 12}},
        image={"image_url_list": URLS, "image_id_list": IDS},
    )
    model = answers[ep.MODEL_LIST]["response"]["model"][0]
    model.update(
        price_info=[{"original_price": 80000.0, "current_price": 70000.0}],
        stock_info_v2={"summary_info": {"total_available_stock": 12}},
    )
    return answers


async def test_the_products_pull_posts_snapshots_with_no_extra_call(session):
    shop = await _shop(session)
    client = FakeShopee(_priced_products())
    outcome = await shopee_api.pull(session, shop.id, "products", client=client, now=PULL_NOW)
    assert outcome.state == "ok"
    # item list, base info, the one item's models: the same three reads as before
    assert [c[0] for c in client.calls] == [ep.ITEM_LIST, ep.ITEM_BASE_INFO, ep.MODEL_LIST]
    snaps = {s.variation_id: s for s in await _rows(session, PlatformItemSnapshot, shop)}
    assert (snaps[""].image_hashes, snaps[""].stock, snaps[""].source) == (IDS, 12, "api")
    assert (snaps["2002"].list_price, snaps["2002"].current_price) == (
        Decimal(80000),
        Decimal(70000),
    )
    assert len(await _rows(session, ProductImageAsset, shop)) == 2


async def test_a_failed_model_read_writes_no_snapshot(session):
    shop = await _shop(session)
    answers = _priced_products()
    answers[ep.MODEL_LIST] = ShopeeError("error_system_busy", "busy")
    outcome = await shopee_api.pull(
        session, shop.id, "products", client=FakeShopee(answers), now=PULL_NOW
    )
    assert (outcome.state, outcome.posts) == ("shopee_error", 0)
    assert await _rows(session, PlatformItemSnapshot, shop) == []
    assert await _rows(session, ProductImageAsset, shop) == []


def _with_bundles(answers: dict[str, Any]) -> dict[str, Any]:
    rule = {"rule_type": 2, "discount_percentage": 10, "min_amount": 2}
    entry = _bundle(rule)
    raw = json.loads(
        (FIXTURES / "bundle_deal.get_bundle_deal_list_docschema.json").read_text("utf-8")
    )

    def respond(params: Mapping[str, Any], _body: Mapping[str, Any]) -> dict[str, Any]:
        out = copy.deepcopy(raw)
        out["response"]["more"] = False
        out["response"]["bundle_deal_list"] = [entry] if params["time_status"] == 3 else []
        return out

    return {**answers, ep.BUNDLE_DEAL_LIST: respond}


async def test_the_promotions_pull_posts_the_combo_list_as_combo_settings(session):
    shop = await _shop(session)
    client = FakeShopee(_with_bundles(promotion_answers()))
    outcome = await shopee_api.pull(session, shop.id, "promotions", client=client, now=PULL_NOW)
    assert outcome.state == "ok"
    combos = [p for p in await _rows(session, PlatformPromotion, shop) if p.promo_type == "bundle"]
    (combo,) = combos
    assert (combo.program_name, combo.source) == ("Mua 2 giảm 10%", "api")
    assert combo.extra["combo_id"] == 3001
    assert combo.extra["tiers"] == [{"qty": 2, "value": 10}]
    # one list read per status (upcoming, ongoing): two calls a day per shop
    bundle_calls = [c for c in client.calls if c[0] == ep.BUNDLE_DEAL_LIST]
    assert sorted(c[1]["time_status"] for c in bundle_calls) == [2, 3]
