"""Field allowlist for every raw platform payload Juli stores (ADR-116 §4, D76; grill D5, D8).

Applied before every raw write: the bronze order / return appends
(``services/etl/bronze_append.py``), the batch-reconcile order pages
(``services/cdp_batch/partition_checkpoints.py``) and the Connector ingest
gateway (``services/ingest/gateway.py``). Anything not listed is dropped at any
depth; buyer name, phone, address, e-mail and messages are never listed
(``FORBIDDEN_KEY_FRAGMENTS`` + ``tests/unit/test_payload_allowlist.py``).

How each list was derived -- from what downstream code reads off the STORED
payload, not from what the platform sends:

- ``tiktok`` / ``orders.raw`` (a ``normalize_order`` row): the bronze writer and
  the bronze handoff (``order_id``, ``tiktok_order_id``, ``update_time``), the
  Shared Compute promotion (``order_id``), ``etl.transform._transform_order``
  (status, amounts, ``payment.*``, ``buyer_id``, currency, the five timestamps,
  ``cancel_reason``, ``is_seller_fault``), ``normalize_order``'s own inputs so a
  stored row re-normalizes to the same value (``id``, ``status``,
  ``payment.currency``, ``cancellation_initiator``) and
  ``expand_order_line_items`` (``line_items[]`` ids, price, quantity).
  ``user_id`` is NOT kept: ``normalize_order`` has already copied it to
  ``buyer_id``, which is stored as the shop's pseudonym.
- ``tiktok`` / ``returns.raw`` (a ``normalize_return`` / ``normalize_cancellation``
  row): the writer / handoff / promotion ids, ``etl.transform._transform_return``
  (ids, ``refund_amount``, ``buyer_id``, product / SKU, type, condition, reason,
  status fields, timestamps) and the normalizers' inputs (``id``, ``cancel_id``,
  ``refund`` / ``refund_amount`` totals, ``return_line_items[]`` /
  ``cancel_line_items[]`` ids, the platform's reason label).
- ``tiktok`` / ``orders.reconcile_page``: the batch-reconcile page envelope --
  ``records[]`` as an order row, ``_batch_reconcile`` the resume cursor
  ``recover_checkpoint_from_bronze`` reads.
- ``tiktok`` / ``orders.diagnosis_snapshot`` (an ``orders/search`` order as the
  Partner API returns it, written to the shop diagnosis snapshot's
  ``orders.json``): what ``services/shop_diagnosis`` and
  ``optimize_product.order_windows`` read -- ``id``, ``status``, ``create_time``,
  ``payment.sub_total``, ``line_items[]`` (``product_id``, ``sale_price``,
  ``is_gift``, ``platform_discount``, ``seller_discount``). No buyer id at all.
- ``tiktok`` / ``webhook.order`` / ``webhook.return`` / ``webhook.other`` /
  ``webhook.unknown`` (a webhook delivery, envelope and ``data``, as
  ``workflow_webhook_signals.payload`` and ``webhook_raw_events.raw_body`` keep it;
  owner decision D16): no code reads either column back, so each keeps what
  explains a delivery after the fact and keys it again -- the envelope (``type``,
  ``shop_id``, ``timestamp``, ``tts_notification_id``), the ids
  ``etl.event_id.extract_event_id`` keys on, and the event's own ids, statuses
  and times per Partner Center's webhook pages. ``webhook.unknown`` (a type not
  in the catalog) keeps the envelope only. Free text (``reason``, ``message``,
  ``comment``, ``note``) is never listed; a ``buyer_id`` is pseudonymised when
  the shop is known and dropped otherwise (``services/tiktok/webhook_redaction``).
- ``<platform>`` / ``ingest.<dataset>``: the Connector body (``IngestBody``) with
  each row limited to its dataset's declared row fields, built from
  ``services/ingest/mapping.DATASETS`` so a new dataset is covered when it is
  declared. The row's open ``extra`` object keeps numbers / booleans / nulls only;
  a string there could carry free text, so it is dropped from the raw copy.

REASONS (owner decision A, audit gap 5): ``cancel_reason``, ``return_reason``,
``return_reason_text`` and ``cancel_reason_text`` are listed as a :class:`ReasonRule`,
not ``True``: a reason code or a catalogued platform label is kept, any other value
(free text a buyer may have typed) is stored as ``"other"`` (``reason_labels``).

FAIL CLOSED. An unknown (platform, endpoint) raises :class:`UnknownPayloadEndpoint`
and the caller stores nothing: an unlisted endpoint is a code path nobody has
reviewed yet, so refusing the write is safer than guessing which ids are safe.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from typing import Any

from juli_backend.services.privacy.reason_labels import safe_reason

#: A spec maps a key to ``True`` (keep a scalar value) or to a nested spec (keep
#: an object / list of objects filtered by it; a scalar there is kept as-is).
Spec = Mapping[str, Any]

#: Keep any key of this object, but only number / boolean / null values.
OPEN_NUMERIC = object()
#: Keep a list of scalars (strings / numbers), dropping any object or list inside it. Only for keys
#: whose items are platform ids or URLs (D666: the Shopee gallery's image URLs and image ids).
SCALAR_LIST = object()

TIKTOK = "tiktok"


@dataclass(frozen=True)
class ReasonRule:
    """Keep a scalar reason only as a code or a catalogued label; else ``"other"``."""

    platform: str
    field: str

    def apply(self, value: Any) -> Any:
        return safe_reason(self.platform, self.field, value)


ORDERS_RAW = "orders.raw"
RETURNS_RAW = "returns.raw"
ORDERS_RECONCILE_PAGE = "orders.reconcile_page"
ORDERS_DIAGNOSIS_SNAPSHOT = "orders.diagnosis_snapshot"
WEBHOOK_ORDER = "webhook.order"
WEBHOOK_RETURN = "webhook.return"
WEBHOOK_OTHER = "webhook.other"
WEBHOOK_UNKNOWN = "webhook.unknown"
INGEST_PREFIX = "ingest."

#: No listed key may contain one of these (case-insensitive). A test walks every spec.
FORBIDDEN_KEY_FRAGMENTS: tuple[str, ...] = (
    "name",
    "phone",
    "mobile",
    "email",
    "address",
    "recipient",
    "message",
    "note",
    "avatar",
    "nickname",
    "cpf",
    "district",
    "city",
    "street",
    "zip",
    "postal",
    "user_id",
)
#: Allowed despite a fragment match: product / platform data, not the buyer. The variation
#: (Shopee 'model'), promotion program, promotion, voucher and ad campaign names are the
#: seller's own listing text (ADR-117 §3).
FORBIDDEN_FRAGMENT_EXCEPTIONS: frozenset[str] = frozenset(
    {
        "item_name",
        "variation_name",
        "program_name",
        "promotion_name",
        "campaign_name",
        "model_name",
        "voucher_name",
        # SAPI-R1: the seller's own programme names on the Shopee API promotion lists
        "discount_name",
        "add_on_deal_name",
        # SAPI-R2: the seller's own ad campaign name on the Shopee API ads performance read
        "ad_name",
    }
)
#: Allowed despite a fragment match at ONE key path of ONE endpoint only, never as a key anywhere
#: else (a bare ``name`` is too broad to allow globally). SAPI-R1-unhoused (D666): the combo title
#: on the Shopee API combo list; Q268: the follow prize title on the follow prize list.
FORBIDDEN_FRAGMENT_PATH_EXCEPTIONS: frozenset[tuple[str, str]] = frozenset(
    {
        ("api.bundle_deal.get_bundle_deal_list", "response.bundle_deal_list.name"),
        (
            "api.follow_prize.get_follow_prize_list",
            "response.follow_prize_list.follow_prize_name",
        ),
    }
)


def forbidden_keys(endpoint: str, value: Any, prefix: str = "") -> list[str]:
    """The key paths (``a.b.c``; a list adds no step) of ``value`` -- an allowlist spec or a
    payload -- whose key matches :data:`FORBIDDEN_KEY_FRAGMENTS`, less the global exceptions and
    this endpoint's path exceptions. Empty = clean."""
    found: list[str] = []
    if isinstance(value, list):
        for item in value:
            found.extend(forbidden_keys(endpoint, item, prefix))
        return found
    if not isinstance(value, Mapping):
        return found
    for key, child in value.items():
        path = f"{prefix}{key}"
        lowered = str(key).lower()
        if (
            key not in FORBIDDEN_FRAGMENT_EXCEPTIONS
            and (endpoint, path) not in FORBIDDEN_FRAGMENT_PATH_EXCEPTIONS
            and any(fragment in lowered for fragment in FORBIDDEN_KEY_FRAGMENTS)
        ):
            found.append(path)
        found.extend(forbidden_keys(endpoint, child, f"{path}."))
    return found


