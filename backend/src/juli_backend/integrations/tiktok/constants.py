"""TikTok Shop Partner API version pins and path helpers."""

from __future__ import annotations

ORDER_API_VERSION = "202309"
ORDER_DETAIL_API_VERSION = "202507"
ORDER_PRICE_DETAIL_API_VERSION = "202407"
PRODUCT_API_VERSION = "202309"
PRODUCT_LISTING_API_VERSION = "202312"
PRODUCT_SEO_API_VERSION = "202405"
PRODUCT_DIAGNOSIS_API_VERSION = "202405"
PRODUCT_DIAGNOSE_OPTIMIZE_API_VERSION = "202411"
PRODUCT_INVENTORY_API_VERSION = "202309"
FULFILLMENT_API_VERSION = "202309"
SUPPLY_CHAIN_API_VERSION = "202309"
RETURN_REFUND_SEARCH_API_VERSION = "202602"
AUTHORIZATION_API_VERSION = "202309"
AFFILIATE_SELLER_API_VERSION = "202406"
AFFILIATE_CONTENT_API_VERSION = "202412"
FINANCE_API_VERSION = "202309"
FINANCE_ORDER_TRANSACTIONS_API_VERSION = "202501"
PROMOTION_API_VERSION = "202309"
PROMOTION_COUPON_API_VERSION = "202406"
#: The coupon writes (create / update / deactivate) exist only at 202611 (ETL-B15, D511);
#: reads stay on 202406.
PROMOTION_COUPON_WRITE_API_VERSION = "202611"
#: Partial Edit Product, the newest version (bundled OAS): the variation set's request (B15).
PRODUCT_PARTIAL_EDIT_API_VERSION = "202509"
ANALYTICS_LIVE_PRODUCTS_API_VERSION = "202512"
ANALYTICS_API_VERSION = "202509"
ANALYTICS_SHOP_PERFORMANCE_PER_HOUR_API_VERSION = "202510"
ANALYTICS_SHOP_PRODUCTS_LIST_API_VERSION = "202605"
ANALYTICS_SHOP_VIDEOS_LIST_API_VERSION = "202605"
ANALYTICS_BESTSELLING_API_VERSION = "202511"
#: Get Shop Videos Performance Details (batch, ``video_ids``). Replaces the single-video
#: Get Shop Video Performance Details 202509 (Analytics changelog 2026-09-28).
ANALYTICS_VIDEO_DETAILS_API_VERSION = "202609"
#: The retiring single-video details API; kept only as the adapter's fallback.
ANALYTICS_VIDEO_DETAILS_LEGACY_API_VERSION = "202509"
#: "will be retired within three months of this release (no later than 2026-12-28)".
ANALYTICS_VIDEO_DETAILS_LEGACY_RETIREMENT = "2026-12-28"
#: The changelog's "New batch video details (Max 500)".
ANALYTICS_VIDEO_DETAILS_MAX_IDS = 500

ORDER_SEARCH_PATH = f"/order/{ORDER_API_VERSION}/orders/search"
ORDER_DETAIL_PATH = f"/order/{ORDER_DETAIL_API_VERSION}/orders"

PRODUCT_SEARCH_PATH = f"/product/{PRODUCT_API_VERSION}/products/search"
PRODUCT_CREATE_PATH = f"/product/{PRODUCT_API_VERSION}/products"
PRODUCT_CATEGORIES_PATH = f"/product/{PRODUCT_API_VERSION}/categories"
PRODUCT_PREREQUISITES_PATH = f"/product/{PRODUCT_LISTING_API_VERSION}/prerequisites"
PRODUCT_BRANDS_PATH = f"/product/{PRODUCT_API_VERSION}/brands"
#: The category tree every create-chain call uses (Get Categories, Check Listing
#: Prerequisites, Get Attributes, Get Brands and the Create Product body). TikTok's
#: product.json: "US and SEA regions: `v2` ... you must pass `v2`" on Create Product,
#: and live run 74aefd1a (2026-10-23, VN sandbox shop) was refused with 12052217
#: "all-region shops must use V2 categories". Juli's shops are VN (SEA), so v2 always;
#: a category id from the v1 tree is not valid in a v2 create, hence one constant.
PRODUCT_CATEGORY_VERSION = "v2"
PRODUCT_SEO_WORDS_PATH = f"/product/{PRODUCT_SEO_API_VERSION}/products/seo_words"
PRODUCT_SUGGESTIONS_PATH = f"/product/{PRODUCT_SEO_API_VERSION}/products/suggestions"
PRODUCT_DIAGNOSES_PATH = f"/product/{PRODUCT_DIAGNOSIS_API_VERSION}/products/diagnoses"
PRODUCT_DIAGNOSE_OPTIMIZE_PATH = (
    f"/product/{PRODUCT_DIAGNOSE_OPTIMIZE_API_VERSION}/products/diagnose_optimize"
)
PRODUCT_IMAGE_UPLOAD_PATH = f"/product/{PRODUCT_API_VERSION}/images/upload"
PRODUCT_FILE_UPLOAD_PATH = f"/product/{PRODUCT_API_VERSION}/files/upload"
INVENTORY_SEARCH_PATH = f"/product/{PRODUCT_INVENTORY_API_VERSION}/inventory/search"

