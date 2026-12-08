"""Fields Juli's TikTok client relies on, per endpoint, for runtime drift reports (D31.10).

``expected`` — response fields (relative to the ``data`` envelope) that current code
reads: ``schemas.py`` models, ``mapping.py`` normalizers/expanders, and the
shop-diagnosis / promotion readers. Only fields TikTok returns on every row are
listed; optional ones (``audit``, ``cancel_reason``, a root list that is omitted on
an empty page...) would read as "missing" on healthy responses.

``documented`` — the other fields the Partner Center docs list under the same
parent objects, from ``infra/apiwatch/snapshots/tiktok.json`` (2026-10-12). A field
outside both sets is reported as ``unexpected`` (TikTok added it).

``dataset`` / ``required`` (batch 6, T6-G) — the poll dataset whose own search answer this is
(``services/ingest/mapping.API_DATASETS``), and the expected fields its mapper cannot do
without. Inside a poll step (:func:`watching_drift`), a ``required`` field missing from that
answer is a HARD drift: the client raises :class:`TikTokDatasetDriftError`, the step hands off
nothing and the shared ``ingest_dataset_status`` row is flagged with the API version, like a
Shopee hard drift. Any other drift (a missing optional field, an unexpected one) is SOFT:
counted, never a stop. Outside a poll step nothing changes: the drift is only logged.

When the code starts reading a new field or a version pin moves, update the entry;
``tests/unit/test_tiktok_schema_expectations.py`` checks every expected field is
documented in the apiwatch snapshot. Runbook: docs/runbooks/apiwatch.md.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from juli_backend.integrations.schema_drift import report_schema_drift

PLATFORM = "tiktok"
_PLACEHOLDER = re.compile(r"\{[^}]*\}")
# TikTok ids are 15-20 digits; the six-digit version segment must stay as is.
_ID_SEGMENT = re.compile(r"/\d{7,}(?=/|$)")
_VERSION_SEGMENT = re.compile(r"/(\d{6})(?=/)")


@dataclass(frozen=True, slots=True)
class Expectation:
    endpoint: str  # "METHOD /path/{placeholder}" as in the docs
    label: str
    expected: frozenset[str]
    documented: frozenset[str] = frozenset()
    #: The poll dataset this endpoint's answer feeds (``API_DATASETS``); None = no stop.
    dataset: str | None = None
    #: Expected fields the dataset's mapper needs: missing -> hard drift (a stop).
    required: frozenset[str] = frozenset()

    @property
    def key(self) -> tuple[str, str]:
        method, _, path = self.endpoint.partition(" ")
        return method, _PLACEHOLDER.sub("{}", path)


EXPECTATIONS: tuple[Expectation, ...] = (
    Expectation(
        "GET /product/202309/products/{product_id}",
        "product detail",
        expected=frozenset(
            {
                "id",
                "title",
                "status",
                "create_time",
                "update_time",
                "category_chains",
                "category_chains[].id",
                "category_chains[].is_leaf",
                "category_chains[].local_name",
                "skus",
                "skus[].id",
                "skus[].price",
                "skus[].price.currency",
                "skus[].price.sale_price",
                "skus[].inventory",
                "skus[].inventory[].quantity",
            }
        ),
        documented=frozenset(
            {
                "audit",
                "audit_failed_reasons",
                "brand",
                "category_chains[].parent_id",
                "certifications",
                "delivery_options",
                "description",
                "external_product_id",
                "global_product_association",
                "has_draft",
                "integrated_platform_statuses",
                "is_blind_box",
                "is_cod_allowed",
                "is_not_for_sale",
                "is_pre_owned",
                "is_replicated",
                "key_product_features",
                "listing_quality_tier",
                "main_images",
                "manufacturer_ids",
                "minimum_order_quantity",
                "package_dimensions",
                "package_weight",
                "pod_info",
                "prescription_requirement",
                "primary_combined_product_id",
                "product_attributes",
                "product_families",
                "product_status",
                "product_tags",
                "product_types",
                "recommended_categories",
                "responsible_person_ids",
                "scheduled_sale",
                "search_terms",
                "selling_format",
                "shipping_insurance_requirement",
                "shipping_template_id",
                "size_chart",
                "skus[].combined_skus",
                "skus[].external_list_prices",
                "skus[].external_sku_id",
                "skus[].external_urls",
                "skus[].extra_identifier_codes",
                "skus[].fees",
                "skus[].global_listing_policy",
                "skus[].identifier_code",
                "skus[].inventory[].backorder_quantity",
                "skus[].inventory[].handling_time",
                "skus[].inventory[].warehouse_id",
                "skus[].list_price",
                "skus[].pre_sale",
                "skus[].price.starting_bid_price",
                "skus[].price.tax_exclusive_price",
                "skus[].price.unit_price",
                "skus[].purchase_order_quantity_limit",
                "skus[].sales_attributes",
                "skus[].seller_sku",
                "skus[].sku_dimensions",
                "skus[].sku_unit_count",
                "skus[].sku_weight",
                "skus[].status_info",
                "subscribe_info",
                "video",
            }
        ),
    ),
    Expectation(
        "POST /product/202309/products/search",
        "search products",
        expected=frozenset(
            {
                "products[].id",
                "products[].title",
                "products[].status",
                "products[].create_time",
                "products[].update_time",
            }
        ),
        dataset="products",
        # the product key and its name (normalize_product: product_id, name)
        required=frozenset({"products[].id", "products[].title"}),
        documented=frozenset(
            {
                "products[].product_sync_fail_reasons",
                "products[].product_tags",
                "products[].recommended_categories",
                "products[].sales_regions",
                "products[].scheduled_sale",
                "products[].skus",
            }
        ),
    ),
    Expectation(
        "POST /order/202309/orders/search",
        "search orders",
        expected=frozenset(
            {
                "orders[].id",
                "orders[].user_id",
                "orders[].status",
                "orders[].update_time",
                "orders[].payment",
                "orders[].payment.currency",
                "orders[].payment.sub_total",
                "orders[].payment.total_amount",
                "orders[].line_items",
                "orders[].line_items[].sku_id",
                "orders[].line_items[].product_id",
                "orders[].line_items[].sale_price",
                "orders[].line_items[].platform_discount",
                "orders[].line_items[].seller_discount",
            }
        ),
        dataset="orders",
        # the order key, its status, the watermark and the money (normalize_order / tiktok_mapper)
        required=frozenset(
            {
                "orders[].id",
                "orders[].status",
                "orders[].update_time",
                "orders[].payment",
                "orders[].payment.currency",
                "orders[].payment.total_amount",
                "orders[].line_items",
                "orders[].line_items[].sale_price",
            }
        ),
        documented=frozenset(
            {
                "orders[].authentication_required",
                "orders[].auto_combine_group_id",
                "orders[].buyer_avatar",
                "orders[].buyer_email",
                "orders[].buyer_message",
                "orders[].buyer_nickname",
                "orders[].cancel_order_sla_time",
                "orders[].cancel_reason",
                "orders[].cancel_time",
                "orders[].cancellation_initiator",
                "orders[].collection_due_time",
                "orders[].collection_time",
                "orders[].commerce_platform",
                "orders[].consultation_id",
                "orders[].cpf",
                "orders[].cpf_name",
                "orders[].create_time",
                "orders[].delivery_due_time",
                "orders[].delivery_option_id",
                "orders[].delivery_option_name",
                "orders[].delivery_option_required_delivery_time",
                "orders[].delivery_sla_time",
                "orders[].delivery_time",
                "orders[].delivery_type",
                "orders[].exchange_source_order_id",
                "orders[].fast_delivery_program",
                "orders[].fast_dispatch_sla_time",
                "orders[].fulfillment_priority_level",
                "orders[].fulfillment_type",
                "orders[].handling_duration",
                "orders[].has_updated_recipient_address",
                "orders[].instore_pickup_sla_time",
                "orders[].is_buyer_request_cancel",
                "orders[].is_cod",
                "orders[].is_exchange_order",
                "orders[].is_on_hold_order",
                "orders[].is_refundable_sample",
                "orders[].is_replacement_order",
                "orders[].is_sample_order",
                "orders[].is_subscription_order",
                "orders[].line_items[].buyer_service_fee",
                "orders[].line_items[].cancel_reason",
                "orders[].line_items[].cancel_user",
                "orders[].line_items[].combined_listing_skus",
                "orders[].line_items[].currency",
                "orders[].line_items[].display_status",
                "orders[].line_items[].distance_fee",
                "orders[].line_items[].distance_shipping_fee",
                "orders[].line_items[].gift_retail_price",
                "orders[].line_items[].handling_duration_days",
                "orders[].line_items[].id",
                "orders[].line_items[].is_dangerous_good",
                "orders[].line_items[].is_gift",
                "orders[].line_items[].is_pod_customized",
                "orders[].line_items[].is_unboxing_item",
                "orders[].line_items[].item_tax",
                "orders[].line_items[].needs_prescription",
                "orders[].line_items[].original_price",
                "orders[].line_items[].package_id",
                "orders[].line_items[].package_status",
                "orders[].line_items[].pfand_fee",
                "orders[].line_items[].pod_info_id",
                "orders[].line_items[].product_listing_type",
                "orders[].line_items[].product_name",
                "orders[].line_items[].retail_delivery_fee",
                "orders[].line_items[].room_id",
                "orders[].line_items[].rts_time",
                "orders[].line_items[].seller_sku",
                "orders[].line_items[].shipping_provider_id",
                "orders[].line_items[].shipping_provider_name",
                "orders[].line_items[].shipping_vat_amount",
                "orders[].line_items[].shipping_vat_rate",
                "orders[].line_items[].sku_image",
                "orders[].line_items[].sku_name",
                "orders[].line_items[].sku_type",
                "orders[].line_items[].small_order_fee",
                "orders[].line_items[].sub_item_info",
                "orders[].line_items[].tracking_number",
                "orders[].line_items[].unboxing_case_list",
                "orders[].line_items[].unboxing_sku_code",
                "orders[].need_upload_invoice",
                "orders[].order_rights",
                "orders[].order_type",
                "orders[].packages",
                "orders[].paid_time",
                "orders[].payment.buyer_service_fee",
                "orders[].payment.distance_fee",
                "orders[].payment.distance_shipping_fee",
                "orders[].payment.handling_fee",
                "orders[].payment.item_insurance_fee",
                "orders[].payment.item_insurance_tax",
                "orders[].payment.original_shipping_fee",
                "orders[].payment.original_total_product_price",
                "orders[].payment.payment_discount_service_fee",
                "orders[].payment.payment_platform_discount",
                "orders[].payment.platform_discount",
                "orders[].payment.product_tax",
                "orders[].payment.retail_delivery_fee",
                "orders[].payment.seller_discount",
                "orders[].payment.shipping_fee",
                "orders[].payment.shipping_fee_cofunded_discount",
                "orders[].payment.shipping_fee_platform_discount",
                "orders[].payment.shipping_fee_seller_discount",
                "orders[].payment.shipping_fee_tax",
                "orders[].payment.shipping_insurance_fee",
                "orders[].payment.small_order_fee",
                "orders[].payment.tax",
                "orders[].payment_method_name",
                "orders[].pick_up_cut_off_time",
                "orders[].recipient_address",
                "orders[].recommended_shipping_time",
                "orders[].release_date",
                "orders[].replaced_order_id",
                "orders[].request_cancel_time",
                "orders[].rts_sla_time",
                "orders[].rts_time",
                "orders[].seller_note",
                "orders[].shipping_due_time",
                "orders[].shipping_provider",
                "orders[].shipping_provider_id",
                "orders[].shipping_type",
                "orders[].split_or_combine_tag",
                "orders[].tracking_number",
                "orders[].tts_sla_time",
                "orders[].warehouse_id",
            }
        ),
    ),
    Expectation(
        "GET /order/202507/orders",
        "order detail",
        expected=frozenset(
            {
                "orders[].id",
                "orders[].user_id",
                "orders[].status",
                "orders[].update_time",
                "orders[].payment",
                "orders[].payment.currency",
                "orders[].payment.sub_total",
                "orders[].payment.total_amount",
                "orders[].line_items",
                "orders[].line_items[].sku_id",
                "orders[].line_items[].product_id",
                "orders[].line_items[].sale_price",
            }
        ),
        documented=frozenset(
            {
                "orders[].authentication_required",
                "orders[].auto_combine_group_id",
                "orders[].buyer_avatar",
                "orders[].buyer_email",
                "orders[].buyer_message",
                "orders[].buyer_nickname",
                "orders[].cancel_order_sla_time",
                "orders[].cancel_reason",
                "orders[].cancel_time",
                "orders[].cancellation_initiator",
                "orders[].channel_entity_national_registry_id",
                "orders[].collection_due_time",
                "orders[].collection_time",
                "orders[].commerce_platform",
                "orders[].consultation_id",
                "orders[].cpf",
                "orders[].cpf_name",
                "orders[].create_time",
                "orders[].delivery_due_time",
                "orders[].delivery_option_id",
                "orders[].delivery_option_name",
                "orders[].delivery_option_required_delivery_time",
                "orders[].delivery_sla_time",
                "orders[].delivery_time",
                "orders[].delivery_type",
                "orders[].exchange_source_order_id",
                "orders[].fast_delivery_program",
                "orders[].fast_dispatch_sla_time",
                "orders[].fulfillment_priority_level",
                "orders[].fulfillment_type",
                "orders[].handling_duration",
                "orders[].has_updated_recipient_address",
                "orders[].instore_pickup_sla_time",
                "orders[].is_buyer_request_cancel",
                "orders[].is_cod",
                "orders[].is_exchange_order",
                "orders[].is_on_hold_order",
                "orders[].is_refundable_sample",
                "orders[].is_replacement_order",
                "orders[].is_sample_order",
                "orders[].is_subscription_order",
                "orders[].line_items[].buyer_service_fee",
                "orders[].line_items[].cancel_reason",
                "orders[].line_items[].cancel_user",
                "orders[].line_items[].combined_listing_skus",
                "orders[].line_items[].currency",
                "orders[].line_items[].display_status",
                "orders[].line_items[].distance_fee",
                "orders[].line_items[].distance_shipping_fee",
                "orders[].line_items[].gift_retail_price",
                "orders[].line_items[].handling_duration_days",
                "orders[].line_items[].id",
                "orders[].line_items[].is_dangerous_good",
                "orders[].line_items[].is_gift",
                "orders[].line_items[].is_pod_customized",
                "orders[].line_items[].is_unboxing_item",
                "orders[].line_items[].item_tax",
                "orders[].line_items[].needs_prescription",
                "orders[].line_items[].original_price",
                "orders[].line_items[].package_id",
                "orders[].line_items[].package_status",
                "orders[].line_items[].pfand_fee",
                "orders[].line_items[].platform_discount",
                "orders[].line_items[].pod_info_id",
                "orders[].line_items[].product_listing_type",
                "orders[].line_items[].product_name",
                "orders[].line_items[].retail_delivery_fee",
                "orders[].line_items[].room_id",
                "orders[].line_items[].rts_time",
                "orders[].line_items[].seller_discount",
                "orders[].line_items[].seller_sku",
                "orders[].line_items[].shipping_provider_id",
                "orders[].line_items[].shipping_provider_name",
                "orders[].line_items[].shipping_vat_amount",
                "orders[].line_items[].shipping_vat_rate",
                "orders[].line_items[].sku_image",
                "orders[].line_items[].sku_name",
                "orders[].line_items[].sku_type",
                "orders[].line_items[].small_order_fee",
                "orders[].line_items[].sub_item_info",
                "orders[].line_items[].tracking_number",
                "orders[].line_items[].unboxing_case_list",
                "orders[].line_items[].unboxing_sku_code",
                "orders[].need_upload_invoice",
                "orders[].order_rights",
                "orders[].order_type",
                "orders[].packages",
                "orders[].paid_time",
                "orders[].payment.buyer_service_fee",
                "orders[].payment.distance_fee",
                "orders[].payment.distance_shipping_fee",
                "orders[].payment.handling_fee",
                "orders[].payment.item_insurance_fee",
                "orders[].payment.item_insurance_tax",
                "orders[].payment.original_shipping_fee",
                "orders[].payment.original_total_product_price",
                "orders[].payment.payment_discount_service_fee",
                "orders[].payment.payment_platform_discount",
                "orders[].payment.platform_discount",
                "orders[].payment.product_tax",
                "orders[].payment.retail_delivery_fee",
                "orders[].payment.seller_discount",
                "orders[].payment.shipping_fee",
                "orders[].payment.shipping_fee_cofunded_discount",
                "orders[].payment.shipping_fee_platform_discount",
                "orders[].payment.shipping_fee_seller_discount",
                "orders[].payment.shipping_fee_tax",
                "orders[].payment.shipping_insurance_fee",
                "orders[].payment.small_order_fee",
                "orders[].payment.tax",
                "orders[].payment_auth_code",
                "orders[].payment_card_type",
                "orders[].payment_method_code",
                "orders[].payment_method_name",
                "orders[].pick_up_cut_off_time",
                "orders[].recipient_address",
                "orders[].recommended_shipping_time",
                "orders[].release_date",
                "orders[].replaced_order_id",
                "orders[].request_cancel_time",
                "orders[].rts_sla_time",
                "orders[].rts_time",
                "orders[].seller_note",
                "orders[].shipping_due_time",
                "orders[].shipping_provider",
                "orders[].shipping_provider_id",
                "orders[].shipping_type",
                "orders[].split_or_combine_tag",
                "orders[].tracking_number",
                "orders[].tts_sla_time",
                "orders[].warehouse_id",
            }
        ),
    ),
    Expectation(
        "POST /return_refund/202602/returns/search",
        "search returns",
        expected=frozenset(
            {
                "return_orders[].return_id",
                "return_orders[].order_id",
                "return_orders[].return_status",
                "return_orders[].update_time",
                "return_orders[].create_time",
                "return_orders[].return_line_items",
                "return_orders[].return_line_items[].order_line_item_id",
                "return_orders[].return_line_items[].sku_id",
            }
        ),
        dataset="returns",
        # the return key, its order and its status (normalize_return / the canonical re-map)
        required=frozenset(
            {
                "return_orders[].return_id",
                "return_orders[].order_id",
                "return_orders[].return_status",
            }
        ),
        documented=frozenset(
            {
                "return_orders[].arbitration_status",
                "return_orders[].buyer_rejected_partial_refund",
                "return_orders[].can_buyer_keep_item",
                "return_orders[].combined_return_id",
                "return_orders[].discount_amount",
                "return_orders[].handover_method",
                "return_orders[].is_combined_return",
                "return_orders[].is_quick_refund",
                "return_orders[].next_return_id",
                "return_orders[].partial_refund",
                "return_orders[].pre_return_id",
                "return_orders[].refund_amount",
                "return_orders[].return_line_items[].product_image",
                "return_orders[].return_line_items[].product_name",
                "return_orders[].return_line_items[].refund_amount",
                "return_orders[].return_line_items[].return_line_item_id",
                "return_orders[].return_line_items[].return_sub_line_items",
                "return_orders[].return_line_items[].seller_sku",
                "return_orders[].return_line_items[].sku_name",
                "return_orders[].return_method",
                "return_orders[].return_provider_id",
                "return_orders[].return_provider_name",
                "return_orders[].return_reason",
                "return_orders[].return_reason_text",
                "return_orders[].return_shipping_document_type",
                "return_orders[].return_tracking_number",
                "return_orders[].return_type",
                "return_orders[].return_warehouse_address",
                "return_orders[].role",
                "return_orders[].seller_next_action_response",
                "return_orders[].seller_proposed_return_type",
                "return_orders[].shipment_type",
                "return_orders[].shipping_fee_amount",
            }
        ),
    ),
    Expectation(
        "POST /product/202309/inventory/search",
        "search inventory",
        expected=frozenset(
            {
                "inventory[].product_id",
                "inventory[].skus",
                "inventory[].skus[].id",
                "inventory[].skus[].total_available_quantity",
            }
        ),
        dataset="inventory",
        # the product and SKU keys (expand_inventory_search)
        required=frozenset({"inventory[].product_id", "inventory[].skus[].id"}),
        documented=frozenset(
            {
                "inventory[].skus[].seller_sku",
                "inventory[].skus[].total_available_inventory_distribution",
                "inventory[].skus[].total_committed_quantity",
                "inventory[].skus[].warehouse_inventory",
            }
        ),
    ),
    Expectation(
        "GET /analytics/202509/shop/performance",
        "shop performance",
        dataset="analytics",
        expected=frozenset(
            {
                "performance",
                "performance.intervals",
                "performance.intervals[].start_date",
                "performance.intervals[].end_date",
                "performance.intervals[].sales",
                "performance.intervals[].sales.gmv",
                "performance.intervals[].sales.orders_count",
                "performance.intervals[].sales.sku_orders_count",
                "performance.intervals[].sales.items_sold",
                "performance.intervals[].traffic",
                "performance.intervals[].traffic.avg_visitors",
                "performance.intervals[].traffic.avg_conversation_rate",
            }
        ),
        documented=frozenset(
            {
                "latest_available_date",
                "performance.intervals[].sales.avg_customers_count",
                "performance.intervals[].sales.gross_revenue",
                "performance.intervals[].sales.refunds",
                "performance.intervals[].traffic.avg_page_views",
            }
        ),
    ),
    Expectation(
        "GET /analytics/202605/shop_products/performance",
        "product performance list",
        dataset="analytics",
        expected=frozenset(
            {
                "products[].id",
                "products[].total_performance",
                "products[].total_performance.gmv",
                "products[].total_performance.orders",
                "products[].total_performance.sku_orders",
                "products[].total_performance.items_sold",
                "products[].total_performance.estimated_customers",
                "products[].total_performance.ctr",
                "products[].total_performance.click_order_rate",
                "products[].total_performance.add_cart_count",
                "products[].total_performance.product_clicks",
                "products[].total_performance.product_impressions",
            }
        ),
        documented=frozenset(
            {
                "products[].affiliate_live_performance",
                "products[].affiliate_total_performance",
                "products[].affiliate_video_performance",
                "products[].seller_live_performance",
                "products[].seller_product_card_performance",
                "products[].seller_video_performance",
                "products[].shop_tab_performance",
                "products[].total_performance.add_cart_rate",
                "products[].total_performance.add_cart_users",
                "products[].total_performance.aov",
                "products[].total_performance.gmv_incl_tax",
                "products[].total_performance.gross_merchandise_value",
                "products[].total_performance.refund_customers",
                "products[].total_performance.refunded_items",
                "products[].total_performance.refunds",
                "products[].total_performance.shipping_fees",
                "products[].total_performance.tax",
                "products[].total_performance.unique_atc_rate",
                "products[].total_performance.unique_click_order_rate",
                "products[].total_performance.unique_clicks",
                "products[].total_performance.unique_ctr",
                "products[].total_performance.unique_product_impressions",
            }
        ),
    ),
    Expectation(
        "GET /analytics/202509/shop_products/{product_id}/performance",
        "product performance detail",
        dataset="analytics",
        expected=frozenset(
            {
                "performance",
                "performance.intervals",
                "performance.intervals[].start_date",
                "performance.intervals[].end_date",
                "performance.intervals[].sales",
                "performance.intervals[].sales.gmv",
                "performance.intervals[].sales.orders",
                "performance.intervals[].sales.items_sold",
                "performance.intervals[].sales.breakdowns",
                "performance.intervals[].traffic",
                "performance.intervals[].traffic.breakdowns",
                "performance.intervals[].traffic.breakdowns[].content_type",
                "performance.intervals[].traffic.breakdowns[].traffic",
                "performance.intervals[].traffic.breakdowns[].traffic.impressions",
                "performance.intervals[].traffic.breakdowns[].traffic.ctr",
            }
        ),
        documented=frozenset(
            {
                "latest_available_date",
                "performance.intervals[].cancel_and_refunds",
                "performance.intervals[].traffic.breakdowns[].traffic.avg_conversion_rate",
                "performance.intervals[].traffic.breakdowns[].traffic.avg_unique_page_views",
                "performance.intervals[].traffic.breakdowns[].traffic.page_views",
                "performance.ratings",
                "performance.top_contents",
                "performance.top_creators",
            }
        ),
    ),
    Expectation(
        # Replaces GET /analytics/202509/shop_videos/{video_id}/performance (retiring
        # by 2026-12-28); read by the shop-diagnosis 30/30 video windows (P8-B).
        "GET /analytics/202609/shop_videos/batch_performance",
        "shop videos performance details",
        dataset="analytics",
        expected=frozenset(
            {
                "videos",
                "videos[].video_id",
                "videos[].performance",
                "videos[].performance.intervals",
                "videos[].performance.intervals[].start_date",
                "videos[].performance.intervals[].end_date",
                "videos[].performance.intervals[].sales",
                "videos[].performance.intervals[].sales.overall",
                "videos[].performance.intervals[].sales.overall.gmv",
                "videos[].performance.intervals[].sales.overall.items_sold",
                "videos[].performance.intervals[].sales.overall.product_clicks",
                "videos[].performance.intervals[].sales.overall.product_impressions",
                "videos[].performance.intervals[].traffic",
                "videos[].performance.intervals[].traffic.views",
            }
        ),
        documented=frozenset(
            {
                "latest_available_date",
                "videos[].error",
                "videos[].video",
                "videos[].performance.viewer_profile",
                "videos[].performance.intervals[].sales.overall.ctr",
                "videos[].performance.intervals[].sales.overall.customers",
                "videos[].performance.intervals[].sales.overall.gpm",
                "videos[].performance.intervals[].traffic.comments",
                "videos[].performance.intervals[].traffic.likes",
                "videos[].performance.intervals[].traffic.new_followers",
                "videos[].performance.intervals[].traffic.shares",
            }
        ),
    ),
    Expectation(
        "GET /analytics/202509/shop_skus/performance",
        "sku performance list",
        dataset="analytics",
        expected=frozenset(
            {
                "skus[].id",
                "skus[].product_id",
                "skus[].gmv",
                "skus[].sku_orders",
                "skus[].units_sold",
            }
        ),
        documented=frozenset({}),
    ),
    Expectation(
        "POST /promotion/202309/activities/search",
        "search promotion activities",
        expected=frozenset(
            {
                "activities[].id",
                "activities[].status",
                "activities[].activity_type",
                "activities[].title",
                "activities[].begin_time",
                "activities[].end_time",
                "activities[].update_time",
            }
        ),
        documented=frozenset(
            {
                "activities[].activity_commands",
                "activities[].auction_support_type",
                "activities[].create_time",
                "activities[].discount",
                "activities[].duration_type",
                "activities[].participation_limit",
                "activities[].product_level",
            }
        ),
    ),
    Expectation(
        "GET /promotion/202309/activities/{activity_id}",
        "promotion activity detail",
        expected=frozenset(
            {
                "activity_id",
                "status",
                "begin_time",
                "end_time",
                "products[].id",
                "products[].activity_price",
                "products[].discount",
                "products[].skus",
                "products[].skus[].id",
                "products[].skus[].activity_price",
                "products[].skus[].discount",
            }
        ),
        documented=frozenset(
            {
                "activity_commands",
                "activity_type",
                "auction_support_type",
                "benefit_products",
                "create_time",
                "discount",
                "duration_type",
                "participation_limit",
                "product_level",
                "products",
                "products[].quantity_limit",
                "products[].quantity_per_user",
                "products[].skus[].quantity_limit",
                "products[].skus[].quantity_per_user",
                "products[].skus[].used_quantity",
                "products[].used_quantity",
                "target_user_info",
                "title",
                "update_time",
            }
        ),
    ),
)

_BY_KEY: dict[tuple[str, str], Expectation] = {e.key: e for e in EXPECTATIONS}


def expectation_for(method: str, path: str) -> Expectation | None:
    """The expectation for a concrete request path (numeric id segments -> ``{}``)."""
    template = _ID_SEGMENT.sub("/{}", path.split("?", 1)[0].rstrip("/"))
    return _BY_KEY.get((method.upper(), template))


def api_version(path: str) -> str | None:
    """The TikTok API version of a request path ("/order/202309/orders/search" -> "202309")."""
    match = _VERSION_SEGMENT.search(path)
    return match.group(1) if match else None


@dataclass(frozen=True, slots=True)
class DriftCheck:
    """One drifted answer of a watched endpoint, sorted into hard and soft."""

    endpoint: str
    dataset: str | None
    source_version: str | None
    missing: tuple[str, ...]
    unexpected: tuple[str, ...]
    hard_missing: tuple[str, ...]

    @property
    def hard(self) -> bool:
        return bool(self.hard_missing)

    @property
    def soft(self) -> bool:
        return not self.hard and bool(self.missing or self.unexpected)


@dataclass(slots=True)
class DriftWatch:
    """What one poll step's answers for ``dataset`` looked like (see :func:`watching_drift`)."""

    dataset: str
    #: answers of the dataset's own endpoint(s) that were checked (clean ones included)
    responses: int = 0
    source_version: str | None = None
    hard: DriftCheck | None = None
    soft: list[DriftCheck] = field(default_factory=list)