_AMOUNT: Spec = {
    "currency": True,
    "total_amount": True,
    "payment_amount": True,
    "sub_total": True,
}
_REFUND_AMOUNT: Spec = {
    "currency": True,
    "refund_total": True,
    "total_amount": True,
    "refund_subtotal": True,
    "refund_shipping_fee": True,
    "refund_tax": True,
}

TIKTOK_ORDER_SPEC: Spec = {
    "order_id": True,
    "id": True,
    "tiktok_order_id": True,
    "buyer_id": True,
    "status": True,
    "order_status": True,
    "total_amount": True,
    "payment_amount": True,
    "currency": True,
    "payment": _AMOUNT,
    "create_time": True,
    "update_time": True,
    "payment_time": True,
    "paid_time": True,
    "ship_time": True,
    "shipping_time": True,
    "delivery_time": True,
    "delivered_time": True,
    "cancel_reason": ReasonRule(TIKTOK, "cancel_reason"),
    "cancellation_initiator": True,
    "is_seller_fault": True,
    "line_items": {
        "id": True,
        "sku_id": True,
        "product_id": True,
        "sale_price": True,
        "unit_price": True,
        "original_price": True,
        "quantity": True,
        "currency": True,
    },
}

_RETURN_LINE: Spec = {
    "sku_id": True,
    "product_id": True,
    "order_line_item_id": True,
    "return_line_item_id": True,
    "cancel_line_item_id": True,
    "refund_amount": _REFUND_AMOUNT,
}