RETURN_SEARCH_PATH = f"/return_refund/{RETURN_REFUND_SEARCH_API_VERSION}/returns/search"
CANCELLATION_SEARCH_PATH = f"/return_refund/{RETURN_REFUND_SEARCH_API_VERSION}/cancellations/search"

AUTHORIZED_SHOPS_PATH = f"/authorization/{AUTHORIZATION_API_VERSION}/shops"

MARKETPLACE_CREATORS_SEARCH_PATH = (
    f"/affiliate_seller/{AFFILIATE_SELLER_API_VERSION}/marketplace_creators/search"
)
CREATOR_CONTENT_DETAILS_PATH = (
    f"/affiliate_seller/{AFFILIATE_CONTENT_API_VERSION}/open_collaborations/creator_content_details"
)
FINANCE_STATEMENTS_PATH = f"/finance/{FINANCE_API_VERSION}/statements"
# P101 W0 probe gaps (p101-w0-probe-docs.md §F). Exact versions, read-only.
#: Product search at the docs' newest version; PRODUCT_SEARCH_PATH (202309) stays the default
#: until the mapper switches. Product DETAIL stays on PRODUCT_API_VERSION (202309): the
#: 202509 detail returned 36009004 in the W0 sandbox probe.
PRODUCT_SEARCH_202502_PATH = "/product/202502/products/search"
FINANCE_UNSETTLED_ORDERS_PATH = "/finance/202507/orders/unsettled"
AFFILIATE_ORDERS_SEARCH_PATH = "/affiliate_seller/202410/orders/search"
EVENT_WEBHOOKS_PATH = "/event/202309/webhooks"
#: Templates (rate-limit bucket keys and docs); the call uses the ``*_path`` helpers.
ORDER_PRICE_DETAIL_PATH_TEMPLATE = (
    f"/order/{ORDER_PRICE_DETAIL_API_VERSION}/orders/{{order_id}}/price_detail"
)
FINANCE_ORDER_TRANSACTIONS_PATH_TEMPLATE = (
    f"/finance/{FINANCE_ORDER_TRANSACTIONS_API_VERSION}/orders/{{order_id}}/statement_transactions"
)

PROMOTION_CREATE_PATH = f"/promotion/{PROMOTION_API_VERSION}/activities"
# Read-only searches (both are POSTs, neither mutates anything).
PROMOTION_ACTIVITIES_SEARCH_PATH = f"/promotion/{PROMOTION_API_VERSION}/activities/search"
PROMOTION_COUPONS_SEARCH_PATH = f"/promotion/{PROMOTION_COUPON_API_VERSION}/coupons/search"
PROMOTION_COUPON_CREATE_PATH = f"/promotion/{PROMOTION_COUPON_WRITE_API_VERSION}/coupons"

# Analytics GET paths — contract-collection.md §A-31–A-39 (wire set for #424).
ANALYTICS_SHOP_SKUS_PERFORMANCE_PATH = f"/analytics/{ANALYTICS_API_VERSION}/shop_skus/performance"
ANALYTICS_SHOP_PRODUCTS_PERFORMANCE_PATH = (
    f"/analytics/{ANALYTICS_SHOP_PRODUCTS_LIST_API_VERSION}/shop_products/performance"
)
ANALYTICS_SHOP_PERFORMANCE_PATH = f"/analytics/{ANALYTICS_API_VERSION}/shop/performance"
ANALYTICS_BESTSELLING_PRODUCTS_PATH = (
    f"/analytics/{ANALYTICS_BESTSELLING_API_VERSION}/products/bestselling"
)
ANALYTICS_BESTSELLING_VIDEOS_PATH = (
    f"/analytics/{ANALYTICS_BESTSELLING_API_VERSION}/videos/bestselling"
)

