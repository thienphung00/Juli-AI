"""The Shopee Open API reads of each pull (spec G-1218-shopee-api v3 §6.3) and their app.

Every path here has its own payload allowlist entry (``services/privacy/payload_allowlist``,
``api.<module>.<call>``); ``tests/unit/test_shopee_api_puller.py`` keeps the two equal.
"""

from __future__ import annotations

ORDER_LIST = "/api/v2/order/get_order_list"
ORDER_DETAIL = "/api/v2/order/get_order_detail"
ESCROW_LIST = "/api/v2/payment/get_escrow_list"
ESCROW_DETAIL_BATCH = "/api/v2/payment/get_escrow_detail_batch"
ITEM_LIST = "/api/v2/product/get_item_list"
ITEM_BASE_INFO = "/api/v2/product/get_item_base_info"
MODEL_LIST = "/api/v2/product/get_model_list"
DISCOUNT_LIST = "/api/v2/discount/get_discount_list"
ADD_ON_DEAL_LIST = "/api/v2/add_on_deal/get_add_on_deal_list"
VOUCHER_LIST = "/api/v2/voucher/get_voucher_list"
#: SAPI-R1-unhoused (D666): the combo list -> ``combo_settings``
BUNDLE_DEAL_LIST = "/api/v2/bundle_deal/get_bundle_deal_list"
#: Q268: the flash sale and follow prize lists
FLASH_SALE_LIST = "/api/v2/shop_flash_sale/get_shop_flash_sale_list"
FOLLOW_PRIZE_LIST = "/api/v2/follow_prize/get_follow_prize_list"
RETURN_LIST = "/api/v2/returns/get_return_list"
ADS_CAMPAIGN_ID_LIST = "/api/v2/ads/get_product_level_campaign_id_list"
ADS_CAMPAIGN_DAILY = "/api/v2/ads/get_product_campaign_daily_performance"
#: SAPI-R2 affiliate (Q209 owner A): the shop totals
AMS_DATA_UPDATE_TIME = "/api/v2/ams/get_performance_data_update_time"
AMS_SHOP_PERFORMANCE = "/api/v2/ams/get_shop_performance"
#: SAPI-R2-affiliate-detail (D639): conversions, product / KOL performance, campaign list
AMS_CONVERSION_REPORT = "/api/v2/ams/get_conversion_report"
AMS_PRODUCT_PERFORMANCE = "/api/v2/ams/get_product_performance"
AMS_AFFILIATE_PERFORMANCE = "/api/v2/ams/get_affiliate_performance"
AMS_TARGETED_CAMPAIGN_LIST = "/api/v2/ams/get_targeted_campaign_list"

#: pull job -> (the Juli Shopee app that owns its modules, the endpoints it reads)
JOB_ENDPOINTS: dict[str, tuple[str, tuple[str, ...]]] = {
    "orders": ("erp", (ORDER_LIST, ORDER_DETAIL)),
    "income": ("erp", (ESCROW_LIST, ESCROW_DETAIL_BATCH)),
    "products": ("erp", (ITEM_LIST, ITEM_BASE_INFO, MODEL_LIST)),
    "promotions": (
        "erp",
        (
            DISCOUNT_LIST,
            ADD_ON_DEAL_LIST,
            VOUCHER_LIST,
            BUNDLE_DEAL_LIST,
            FLASH_SALE_LIST,
            FOLLOW_PRIZE_LIST,
        ),
    ),
    "returns": ("erp", (RETURN_LIST,)),
    "ads": ("ads", (ADS_CAMPAIGN_ID_LIST, ADS_CAMPAIGN_DAILY)),
    "affiliate": (
        "ams",
        (
            AMS_DATA_UPDATE_TIME,
            AMS_SHOP_PERFORMANCE,
            AMS_CONVERSION_REPORT,
            AMS_TARGETED_CAMPAIGN_LIST,
            AMS_PRODUCT_PERFORMANCE,
            AMS_AFFILIATE_PERFORMANCE,
        ),
    ),
}


def all_endpoints() -> tuple[str, ...]:
    """Every endpoint any pull reads, once."""
    seen: dict[str, None] = {}
    for _, paths in JOB_ENDPOINTS.values():
        for path in paths:
            seen.setdefault(path)
    return tuple(seen)