TIKTOK_RETURN_SPEC: Spec = {
    "return_id": True,
    "id": True,
    "cancel_id": True,
    "tiktok_return_id": True,
    "order_id": True,
    "tiktok_order_id": True,
    "buyer_id": True,
    "product_id": True,
    "sku_id": True,
    "refund_amount": _REFUND_AMOUNT,
    "refund": _REFUND_AMOUNT,
    "return_type": True,
    "return_condition": True,
    "return_reason": ReasonRule(TIKTOK, "return_reason"),
    "return_reason_text": ReasonRule(TIKTOK, "return_reason_text"),
    "cancel_reason": ReasonRule(TIKTOK, "cancel_reason"),
    "cancel_reason_text": ReasonRule(TIKTOK, "cancel_reason_text"),
    "status": True,
    "return_status": True,
    "cancel_status": True,
    "create_time": True,
    "update_time": True,
    "return_line_items": _RETURN_LINE,
    "cancel_line_items": _RETURN_LINE,
}

TIKTOK_RECONCILE_PAGE_SPEC: Spec = {
    "records": TIKTOK_ORDER_SPEC,
    "_batch_reconcile": {
        "partition_date": True,
        "fetched_page_token": True,
        "next_page_token": True,
    },
}

TIKTOK_DIAGNOSIS_ORDER_SPEC: Spec = {
    "id": True,
    "status": True,
    "create_time": True,
    "update_time": True,
    "payment": _AMOUNT,
    "line_items": {
        "id": True,
        "sku_id": True,
        "product_id": True,
        "sale_price": True,
        "original_price": True,
        "platform_discount": True,
        "seller_discount": True,
        "is_gift": True,
        "currency": True,
    },
}