# Shop video analytics (GET): list with the products each video promotes.
# 202605 adds the ``account_type`` filter and each video's ``creator.author_type``.
ANALYTICS_SHOP_VIDEOS_PERFORMANCE_PATH = (
    f"/analytics/{ANALYTICS_SHOP_VIDEOS_LIST_API_VERSION}/shop_videos/performance"
)

# Get Shop Videos Performance Details (batch): sales.overall + traffic per video.
ANALYTICS_SHOP_VIDEOS_BATCH_PERFORMANCE_PATH = (
    f"/analytics/{ANALYTICS_VIDEO_DETAILS_API_VERSION}/shop_videos/batch_performance"
)

# LIVE analytics — A-28 is allowlisted for poll ETL (#425); A-26/A-27/A-29 remain deferred.
ANALYTICS_LIVE_PERFORMANCE_LIST_PATH = f"/analytics/{ANALYTICS_API_VERSION}/shop_lives/performance"
# Doc-sample / deferred LIVE paths (do not allowlist for poll).
ANALYTICS_LIVE_OVERVIEW_PERFORMANCE_PATH = (
    f"/analytics/{ANALYTICS_API_VERSION}/shop_lives/overview_performance"
)


def analytics_shop_video_products_performance_path(video_id: str) -> str:
    """Get Shop Video Product Performance List."""
    return f"/analytics/{ANALYTICS_API_VERSION}/shop_videos/{video_id}/products/performance"


def analytics_shop_video_performance_path(video_id: str) -> str:
    """Get Shop Video Performance Details 202509 (retiring, see
    ``ANALYTICS_VIDEO_DETAILS_LEGACY_RETIREMENT``): one video's metrics per interval.

    Only the batch adapter's scope fallback calls it; new code uses
    ``ANALYTICS_SHOP_VIDEOS_BATCH_PERFORMANCE_PATH``.
    """
    return (
        f"/analytics/{ANALYTICS_VIDEO_DETAILS_LEGACY_API_VERSION}/shop_videos/"
        f"{video_id}/performance"
    )


def analytics_shop_live_products_performance_path(live_id: str) -> str:
    """Get Shop LIVE Products Performance List."""
    return f"/analytics/{ANALYTICS_LIVE_PRODUCTS_API_VERSION}/shop/{live_id}/products_performance"


def promotion_activity_path(activity_id: str) -> str:
    """Get / Update Activity path. Shared with reads (polling, diagnosis pacing), so it keeps
    its old behaviour; the write builds through :func:`promotion_activity_write_path`."""
    return f"/promotion/{PROMOTION_API_VERSION}/activities/{activity_id}"


def promotion_activity_write_path(activity_id: str) -> str:
    """Update Activity (a write): the same path, the activity id strict (ASCII digits)."""
    aid = _strict_tiktok_id(activity_id, name="activity_id")
    return f"/promotion/{PROMOTION_API_VERSION}/activities/{aid}"


def analytics_shop_sku_performance_path(sku_id: str) -> str:
    """A-31 Get Shop SKU Performance Detail."""
    return f"/analytics/{ANALYTICS_API_VERSION}/shop_skus/{sku_id}/performance"


def analytics_shop_product_performance_path(product_id: str) -> str:
    """A-33 Get Shop Product Performance Detail."""
    return f"/analytics/{ANALYTICS_API_VERSION}/shop_products/{product_id}/performance"


def analytics_shop_performance_per_hour_path(date: str) -> str:
    """A-37 Get Shop Performance Per Hour (`date` = YYYY-MM-DD)."""
    return (
        f"/analytics/{ANALYTICS_SHOP_PERFORMANCE_PER_HOUR_API_VERSION}/shop/performance/"
        f"{date}/performance_per_hour"
    )


def promotion_activity_products_path(activity_id: str) -> str:
    aid = _strict_tiktok_id(activity_id, name="activity_id")
    return f"/promotion/{PROMOTION_API_VERSION}/activities/{aid}/products"


def promotion_deactivate_path(activity_id: str) -> str:
    aid = _strict_tiktok_id(activity_id, name="activity_id")
    return f"/promotion/{PROMOTION_API_VERSION}/activities/{aid}/deactivate"


