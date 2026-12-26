"""SAPI-R1 A9 (spec G-1218-shopee-api v3 §6.5 contract, §9): every Shopee API endpoint the puller
reads has its own payload allowlist entry, and no saved sandbox response keeps a buyer field
(name, username, phone, email, address, note, tracking, buyer message), masked or not.

The fixtures under ``tests/fixtures/shopee_api/`` carry the field paths of the SAPI-V0 sandbox
captures (or, where the sandbox list was empty, of Shopee's API reference: ``*_docschema.json``)
with synthetic values; every buyer field holds ``PII-MARKER``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from juli_backend.services.privacy.payload_allowlist import (
    FORBIDDEN_FRAGMENT_EXCEPTIONS,
    FORBIDDEN_FRAGMENT_PATH_EXCEPTIONS,
    SHOPEE,
    UnknownPayloadEndpoint,
    allowlist_payload,
    forbidden_keys,
    shopee_api_endpoint,
    spec_for,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "shopee_api"
PII_MARKER = "PII-MARKER"

#: the R1 reads (spec §6.3 rows 2-6) -> their saved sandbox response
R1_FIXTURES = {
    "/api/v2/order/get_order_list": "order.get_order_list.json",
    "/api/v2/order/get_order_detail": "order.get_order_detail.json",
    "/api/v2/payment/get_escrow_list": "payment.get_escrow_list_docschema.json",
    "/api/v2/payment/get_escrow_detail_batch": "payment.get_escrow_detail_batch.json",
    "/api/v2/product/get_item_list": "product.get_item_list.json",
    "/api/v2/product/get_item_base_info": "product.get_item_base_info.json",
    "/api/v2/product/get_model_list": "product.get_model_list.json",
    "/api/v2/discount/get_discount_list": "discount.get_discount_list_docschema.json",
    "/api/v2/add_on_deal/get_add_on_deal_list": "add_on_deal.get_add_on_deal_list_docschema.json",
    "/api/v2/voucher/get_voucher_list": "voucher.get_voucher_list_docschema.json",
    "/api/v2/returns/get_return_list": "returns.get_return_list_docschema.json",
    # SAPI-R1-unhoused (D666): API reference fields (the sandbox list was empty)
    "/api/v2/bundle_deal/get_bundle_deal_list": "bundle_deal.get_bundle_deal_list_docschema.json",
    # Q268: API reference fields (the sandbox lists were empty)
    "/api/v2/shop_flash_sale/get_shop_flash_sale_list": (
        "shop_flash_sale.get_shop_flash_sale_list_docschema.json"
    ),
    "/api/v2/follow_prize/get_follow_prize_list": (
        "follow_prize.get_follow_prize_list_docschema.json"
    ),
}
#: the R2 ads reads (spec §6.3 ads row; API reference fields: the sandbox list was empty)
R2_FIXTURES = {
    "/api/v2/ads/get_product_level_campaign_id_list": (
        "ads.get_product_level_campaign_id_list_docschema.json"
    ),
    "/api/v2/ads/get_product_campaign_daily_performance": (
        "ads.get_product_campaign_daily_performance_docschema.json"
    ),
    # Q209 owner A: the affiliate pull reads the shop totals only
    "/api/v2/ams/get_performance_data_update_time": (
        "ams.get_performance_data_update_time_docschema.json"
    ),
    "/api/v2/ams/get_shop_performance": "ams.get_shop_performance_docschema.json",
    # SAPI-R2-affiliate-detail (D639): API reference fields (the sandbox has no AMS data, Q250)
    "/api/v2/ams/get_conversion_report": "ams.get_conversion_report_docschema.json",
    "/api/v2/ams/get_product_performance": "ams.get_product_performance_docschema.json",
    "/api/v2/ams/get_affiliate_performance": "ams.get_affiliate_performance_docschema.json",
    "/api/v2/ams/get_targeted_campaign_list": "ams.get_targeted_campaign_list_docschema.json",
}
ALL_FIXTURES = {**R1_FIXTURES, **R2_FIXTURES}

#: the buyer fields Shopee returns on these reads (sandbox summary 2026-12-18 + API reference)
BUYER_KEYS = {
    "buyer_user_id",
    "buyer_user_name",
    "message_to_seller",
    "tracking_number",
    "user",
    "username",
    "email",
    "portrait",
    "text_reason",
    "image",
    "package_list",
}


def _load(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text("utf-8"))


def _keys(value: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(value, dict):
        for key, child in value.items():
            found.add(key)
            found |= _keys(child)
    elif isinstance(value, list):
        for child in value:
            found |= _keys(child)
    return found


def test_the_endpoint_name_is_the_module_and_the_call():
    assert shopee_api_endpoint("/api/v2/order/get_order_detail") == "api.order.get_order_detail"


@pytest.mark.parametrize("path", sorted(ALL_FIXTURES))
def test_every_r1_endpoint_has_its_own_allowlist(path):
    assert spec_for(SHOPEE, shopee_api_endpoint(path))


def test_an_unlisted_shopee_api_endpoint_is_refused():
    with pytest.raises(UnknownPayloadEndpoint):
        spec_for(SHOPEE, shopee_api_endpoint("/api/v2/order/get_buyer_invoice_info"))


@pytest.mark.parametrize("path", sorted(R1_FIXTURES))
def test_the_fixture_carries_buyer_fields_to_drop(path):
    """The A9 proof is only as good as its input: the order, escrow and return answers do hold
    buyer data before the allowlist."""
    raw = _load(R1_FIXTURES[path])
    if path.endswith(("get_order_detail", "get_escrow_detail_batch", "get_return_list")):
        assert PII_MARKER in json.dumps(raw)


@pytest.mark.parametrize("path", sorted(ALL_FIXTURES))
def test_each_saved_response_keeps_zero_buyer_fields(path):
    kept = allowlist_payload(SHOPEE, shopee_api_endpoint(path), _load(ALL_FIXTURES[path]))
    assert PII_MARKER not in json.dumps(kept, ensure_ascii=False)
    keys = _keys(kept)
    buyer_keys = BUYER_KEYS
    if path == "/api/v2/product/get_item_base_info":
        # D666: here ``image`` is the item's own gallery (seller content), URLs and ids only;
        # on the returns read it is the buyer's evidence photo and stays refused
        assert set(kept["response"]["item_list"][0]["image"]) == {"image_url_list", "image_id_list"}
        buyer_keys = BUYER_KEYS - {"image"}
    assert not keys & buyer_keys, keys & buyer_keys
    assert forbidden_keys(shopee_api_endpoint(path), kept) == []
    assert kept.get("response"), "the allowlist must keep the answer it is for"


def test_the_order_detail_keeps_what_the_order_lines_need():
    kept = allowlist_payload(
        SHOPEE,
        shopee_api_endpoint("/api/v2/order/get_order_detail"),
        _load(R1_FIXTURES["/api/v2/order/get_order_detail"]),
    )
    order = kept["response"]["order_list"][0]
    assert {"order_sn", "order_status", "create_time", "update_time", "pay_time"} <= set(order)
    assert {
        "item_id",
        "item_sku",
        "model_id",
        "model_sku",
        "model_name",
        "model_original_price",
        "model_discounted_price",
        "model_quantity_purchased",
    } <= set(order["item_list"][0])


def test_the_escrow_keeps_the_fee_lines_and_drops_the_buyer_payment():
    kept = allowlist_payload(
        SHOPEE,
        shopee_api_endpoint("/api/v2/payment/get_escrow_detail_batch"),
        _load(R1_FIXTURES["/api/v2/payment/get_escrow_detail_batch"]),
    )
    detail = kept["response"][0]["escrow_detail"]
    assert set(detail) == {"order_sn", "order_income"}
    assert {"escrow_amount", "commission_fee", "service_fee", "seller_transaction_fee"} <= set(
        detail["order_income"]
    )


def test_the_ads_performance_keeps_the_campaign_counts_and_money_only():
    kept = allowlist_payload(
        SHOPEE,
        "api.ads.get_product_campaign_daily_performance",
        _load(R2_FIXTURES["/api/v2/ads/get_product_campaign_daily_performance"]),
    )
    (shop,) = kept["response"]
    assert set(shop) == {"campaign_list"}  # Shopee's shop id is not kept
    (campaign,) = shop["campaign_list"]
    assert set(campaign) == {"campaign_id", "ad_name", "metrics_list"}
    assert set(campaign["metrics_list"][0]) == {
        "date",
        "impression",
        "clicks",
        "expense",
        "broad_gmv",
        "broad_order",
        "direct_gmv",
        "direct_order",
    }


def test_the_affiliate_reads_keep_the_shop_totals_only():
    """Q209 owner A: shop totals; no product, KOL, buyer or conversion field is kept."""
    marker = allowlist_payload(
        SHOPEE,
        "api.ams.get_performance_data_update_time",
        _load(R2_FIXTURES["/api/v2/ams/get_performance_data_update_time"]),
    )
    assert set(marker["response"]) == {"last_report_date"}
    shop = allowlist_payload(
        SHOPEE,
        "api.ams.get_shop_performance",
        _load(R2_FIXTURES["/api/v2/ams/get_shop_performance"]),
    )
    assert set(shop["response"]) == {
        "sales",
        "gross_item_sold",
        "orders",
        "clicks",
        "est_commission",
        "roi",
        "total_buyers",
        "new_buyers",
        "fetched_date_range",
    }


AMS_DETAIL = (
    "/api/v2/ams/get_conversion_report",
    "/api/v2/ams/get_product_performance",
    "/api/v2/ams/get_affiliate_performance",
    "/api/v2/ams/get_targeted_campaign_list",
)


@pytest.mark.parametrize("path", AMS_DETAIL)
def test_the_affiliate_detail_fixture_carries_the_names_to_drop(path):
    """The proof is only as good as its input: each answer holds an affiliate name, a buyer
    status, an item name or an editor's email before the allowlist."""
    assert PII_MARKER in json.dumps(_load(R2_FIXTURES[path]))