#: Every webhook envelope; ``data`` is filled in per kind below.
_WEBHOOK_ENVELOPE: dict[str, Any] = {
    "type": True,
    "shop_id": True,
    "timestamp": True,
    "tts_notification_id": True,
    "event_id": True,
}
#: The ids ``extract_event_id`` keys a webhook on, and the shop keys #68 uses.
_WEBHOOK_KEYS: dict[str, Any] = {
    "event_id": True,
    "order_id": True,
    "product_id": True,
    "sku_id": True,
    "seller_id": True,
    "shop_id": True,
    "create_time": True,
    "update_time": True,
}
_WEBHOOK_ORDER_DATA: Spec = {
    **_WEBHOOK_KEYS,
    "buyer_id": True,
    "order_status": True,
    "is_on_hold_order": True,
    "package_id": True,
    "sc_type": True,
    "role_type": True,
    "fulfillment_order_id": True,
    "fulfillment_order_status": True,
    "package_list": {
        "package_id": True,
        "sku_list": {"sku_id": True, "quantity": True},
    },
}
_WEBHOOK_RETURN_DATA: Spec = {
    **_WEBHOOK_KEYS,
    "buyer_id": True,
    "reverse_order_id": True,
    "reverse_order_status": True,
    "reverse_event_type": True,
    "reverse_type": True,
    "return_id": True,
    "return_status": True,
    "return_type": True,
    "return_role": True,
    "cancel_id": True,
    "cancel_status": True,
    "cancellations_role": True,
    "aftersales_request_id": True,
    "request_id": True,
    "rma_id": True,
    "status": True,
    "refund_id": True,
}
_WEBHOOK_OTHER_DATA: Spec = {
    **_WEBHOOK_KEYS,
    "id": True,
    "status": True,
    "product_status": True,
    "audit_status": True,
    "activity_id": True,
    "activity_status": True,
    "activity_type": True,
    "change_type": True,
    "change_time": True,
    "warehouse_id": True,
    "inbound_order_id": True,
    "fbt_order_id": True,
    "quantity": True,
    "available_quantity": True,
    "expiration_time": True,
}

# -- Shopee Open API (SAPI-R1, spec G-1218-shopee-api v3 §6.5 contract) -------------------------
# One entry per endpoint the server-side puller reads (``ingest/adapters/shopee_api``), named
# ``api.<module>.<call>``. Each answer passes its entry BEFORE the adapter maps it, so a buyer
# field never reaches the mapper or the stored ingest copy. Derived from what the adapter reads,
# within the field paths of the SAPI-V0 sandbox captures and Shopee's API reference. Never listed:
# ``buyer_user_id``, ``buyer_user_name``, ``message_to_seller``, ``package_list`` (carrier and
# parcel numbers), the return's ``user`` / ``text_reason`` / ``image`` / ``tracking_number``, and
# ``buyer_payment_info`` (the order_income lines carry the seller's side).
SHOPEE = "shopee"
SHOPEE_API_PREFIX = "api."


def shopee_api_endpoint(path: str) -> str:
    """``/api/v2/<module>/<call>`` -> the allowlist name ``api.<module>.<call>``."""
    parts = path.strip("/").split("/")
    return f"{SHOPEE_API_PREFIX}{parts[-2]}.{parts[-1]}"


def _shopee_answer(response: Spec) -> Spec:
    """Shopee's envelope: the request id and error code, never the free-text ``message``."""
    return {"request_id": True, "error": True, "response": response}


