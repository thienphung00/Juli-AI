"""The Connector's Shopee readers and the datasets each one posts (L0 ingest).

Kept equal to ``READER_DATASETS`` in the Connector's Shopee ``config.ts``. Ingest owns the map
(ETL-R2: ingest imports no level above it); ``shopee_recommendations.connector_state``
re-exports it for its readers.
"""

from __future__ import annotations

#: The readers on Phân tích bán hàng (Seller Centre /datacenter), which asks for the password again.
DATACENTER_READERS = frozenset(
    {"shop_totals", "traffic", "product_period", "item_traffic", "item_lists"}
)

#: Reader -> the datasets it posts; kept equal to ``READER_DATASETS`` in
#: the Connector's Shopee `config.ts`. An accepted
#: extension ingest of any of a blocked reader's datasets proves the page was read.
READER_DATASETS: dict[str, tuple[str, ...]] = {
    "products": ("item_catalog", "item_snapshot"),
    "item_traffic": ("item_traffic_sources",),
    "vouchers": ("voucher_settings",),
    "combos": ("combo_settings",),
    # ETL-G2 (Q198): the ads hours come from the time graph the ads reader already reads (0.3.46)
    "ads": ("ads_campaign_daily", "ads_campaign_settings", "ads_hourly"),
    "ads_detail": ("ads_campaign_detail",),
    "health": ("shop_health_daily",),
    "shop_totals": ("shop_overview",),
    "product_period": ("product_period",),
    "ads_products": ("ads_campaign_period",),
    "orders": ("order_lines",),
    "order_income": ("order_income",),
    "returns": ("order_returns",),
    "traffic": (
        "traffic_overview",
        "shop_traffic",
        "product_overview",
        "promotion_daily",
        "flash_sale",
    ),
    "item_lists": ("item_performance", "item_by_source"),
    # R0 (D468): the SKU-day read and the Shop+ keyword reads (Connector >= 0.3.43)
    "sku_performance": ("sku_performance",),
    "ads_keywords": ("ads_keyword_daily", "ads_keyword_settings"),
    "affiliate": ("affiliate_order_lines",),
    "affiliate_kols": ("affiliate_partner_period",),
    "affiliate_dashboard": ("affiliate_shop_period",),
    "affiliate_products": ("affiliate_product_period",),
    "affiliate_campaigns": ("affiliate_shop_campaigns",),
    "affiliate_commissions": ("affiliate_commission_period",),
    "affiliate_content": ("affiliate_content_period",),
    "affiliate_bills": ("affiliate_bill_period",),
}


__all__ = ["DATACENTER_READERS", "READER_DATASETS"]