def test_the_affiliate_detail_reads_keep_ids_and_numbers_never_a_name():
    """D639, spec §6.5: affiliate ids kept, affiliate names dropped; no buyer field."""
    conversion = allowlist_payload(
        SHOPEE,
        "api.ams.get_conversion_report",
        _load(R2_FIXTURES["/api/v2/ams/get_conversion_report"]),
    )["response"]
    [order] = conversion["list"]
    assert set(order) == {
        "order_sn",
        "order_status",
        "verified_status",
        "place_order_time",
        "order_completed_time",
        "conversion_completed_time",
        "linked_mcn",
        "channel",
        "order_type",
        "campaign_partner",
        "items",
    }
    assert set(order["items"][0]) == {
        "item_id",
        "model_id",
        "price",
        "qty",
        "seller_campaign_type",
        "purchase_value",
        "refund_amount",
        "item_brand_commission",
    }
    metrics = {
        "sales",
        "items_sold",
        "orders",
        "clicks",
        "est_commission",
        "roi",
        "total_buyers",
        "new_buyers",
    }
    for path, key in (
        ("/api/v2/ams/get_product_performance", "item_id"),
        ("/api/v2/ams/get_affiliate_performance", "affiliate_id"),
    ):
        kept = allowlist_payload(SHOPEE, shopee_api_endpoint(path), _load(R2_FIXTURES[path]))
        assert set(kept["response"]) == {"list", "has_more", "fetched_date_range"}
        assert set(kept["response"]["list"][0]) == {key} | metrics
    campaigns = allowlist_payload(
        SHOPEE,
        "api.ams.get_targeted_campaign_list",
        _load(R2_FIXTURES["/api/v2/ams/get_targeted_campaign_list"]),
    )["response"]
    assert set(campaigns["campaign_list"][0]) == {
        "campaign_id",
        "campaign_name",
        "campaign_status",
        "period_start_time",
        "period_end_time",
        "min_rate",
        "max_rate",
    }