_SHOPEE_ORDER_ITEM: Spec = {
    "item_id": True,
    "item_sku": True,
    "model_id": True,
    "model_sku": True,
    "model_name": True,
    "model_original_price": True,
    "model_discounted_price": True,
    "model_quantity_purchased": True,
    "returned_qty": True,
    "add_on_deal": True,
    "add_on_deal_id": True,
    "main_item": True,
    "promotion_type": True,
    "promotion_id": True,
    "order_item_id": True,
}
_SHOPEE_ORDER_INCOME: Spec = {
    "escrow_amount": True,
    "commission_fee": True,
    "service_fee": True,
    "seller_transaction_fee": True,
    "actual_shipping_fee": True,
    "shopee_shipping_rebate": True,
    "buyer_paid_shipping_fee": True,
    "order_ams_commission_fee": True,
    "seller_return_refund": True,
    "seller_lost_compensation": True,
    "voucher_from_seller": True,
    "voucher_from_shopee": True,
    "seller_coin_cash_back": True,
    "withholding_vat_tax": True,
    "withholding_pit_tax": True,
    "order_original_price": True,
    "order_selling_price": True,
    "order_discounted_price": True,
}
#: the AMS performance metrics of a product or an affiliate row (SAPI-R2-affiliate-detail)
_AMS_METRICS: Spec = {
    "sales": True,
    "items_sold": True,
    "orders": True,
    "clicks": True,
    "est_commission": True,
    "roi": True,
    "total_buyers": True,
    "new_buyers": True,
}
#: ``price_info`` of an item without models or of a model (Shopee keeps a list of one)
_SHOPEE_PRICE_INFO: Spec = {"original_price": True, "current_price": True}
#: ``stock_info_v2``: the summary total only (no warehouse location ids)
_SHOPEE_STOCK_SUMMARY: Spec = {"summary_info": {"total_available_stock": True}}
#: one tier of a combo rule (the base rule and each ``additional_tiers`` entry)
_SHOPEE_COMBO_TIER: Spec = {
    "min_amount": True,
    "fix_price": True,
    "discount_value": True,
    "discount_percentage": True,
}
SHOPEE_API_SPECS: dict[str, Spec] = {
    "api.order.get_order_list": _shopee_answer(
        {"more": True, "next_cursor": True, "order_list": {"order_sn": True}}
    ),
    "api.order.get_order_detail": _shopee_answer(
        {
            "order_list": {
                "order_sn": True,
                "order_status": True,
                "create_time": True,
                "update_time": True,
                "pay_time": True,
                "currency": True,
                "item_list": _SHOPEE_ORDER_ITEM,
            }
        }
    ),
    "api.payment.get_escrow_list": _shopee_answer(
        {
            "more": True,
            "escrow_list": {"order_sn": True, "payout_amount": True, "escrow_release_time": True},
        }
    ),
    "api.payment.get_escrow_detail_batch": _shopee_answer(
        {"escrow_detail": {"order_sn": True, "order_income": _SHOPEE_ORDER_INCOME}}
    ),
    "api.product.get_item_list": _shopee_answer(
        {
            "has_next_page": True,
            "next_offset": True,
            "total_count": True,
            "item": {"item_id": True, "item_status": True, "update_time": True},
        }
    ),
    "api.product.get_item_base_info": _shopee_answer(
        {
            "item_list": {
                "item_id": True,
                "item_name": True,
                "item_sku": True,
                "item_status": True,
                "has_model": True,
                "create_time": True,
                "update_time": True,
                # SAPI-R1-unhoused (D666): price, stock and gallery for ``item_snapshot``
                "price_info": _SHOPEE_PRICE_INFO,
                "stock_info_v2": _SHOPEE_STOCK_SUMMARY,
                "image": {"image_url_list": SCALAR_LIST, "image_id_list": SCALAR_LIST},
            }
        }
    ),
    "api.product.get_model_list": _shopee_answer(
        {
            "model": {
                "model_id": True,
                "model_name": True,
                "model_sku": True,
                "model_status": True,
                # SAPI-R1-unhoused (D666): the model's own price and stock
                "price_info": _SHOPEE_PRICE_INFO,
                "stock_info_v2": _SHOPEE_STOCK_SUMMARY,
            }
        }
    ),
    # Q268: the flash sale list -> ``promotions`` (Flash Sale); counts and ids only
    "api.shop_flash_sale.get_shop_flash_sale_list": _shopee_answer(
        {
            "total_count": True,
            "flash_sale_list": {
                "timeslot_id": True,
                "flash_sale_id": True,
                "status": True,
                "start_time": True,
                "end_time": True,
                "enabled_item_count": True,
                "item_count": True,
                "type": True,
            },
        }
    ),
    # Q268: the follow prize list -> ``voucher_settings``; ``follow_prize_name`` is the seller's own
    # title, allowed at this one path only (``FORBIDDEN_FRAGMENT_PATH_EXCEPTIONS``)
    "api.follow_prize.get_follow_prize_list": _shopee_answer(
        {
            "more": True,
            "follow_prize_list": {
                "campaign_id": True,
                "campaign_status": True,
                "follow_prize_name": True,
                "start_time": True,
                "end_time": True,
                "usage_quantity": True,
                "claimed": True,
            },
        }
    ),
    # SAPI-R1-unhoused (D666): the combo list -> ``combo_settings``. ``name`` is the seller's own
    # combo title, allowed at this one path only (``FORBIDDEN_FRAGMENT_PATH_EXCEPTIONS``).
    "api.bundle_deal.get_bundle_deal_list": _shopee_answer(
        {
            "more": True,
            "bundle_deal_list": {
                "bundle_deal_id": True,
                "name": True,
                "start_time": True,
                "end_time": True,
                "purchase_limit": True,
                "bundle_deal_rule": {
                    **_SHOPEE_COMBO_TIER,
                    "rule_type": True,
                    "additional_tiers": _SHOPEE_COMBO_TIER,
                },
            },
        }
    ),
    "api.discount.get_discount_list": _shopee_answer(
        {
            "more": True,
            "discount_list": {
                "discount_id": True,
                "discount_name": True,
                "status": True,
                "start_time": True,
                "end_time": True,
            },
        }
    ),
    "api.add_on_deal.get_add_on_deal_list": _shopee_answer(
        {
            "more": True,
            "add_on_deal_list": {
                "add_on_deal_id": True,
                "add_on_deal_name": True,
                "promotion_type": True,
                "start_time": True,
                "end_time": True,
            },
        }
    ),
    "api.voucher.get_voucher_list": _shopee_answer(
        {
            "more": True,
            "voucher_list": {
                "voucher_id": True,
                "voucher_code": True,
                "voucher_name": True,
                "voucher_type": True,
                "reward_type": True,
                "usage_quantity": True,
                "current_usage": True,
                "start_time": True,
                "end_time": True,
                "discount_amount": True,
                "percentage": True,
            },
        }
    ),
    "api.returns.get_return_list": _shopee_answer(
        {
            "more": True,
            "return": {
                "return_sn": True,
                "order_sn": True,
                "status": True,
                "refund_amount": True,
                "needs_logistics": True,
                "return_solution": True,
                "create_time": True,
                "update_time": True,
            },
        }
    ),
    # SAPI-R2 (spec v3 §6.3 ads row): the CPC product campaigns and their daily counts and money
    # (no ratio, no Shopee shop id; ``cpc`` there is cost per conversion and is not kept)
    "api.ads.get_product_level_campaign_id_list": _shopee_answer(
        {"has_next_page": True, "campaign_list": {"campaign_id": True, "ad_type": True}}
    ),
    "api.ads.get_product_campaign_daily_performance": _shopee_answer(
        {
            "campaign_list": {
                "campaign_id": True,
                "ad_name": True,
                "metrics_list": {
                    "date": True,
                    "impression": True,
                    "clicks": True,
                    "expense": True,
                    "broad_gmv": True,
                    "broad_order": True,
                    "direct_gmv": True,
                    "direct_order": True,
                },
            }
        }
    ),
    # SAPI-R2 affiliate, Q209 owner A: the shop totals only (no product, KOL, buyer or
    # conversion read; those are SAPI-R2-affiliate-detail)
    "api.ams.get_performance_data_update_time": _shopee_answer({"last_report_date": True}),
    "api.ams.get_shop_performance": _shopee_answer(
        {
            "sales": True,
            "gross_item_sold": True,
            "orders": True,
            "clicks": True,
            "est_commission": True,
            "roi": True,
            "total_buyers": True,
            "new_buyers": True,
            "fetched_date_range": True,
        }
    ),
    # SAPI-R2-affiliate-detail (D639): what the adapter maps, nothing more. Never kept: the
    # affiliate's ``affiliate_name`` / ``affiliate_username`` (spec §6.5: ids kept, names dropped,
    # Q251), ``buyer_status``, ``item_name``, the campaign's ``last_editor`` (an email)
    "api.ams.get_conversion_report": _shopee_answer(
        {
            "has_more": True,
            "list": {
                "order_sn": True,
                "order_status": True,
                "verified_status": True,
                "place_order_time": True,
                "order_completed_time": True,
                "conversion_completed_time": True,
                "linked_mcn": True,
                "channel": True,
                "order_type": True,
                "campaign_partner": True,
                "items": {
                    "item_id": True,
                    "model_id": True,
                    "price": True,
                    "qty": True,
                    "seller_campaign_type": True,
                    "purchase_value": True,
                    "refund_amount": True,
                    "item_brand_commission": True,
                },
            },
        }
    ),
    "api.ams.get_product_performance": _shopee_answer(
        {"has_more": True, "fetched_date_range": True, "list": {"item_id": True, **_AMS_METRICS}}
    ),
    "api.ams.get_affiliate_performance": _shopee_answer(
        {
            "has_more": True,
            "fetched_date_range": True,
            "list": {"affiliate_id": True, **_AMS_METRICS},
        }
    ),
    "api.ams.get_targeted_campaign_list": _shopee_answer(
        {
            "total_count": True,
            "campaign_list": {
                "campaign_id": True,
                "campaign_name": True,
                "campaign_status": True,
                "period_start_time": True,
                "period_end_time": True,
                "min_rate": True,
                "max_rate": True,
            },
        }
    ),
}