class TikTokDatasetDriftError(Exception):
    """A hard drift inside a watched poll step: the dataset stops (never a TikTokAPIError, so no
    step's API-error arm swallows it)."""

    def __init__(self, check: DriftCheck) -> None:
        self.check = check
        super().__init__(
            f"{check.dataset}: {check.endpoint} lost required fields {list(check.hard_missing)}"
        )


_watch: ContextVar[DriftWatch | None] = ContextVar("tiktok_drift_watch", default=None)


@contextmanager
def watching_drift(watch: DriftWatch) -> Iterator[DriftWatch]:
    """Record the answers of ``watch.dataset``'s endpoints and stop it on a hard drift."""
    token = _watch.set(watch)
    try:
        yield watch
    finally:
        _watch.reset(token)


def check_response_drift(method: str, path: str, data: Any) -> DriftCheck | None:
    """Report drift for a successful response of a watched endpoint. Never raises.

    Returns the drift sorted into hard / soft (None when the answer matches), and records it in
    the active :class:`DriftWatch` when the endpoint feeds that watch's dataset."""
    try:
        expectation = expectation_for(method, path)
        if expectation is None or not isinstance(data, dict):
            return None
        drift = report_schema_drift(
            PLATFORM,
            expectation.endpoint,
            data,
            expectation.expected,
            documented=expectation.documented,
        )
        check = (
            None
            if drift is None
            else DriftCheck(
                endpoint=expectation.endpoint,
                dataset=expectation.dataset,
                source_version=api_version(path),
                missing=drift.missing,
                unexpected=drift.unexpected,
                hard_missing=tuple(m for m in drift.missing if m in expectation.required),
            )
        )
        watch = _watch.get()
        if watch is not None and expectation.dataset == watch.dataset:
            watch.responses += 1
            watch.source_version = api_version(path)
            if check is not None and check.hard and watch.hard is None:
                watch.hard = check
            elif check is not None and check.soft:
                watch.soft.append(check)
        return check
    except Exception:  # a drift check must never break the call it watches
        return None


def stop_on_hard_drift(check: DriftCheck | None) -> None:
    """Inside a poll step watching ``check.dataset``: a hard drift stops the dataset (raises).
    Anywhere else (agent tools, scans): nothing, the drift was only logged."""
    watch = _watch.get()
    if check is not None and check.hard and watch is not None and check.dataset == watch.dataset:
        raise TikTokDatasetDriftError(check)