def test_gmv_max_content_and_open_campaign_reads_stay_unlisted():
    """GMV Max is SAPI-V1 (D639 c); content performance and the open-campaign products are not
    read: no allowlist, so no call of them can be stored."""
    for call in (
        "get_content_performance",
        "get_open_campaign_added_product",
    ):
        with pytest.raises(UnknownPayloadEndpoint):
            spec_for(SHOPEE, shopee_api_endpoint(f"/api/v2/ams/{call}"))
    with pytest.raises(UnknownPayloadEndpoint):
        spec_for(SHOPEE, shopee_api_endpoint("/api/v2/ads/get_gms_campaign_performance"))


def test_the_combo_name_exception_is_scoped_to_its_one_path():
    """D666: the combo title ``name`` is allowed on the combo list at
    ``response.bundle_deal_list.name`` only: never a global key exception, never at another path
    of the same endpoint, never on another endpoint."""
    combo = "api.bundle_deal.get_bundle_deal_list"
    assert "name" not in FORBIDDEN_FRAGMENT_EXCEPTIONS
    follow = "api.follow_prize.get_follow_prize_list"
    assert FORBIDDEN_FRAGMENT_PATH_EXCEPTIONS == {
        (combo, "response.bundle_deal_list.name"),
        (follow, "response.follow_prize_list.follow_prize_name"),
    }
    assert "follow_prize_name" not in FORBIDDEN_FRAGMENT_EXCEPTIONS
    assert forbidden_keys(follow, spec_for(SHOPEE, follow)) == []
    # the follow prize title is refused on the combo list, the combo name on the follow prize list
    assert forbidden_keys(combo, {"response": {"follow_prize_list": {"follow_prize_name": 1}}})
    assert forbidden_keys(follow, {"response": {"bundle_deal_list": {"name": 1}}})
    assert forbidden_keys(combo, spec_for(SHOPEE, combo)) == []
    assert forbidden_keys(combo, {"response": {"bundle_deal_list": [{"name": "x"}]}}) == []
    # the same key elsewhere is refused
    assert forbidden_keys(combo, {"response": {"name": True}}) == ["response.name"]
    assert forbidden_keys(
        combo, {"response": {"bundle_deal_list": {"bundle_deal_rule": {"name": True}}}}
    ) == ["response.bundle_deal_list.bundle_deal_rule.name"]
    other = "api.discount.get_discount_list"
    assert forbidden_keys(other, {"response": {"bundle_deal_list": {"name": True}}}) == [
        "response.bundle_deal_list.name"
    ]


def test_the_gallery_lists_keep_scalars_only():
    """D666: ``image_url_list`` / ``image_id_list`` keep their strings; an object slipped into
    either list is dropped (``SCALAR_LIST``), and no other key of ``image`` is kept."""
    raw = {
        "response": {
            "item_list": [
                {
                    "item_id": 1,
                    "image": {
                        "image_url_list": ["https://x/a", {"email": "PII-MARKER"}],
                        "image_id_list": ["a"],
                        "image_ratio": "1:1",
                    },
                }
            ]
        }
    }
    kept = allowlist_payload(SHOPEE, "api.product.get_item_base_info", raw)
    image = kept["response"]["item_list"][0]["image"]
    assert image == {"image_url_list": ["https://x/a"], "image_id_list": ["a"]}