# -- Raw market uploads (ETL-I1, D493, D600, migration 161) -----------------------------------
# What ``market_upload_raw.rows`` keeps, per upload kind, stored as ``{"rows": [...]}``. Public
# market data the owner collects in their own browser: the market-tool CSV's listing title, the
# seller's shop cell (shop name, shop-type suffix), link, ids and the site's numbers
# (``features/market/services/market_tool/csv_export.py``); the keyword collection's own format
# (``features/market/services/keywords/collection.py``). No buyer field exists in either.
MARKET_TOOL_CSV = "market.market_tool_csv"
MARKET_KEYWORD_COLLECTION = "market.keyword_collection"

_MARKET_TOOL_ROW: Spec = {
    "title": True,
    "shop": True,
    "link": True,
    "platform_shop_id": True,
    "platform_item_id": True,
    "price": True,
    "sold_30d": True,
    "revenue_30d": True,
    "rating": True,
    "days_tracked": True,
    "commission_pct": True,
    "sales_rhythm": True,
    "price_change_pct": True,
}

_KEYWORD_RECORD: Spec = {
    "source": True,
    "collected_on": True,
    "seed": True,
    "status": True,
    "total_volume": True,
    "rows": {
        "keyword": True,
        "volume": True,
        "cpc_min": True,
        "cpc_max": True,
        "difficulty": True,
        "competition": True,
        "opportunity": True,
    },
}

