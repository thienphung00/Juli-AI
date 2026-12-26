"""Per-platform label tables (U10b). Shopee is a table; TikTok's sources come from the metric
registry."""

from __future__ import annotations

from juli_backend.services.analytics_agent.types import LabelTable
from juli_backend.services.metrics.registry import AGENT_TABLE_METRICS

SHOPEE_SOURCES = {
    "the_san_pham_khac": "Thẻ sản phẩm",
    "trang_shop": "Trang shop",
    "video": "Video",
    "live": "LIVE",
    "lien_ket": "Tiếp thị liên kết",
    "chenh_lech_nguon": "Chênh lệch nguồn",
    "ads": "Quảng cáo",
    "ads_product": "Dịch vụ hiển thị Sản phẩm",
    "ads_shop": "Dịch vụ hiển thị Shop+",
    "ads_livestream": "Livestream",
    "ads_other": "Khác",
    "the_san_pham": "Thẻ sản phẩm",
}
TIKTOK_TAB_SHOP = "Tab cửa hàng"
#: kinds named after a Seller Centre programme: no such kind on an open-API platform
SELLER_CENTRE_ONLY_KINDS = frozenset({"program_registration"})
METRICS_VI = {
    "gmv": "GMV",
    "orders": "Đơn hàng",
    "aov": "AOV",
    "units": "Sản phẩm bán",
    "views": "Lượt xem",
    "clicks": "Lượt click",
    "ctr": "CTR",
    "ctor": "CTOR",
    "profit": "Lợi nhuận",
    "margin": "Biên lợi nhuận",
    "margin_gross": "Biên gộp",
    "margin_contribution": "Biên đóng góp",
    "ads_spend": "Chi phí quảng cáo",
    "roas": "ROAS",
    "roas_break_even": "ROAS hoà vốn",
    "product_profit": "Lợi nhuận sản phẩm",
    "ads_unattributed": "Quảng cáo không gắn sản phẩm",
    "ads_no_order_days": "Quảng cáo ngày không có đơn",
    "other_marketing": "Marketing khác",
    "net_revenue": "Doanh thu thực",
    "ads_gmv": "GMV quảng cáo",
    "cost_ratio": "Chi phí marketing / doanh thu thực",
    "cost_total": "Tổng chi phí",
    "cost_ads": "Quảng cáo",
    "cost_affiliate": "Tiếp thị liên kết",
    "cost_offers": "Ưu đãi",
    "cancelled_orders": "Đơn hủy sau xác nhận",
}
KINDS_VI = {
    "product_discount": "Chương Trình Của Shop",
    "price": "Giá",
    "min_spend_voucher": "Mã Giảm Giá",
    "review_voucher": "Mã Giảm Giá",
    "voucher_cap": "Giới hạn voucher",
    "flash_sale": "Flash Sale Của Shop",
    "program_registration": "Chương trình Shopee",
    "bundle_deal": "Combo Khuyến Mãi",
    "add_on": "Mua Kèm Deal Sốc",
    "gift": "Mua Để Nhận Quà",
    "variation_set": "Phân loại hàng",
    "ads_budget": "Ngân sách quảng cáo",
    "ads_roas_target": "Mục tiêu ROAS quảng cáo",
    "ads_pause": "Tạm dừng quảng cáo",
    "ads_purpose": "Mục tiêu quảng cáo",
    "ads_add_product": "Thêm sản phẩm vào quảng cáo",
    "ads_remove_product": "Gỡ sản phẩm khỏi chiến dịch nhóm",
    "ads_new_campaign": "Chiến dịch quảng cáo mới",
    "ads_keywords": "Từ khoá và giá thầu quảng cáo",
    "title": "Tên sản phẩm",
    "description_first_line": "Mô tả sản phẩm",
    "keyword": "Từ khoá",
    "cover_image": "Ảnh bìa",
    "price_display": "Hiển thị giá",
    "affiliate_commission": "Hoa hồng tiếp thị liên kết",
    "affiliate_target_campaign": "Chiến dịch tiếp thị liên kết mục tiêu",
    "affiliate_invite": "Mời KOL",
    "affiliate_sample": "Gửi mẫu cho KOL",
    "combo_multi": "Combo Khuyến Mãi nhiều sản phẩm",
    "mega_sale": "Chiến dịch lớn",
    "variation_restructure": "Gom lại phân loại",
}


#: ETL-G4 (D700, owner-approved 2026-12-26): registry id -> (short name, label) of the agent-table
#: figures, used verbatim as the answer titles and legends.
AGENT_NAMES_VI: dict[str, tuple[str, str]] = {
    "basket_orders": ("Đơn theo giỏ", "Số đơn theo tổ hợp sản phẩm"),
    "band_orders": ("Đơn theo mức giá trị", "Số đơn theo mức giá trị đơn (bước 50k)"),
    "band_multi_product_orders": ("Đơn nhiều SP", "Đơn có từ 2 sản phẩm trở lên"),
    "pair_orders": ("Mua kèm", "Số đơn mua cùng hai sản phẩm"),
    "hour_orders": ("Đơn theo giờ", "Số đơn theo giờ đặt (GMT+7)"),
    "pack_single_units": ("Số lẻ đã bán", "Số đơn vị lẻ (số lượng × quy cách gói)"),
    "orders_at_or_above": (
        "Đơn từ ngưỡng",
        AGENT_TABLE_METRICS["orders_at_or_above"].label_vi,  # the registry holds the one copy
    ),
}
#: the basis, said in every agent-table answer: THE one seller-facing text (gold_reads and the
#: answers point here)
AGENT_BASIS_VI = (
    "Cách tính: đơn đã thanh toán, không gồm đơn hủy hoặc hoàn/trả; tổng có thể thấp hơn GMV của "
    "shop vì GMV giữ cả đơn hủy sau khi thanh toán."
)
#: the channel a TikTok line cannot state (D695, D696): said, never a guess
AGENT_CHANNEL_TIKTOK_VI = "TikTok chưa phân biệt kênh theo từng đơn."
AGENT_CHANNEL_VI = (
    "Kênh theo cờ tiếp thị liên kết của từng dòng đơn: {ttlk} đơn tiếp thị liên kết, "
    "{other} đơn khác."
)
AGENT_NO_DATA_VI = "Chưa có dữ liệu {title} cho kỳ này."


def shopee_labels() -> LabelTable:
    return LabelTable("shopee", dict(SHOPEE_SOURCES), dict(METRICS_VI), dict(KINDS_VI))


def tiktok_labels() -> LabelTable:
    """Only the traffic sources the registry says TikTok has; anything else renders "Khác"."""
    from juli_backend.services.metrics.registry import TRAFFIC_SOURCES, Platform

    keep = {k for k, spec in TRAFFIC_SOURCES.items() if Platform.tiktok in spec.available_on}
    sources = {k: v for k, v in SHOPEE_SOURCES.items() if k in keep}
    sources["trang_shop"] = TIKTOK_TAB_SHOP  # glossary: TikTok's term, never "Trang shop"
    kinds = {k: v for k, v in KINDS_VI.items() if k not in SELLER_CENTRE_ONLY_KINDS}
    return LabelTable("tiktok", sources, dict(METRICS_VI), kinds)


def labels_for(platform: str) -> LabelTable:
    return tiktok_labels() if platform == "tiktok" else shopee_labels()