def _strict_tiktok_id(value: str, *, name: str) -> str:
    """An id for a B15 write path: ASCII digits, refused (never stripped or normalised).

    ``_numeric_id`` strips whitespace and accepts any Unicode digit; it is left as it is for its
    existing read paths. Every path the B15 writes build (activity update, activity products,
    deactivate, coupon, prices/update, partial_edit) uses this stricter check.
    """
    if not isinstance(value, str) or not (value.isascii() and value.isdigit()):
        raise ValueError(f"{name} must be a TikTok id (ASCII digits only)")
    return value


def promotion_coupon_path(coupon_id: str) -> str:
    cid = _strict_tiktok_id(coupon_id, name="coupon_id")
    return f"/promotion/{PROMOTION_COUPON_WRITE_API_VERSION}/coupons/{cid}"


def promotion_coupon_deactivate_path(coupon_id: str) -> str:
    cid = _strict_tiktok_id(coupon_id, name="coupon_id")
    return f"/promotion/{PROMOTION_COUPON_WRITE_API_VERSION}/coupons/{cid}/deactivate"


def product_partial_edit_path(product_id: str) -> str:
    """``POST /product/202509/products/{product_id}/partial_edit`` (Partial Edit Product)."""
    pid = _strict_tiktok_id(product_id, name="product_id")
    return f"/product/{PRODUCT_PARTIAL_EDIT_API_VERSION}/products/{pid}/partial_edit"


def _numeric_id(value: str, *, name: str) -> str:
    """A TikTok id interpolated into a path must be all digits (no path injection)."""
    text = str(value).strip()
    if not text.isdigit():
        raise ValueError(f"{name} must be a numeric TikTok id")
    return text


def order_price_detail_path(order_id: str) -> str:
    """``GET /order/202407/orders/{order_id}/price_detail`` (scope seller.order.info)."""
    oid = _numeric_id(order_id, name="order_id")
    return f"/order/{ORDER_PRICE_DETAIL_API_VERSION}/orders/{oid}/price_detail"


def finance_order_transactions_path(order_id: str) -> str:
    """``GET /finance/202501/orders/{order_id}/statement_transactions`` (seller.finance.info)."""
    oid = _numeric_id(order_id, name="order_id")
    return f"/finance/{FINANCE_ORDER_TRANSACTIONS_API_VERSION}/orders/{oid}/statement_transactions"


def product_detail_path(product_id: str) -> str:
    return f"/product/{PRODUCT_API_VERSION}/products/{product_id}"


def product_inventory_update_path(product_id: str) -> str:
    return f"/product/{PRODUCT_INVENTORY_API_VERSION}/products/{product_id}/inventory/update"


def product_edit_path(product_id: str) -> str:
    return f"/product/{PRODUCT_API_VERSION}/products/{product_id}"


def category_attributes_path(category_id: str) -> str:
    return f"/product/{PRODUCT_API_VERSION}/categories/{category_id}/attributes"


def product_prices_update_path(product_id: str) -> str:
    pid = _strict_tiktok_id(product_id, name="product_id")
    return f"/product/{PRODUCT_API_VERSION}/products/{pid}/prices/update"


def fulfillment_combine_packages_path() -> str:
    return f"/fulfillment/{FULFILLMENT_API_VERSION}/packages/combine"


def fulfillment_ship_package_path(package_id: str) -> str:
    return f"/fulfillment/{FULFILLMENT_API_VERSION}/packages/{package_id}/ship"


def fulfillment_batch_ship_path() -> str:
    return f"/fulfillment/{FULFILLMENT_API_VERSION}/packages/ship"


def fulfillment_split_order_path(order_id: str) -> str:
    return f"/fulfillment/{FULFILLMENT_API_VERSION}/orders/{order_id}/split"


def fulfillment_uncombine_package_path(package_id: str) -> str:
    return f"/fulfillment/{FULFILLMENT_API_VERSION}/packages/{package_id}/uncombine"


def supply_chain_confirm_shipment_path() -> str:
    return f"/supply_chain/{SUPPLY_CHAIN_API_VERSION}/packages/sync"


def marketplace_creator_path(creator_user_id: str) -> str:
    return (
        f"/affiliate_seller/{AFFILIATE_SELLER_API_VERSION}/marketplace_creators/{creator_user_id}"
    )