#: The Connector's ShopeeAnalytics market read (ETL-I4 phase 2, D601, ADR-126), as stored in
#: ``market_upload_raw.rows`` with ``origin='connector'``: the market-tool CSV's keys for the
#: columns both carry (one reader for both, t3), and the site's other row fields in snake_case.
#: The wire's ``shopName`` / ``productName`` are stored as ``shop`` / ``title`` (no ``name`` key).
#: The page-level blocks (summary tiles, top shops) are not stored.
MARKET_SA_CONNECTOR = "market.shopeeanalytics_connector"

_SA_CONNECTOR_ROW: Spec = {
    "title": True,
    "shop": True,
    "link": True,
    "platform_shop_id": True,
    "platform_item_id": True,
    "price": True,
    "sold_30d": True,
    "revenue_30d": True,
    "rating": True,
    "days_tracked": True,
    "cat_id": True,
    "cat_l1": True,
    "image_url": True,
    "price_min": True,
    "price_max": True,
    "price_cv": True,
    "sold_7d": True,
    "historical_sold": True,
    "revenue_all": True,
    "sales": True,
    "sales_window": True,
    "commission_rate": True,
    "growth": True,
}

#: The Connector's ShopeeAnalytics keyword-page read (ETL-I4 keyword half, Q249, ADR-126), stored in
#: ``market_upload_raw.rows`` with ``origin='connector'`` as ONE keyword-collection record (one
#: reader for both routes, t3), plus the card's own fields the collection format lacks.
MARKET_SA_KEYWORD_CONNECTOR = "market.shopeeanalytics_keyword_connector"

_SA_KEYWORD_RECORD: Spec = {
    **_KEYWORD_RECORD,
    "read_from": True,
    "difficulty_word": True,
    "suggestions": True,
    "shown_count": True,
    "peak_month": True,
    "updated_on": True,
    "walled": True,
}

_STATIC_SPECS: dict[tuple[str, str], Spec] = {
    (SHOPEE, MARKET_TOOL_CSV): {"rows": _MARKET_TOOL_ROW},
    (SHOPEE, MARKET_SA_KEYWORD_CONNECTOR): {"rows": _SA_KEYWORD_RECORD},
    (SHOPEE, MARKET_SA_CONNECTOR): {"rows": _SA_CONNECTOR_ROW},
    (SHOPEE, MARKET_KEYWORD_COLLECTION): {"rows": _KEYWORD_RECORD},
    **{(SHOPEE, endpoint): spec for endpoint, spec in SHOPEE_API_SPECS.items()},
    (TIKTOK, ORDERS_RAW): TIKTOK_ORDER_SPEC,
    (TIKTOK, RETURNS_RAW): TIKTOK_RETURN_SPEC,
    (TIKTOK, ORDERS_RECONCILE_PAGE): TIKTOK_RECONCILE_PAGE_SPEC,
    (TIKTOK, ORDERS_DIAGNOSIS_SNAPSHOT): TIKTOK_DIAGNOSIS_ORDER_SPEC,
    (TIKTOK, WEBHOOK_ORDER): {**_WEBHOOK_ENVELOPE, "data": _WEBHOOK_ORDER_DATA},
    (TIKTOK, WEBHOOK_RETURN): {**_WEBHOOK_ENVELOPE, "data": _WEBHOOK_RETURN_DATA},
    (TIKTOK, WEBHOOK_OTHER): {**_WEBHOOK_ENVELOPE, "data": _WEBHOOK_OTHER_DATA},
    (TIKTOK, WEBHOOK_UNKNOWN): dict(_WEBHOOK_ENVELOPE),
}


class UnknownPayloadEndpoint(LookupError):
    """No allowlist for this (platform, endpoint): the caller must store nothing."""

    def __init__(self, platform: str, endpoint: str) -> None:
        super().__init__(f"no payload allowlist for {platform}/{endpoint}; refusing to store")
        self.platform = platform
        self.endpoint = endpoint


def ingest_endpoint(dataset: str) -> str:
    """The allowlist endpoint name of a Connector ingest dataset."""
    return f"{INGEST_PREFIX}{dataset}"


@cache
def _ingest_specs() -> dict[tuple[str, str], Spec]:
    # Imported here: ``services.ingest`` imports this module (its gateway filters
    # the raw copy), so a top-level import would be circular.
    from juli_backend.services.ingest.mapping import DATASETS

    specs: dict[tuple[str, str], Spec] = {}
    for (platform, dataset), dataset_spec in DATASETS.items():
        row: dict[str, Any] = {name: True for name in dataset_spec.row_model.model_fields}
        row["extra"] = OPEN_NUMERIC
        specs[(platform, ingest_endpoint(dataset))] = {
            "source": True,
            "source_version": True,
            "captured_at": True,
            "period": {"start": True, "end": True, "granularity": True},
            "order_type": True,
            "platform_shop_id": True,
            "rows": row,
        }
    return specs


def spec_for(platform: str, endpoint: str) -> Spec:
    """The allowlist of one endpoint; raises :class:`UnknownPayloadEndpoint` if none."""
    spec = _STATIC_SPECS.get((platform, endpoint)) or _ingest_specs().get((platform, endpoint))
    if spec is None:
        raise UnknownPayloadEndpoint(platform, endpoint)
    return spec


def all_specs() -> dict[tuple[str, str], Spec]:
    """Every known (platform, endpoint) and its allowlist."""
    return {**_STATIC_SPECS, **_ingest_specs()}


def _is_scalar(value: Any) -> bool:
    return value is None or isinstance(value, (str, int, float, bool))


def _filter_open_numeric(value: Any) -> Any:
    if not isinstance(value, dict):
        return None
    return {k: v for k, v in value.items() if v is None or isinstance(v, int | float)}


def _filter_object(value: Mapping[str, Any], spec: Spec) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, child in value.items():
        rule = spec.get(key)
        if rule is None:
            continue
        if rule is OPEN_NUMERIC:
            out[key] = _filter_open_numeric(child)
        elif rule is SCALAR_LIST:
            if isinstance(child, list):
                out[key] = [item for item in child if _is_scalar(item)]
        elif isinstance(rule, ReasonRule):
            if _is_scalar(child):
                out[key] = rule.apply(child)
        elif rule is True:
            if _is_scalar(child):
                out[key] = child
        else:
            filtered = _filter_value(child, rule)
            if filtered is not _DROP:
                out[key] = filtered
    return out


_DROP = object()


def _filter_value(value: Any, spec: Spec) -> Any:
    if isinstance(value, dict):
        return _filter_object(value, spec)
    if isinstance(value, list):
        return [_filter_object(item, spec) for item in value if isinstance(item, dict)]
    if _is_scalar(value):
        return value
    return _DROP


def allowlist_payload(platform: str, endpoint: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """``payload`` reduced to the endpoint's allowlist (a new dict; input untouched)."""
    return _filter_object(payload, spec_for(platform, endpoint))
