# ruff: noqa: E501
"""Vietnamese copy of every registry metric (D580, D604; owner-approved 2026-12-23).

One entry per metric id: ``short_vi`` (chip / column label), ``aliases_vi`` (words a seller or
Chat uses) and ``formula_text`` (the formula in plain Vietnamese). ``registry.py`` applies it
when ``METRICS`` is built; an id missing here, or an id here that is not a metric, raises.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import NamedTuple


class MetricCopy(NamedTuple):
    short_vi: str
    aliases_vi: tuple[str, ...]
    formula_text: str


COPY_VI: Mapping[str, MetricCopy] = MappingProxyType(
    {
        "add_to_cart_rate": MetricCopy(
            "Thêm giỏ %",
            ("tỷ lệ thêm giỏ", "% bỏ giỏ"),
            "Lượt thêm vào giỏ ÷ lượt nhấp",
        ),
        "aov": MetricCopy(
            "AOV",
            ("giá trị đơn trung bình", "giá trị trung bình mỗi đơn"),
            "GMV ÷ số đơn",
        ),
        "break_even_added_basket": MetricCopy(
            "Giỏ thêm hoà vốn",
            ("giỏ hàng cần tăng để hoà vốn voucher",),
            "Chi phí voucher mỗi đơn ÷ tỷ lệ lợi nhuận trên giá trị đơn: giá trị giỏ cần tăng thêm để voucher không lỗ",
        ),
        "cancelled_gmv": MetricCopy(
            "GMV hủy",
            ("đơn hủy", "GMV bị hủy", "tiền đơn hủy"),
            "GMV của các đơn bị hủy trong kỳ",
        ),
        "cancelled_orders": MetricCopy(
            "Đơn hủy",
            ("số đơn hủy", "đơn bị hủy"),
            "Số đơn bị hủy trong kỳ",
        ),
        "card_return": MetricCopy(
            "ΔGMV / chi phí",
            ("mỗi đồng chi phí ra bao nhiêu GMV",),
            "GMV tăng thêm của thẻ ÷ chi phí của thẻ",
        ),
        "channel_cost_pct_ads": MetricCopy(
            "CP QC %",
            ("% chi phí kênh quảng cáo",),
            "Chi phí quảng cáo ÷ doanh thu thực Quảng cáo",
        ),
        "channel_cost_pct_affiliate": MetricCopy(
            "CP TTLK %",
            ("% chi phí affiliate",),
            "Hoa hồng tiếp thị liên kết ÷ doanh thu thực Tiếp thị liên kết",
        ),
        "channel_cost_pct_organic": MetricCopy(
            "CP Organic %",
            (),
            "Luôn 0: Organic không có chi phí kênh",
        ),
        "channel_gmv_ads": MetricCopy(
            "GMV QC",
            ("GMV quảng cáo", "doanh số từ quảng cáo"),
            "GMV quảng cáo (đơn đã xác nhận), không vượt GMV còn lại sau tiếp thị liên kết",
        ),
        "channel_gmv_affiliate": MetricCopy(
            "GMV TTLK",
            ("GMV KOL", "GMV affiliate", "doanh số tiếp thị liên kết"),
            "GMV tiếp thị liên kết, không vượt GMV shop",
        ),
        "channel_gmv_organic": MetricCopy(
            "GMV Organic",
            ("GMV tự nhiên", "doanh số organic"),
            "GMV − GMV Tiếp thị liên kết − GMV Quảng cáo, không âm: Thẻ sản phẩm, Trang shop, Video, Live",
        ),
        "channel_net_revenue_ads": MetricCopy(
            "DT thực QC",
            ("doanh thu thực quảng cáo",),
            "Doanh thu thực (đơn đủ chi phí) × tỷ trọng GMV Quảng cáo",
        ),
        "channel_net_revenue_affiliate": MetricCopy(
            "DT thực TTLK",
            ("doanh thu thực tiếp thị liên kết", "doanh thu thực affiliate"),
            "Doanh thu thực (đơn đủ chi phí) × tỷ trọng GMV Tiếp thị liên kết",
        ),
        "channel_net_revenue_organic": MetricCopy(
            "DT thực Organic",
            ("doanh thu thực organic",),
            "Doanh thu thực (đơn đủ chi phí) × tỷ trọng GMV Organic",
        ),
        "channel_overlap_gmv": MetricCopy(
            "GMV trùng kênh",
            ("GMV trùng", "GMV tính hai lần"),
            "GMV quảng cáo (đơn đặt) + GMV tiếp thị liên kết − GMV shop, không âm: phần cả hai kênh cùng ghi nhận",
        ),
        # Q275 (S1, 2026-12-26): drafted on the GMV line's approved copy; owner review asked
        "channel_overlap_orders": MetricCopy(
            "Đơn trùng kênh",
            ("đơn trùng", "đơn tính hai lần"),
            "Đơn quảng cáo (đơn đặt) + đơn tiếp thị liên kết − đơn của shop, không âm: phần cả hai kênh cùng ghi nhận",
        ),
        "channel_profit_ads": MetricCopy(
            "LN Quảng cáo",
            ("lợi nhuận quảng cáo", "lãi từ quảng cáo"),
            "Doanh thu thực Quảng cáo × tỷ lệ đóng góp − chi phí quảng cáo",
        ),
        "channel_profit_affiliate": MetricCopy(
            "LN TTLK",
            ("lợi nhuận tiếp thị liên kết", "lãi affiliate"),
            "Doanh thu thực Tiếp thị liên kết × tỷ lệ đóng góp − hoa hồng tiếp thị liên kết",
        ),
        # ETL-G1 gap 21: the t3 addendum, owner-approved with short_vi "LN trước ƯĐ" (D612)
        "channel_profit_before_discount_ads": MetricCopy(
            "LN trước ƯĐ",
            (
                "lợi nhuận quảng cáo trước ưu đãi",
                "lãi từ quảng cáo nếu không giảm giá",
                "lợi nhuận quảng cáo trước combo",
            ),
            "Lợi nhuận Quảng cáo + số tiền ưu đãi × tỷ trọng GMV Quảng cáo",
        ),
        "channel_profit_before_discount_affiliate": MetricCopy(
            "LN trước ƯĐ",
            (
                "lợi nhuận tiếp thị liên kết trước ưu đãi",
                "lãi affiliate nếu không giảm giá",
                "lợi nhuận TTLK trước combo",
            ),
            "Lợi nhuận Tiếp thị liên kết + số tiền ưu đãi × tỷ trọng GMV Tiếp thị liên kết",
        ),
        "channel_profit_before_discount_organic": MetricCopy(
            "LN trước ƯĐ",
            (
                "lợi nhuận organic trước ưu đãi",
                "lãi tự nhiên nếu không giảm giá",
                "lợi nhuận organic trước combo",
            ),
            "Lợi nhuận Organic + số tiền ưu đãi × tỷ trọng GMV Organic",
        ),
        "channel_profit_organic": MetricCopy(
            "LN Organic",
            ("lợi nhuận organic", "lãi tự nhiên"),
            "Doanh thu thực Organic × tỷ lệ đóng góp",
        ),
        "channel_share_ads": MetricCopy(
            "% Quảng cáo",
            ("tỷ trọng quảng cáo", "% GMV quảng cáo"),
            "GMV Quảng cáo ÷ GMV",
        ),
        "channel_share_affiliate": MetricCopy(
            "% TTLK",
            ("tỷ trọng tiếp thị liên kết", "% GMV KOL", "% affiliate"),
            "GMV Tiếp thị liên kết ÷ GMV",
        ),
        "channel_share_organic": MetricCopy(
            "% Organic",
            ("tỷ trọng organic", "% GMV tự nhiên"),
            "GMV Organic ÷ GMV",
        ),
        "clicks": MetricCopy(
            "Lượt nhấp",
            ("lượt nhấp", "lượt click", "lượt bấm"),
            "Số lần khách bấm vào sản phẩm",
        ),
        "contribution": MetricCopy(
            "LN đóng góp",
            ("lợi nhuận đóng góp", "lãi trước quảng cáo"),
            "Lợi nhuận gộp − phí sàn − vận chuyển",
        ),
        "contribution_rate": MetricCopy(
            "Tỷ lệ đóng góp (nội bộ)",
            (),
            "Lợi nhuận đóng góp ÷ doanh thu thực (đơn đủ chi phí); dùng để chia lợi nhuận theo kênh",
        ),
        "cost_ads": MetricCopy(
            "Quảng cáo",
            ("chi phí quảng cáo", "tiền chạy quảng cáo", "tiền ads"),
            "Chi phí quảng cáo của kỳ, theo báo cáo quảng cáo",
        ),
        "cost_ads_campaign": MetricCopy(
            "CP QC chiến dịch",
            ("chi phí chiến dịch", "tiền chạy chiến dịch"),
            "Chi phí quảng cáo của chiến dịch trong kỳ, theo báo cáo quảng cáo",
        ),
        "cost_ads_pct": MetricCopy(
            "Quảng cáo %",
            ("% quảng cáo", "tỷ lệ chi phí quảng cáo"),
            "Chi phí quảng cáo ÷ doanh thu thực (mọi đơn)",
        ),
        "cost_ads_product": MetricCopy(
            "CP QC sản phẩm",
            ("chi phí quảng cáo sản phẩm",),
            "Chi phí quảng cáo chia cho sản phẩm theo báo cáo quảng cáo theo sản phẩm (decision #39)",
        ),
        "cost_affiliate": MetricCopy(
            "Hoa hồng TTLK",
            ("hoa hồng KOL", "hoa hồng affiliate", "hoa hồng tiếp thị liên kết"),
            "Hoa hồng tiếp thị liên kết sàn đã trừ khi đối soát, trên mọi đơn đủ chi phí (cả đơn chưa gắn cờ tiếp thị liên kết)",
        ),
        "cost_affiliate_pct": MetricCopy(
            "Hoa hồng TTLK %",
            ("% hoa hồng", "% tiếp thị liên kết"),
            "Hoa hồng tiếp thị liên kết ÷ doanh thu thực (mọi đơn)",
        ),
        "cost_cogs": MetricCopy(
            "Giá vốn",
            ("giá vốn", "tiền hàng", "giá nhập"),
            "Giá vốn của sản phẩm đã bán",
        ),
        "cost_cogs_pct": MetricCopy(
            "Giá vốn %",
            ("% giá vốn", "tỷ lệ giá vốn"),
            "Giá vốn ÷ doanh thu thực (mọi đơn)",
        ),
        "cost_coverage": MetricCopy(
            "Phủ giá vốn",
            ("độ phủ giá vốn", "tỷ lệ có giá vốn"),
            "GMV của các dòng đơn đã có giá vốn ÷ GMV của mọi dòng đơn",
        ),
        "cost_fees": MetricCopy(
            "Phí sàn",
            ("phí sàn", "phí Shopee", "phí cố định", "phí thanh toán"),
            "Phí Shopee thu: phí cố định, phí thanh toán, phí dịch vụ, phí hạ tầng",
        ),
        "cost_fees_pct": MetricCopy(
            "Phí sàn %",
            ("% phí sàn", "tỷ lệ phí sàn"),
            "Phí sàn ÷ doanh thu thực (mọi đơn)",
        ),
        "cost_marketing": MetricCopy(
            "Marketing",
            ("chi phí marketing", "tiền marketing"),
            "Quảng cáo + tiếp thị liên kết + ưu đãi của kỳ",
        ),
        "cost_marketing_pct": MetricCopy(
            "Marketing %",
            ("% chi phí marketing",),
            "Chi phí marketing ÷ doanh thu thực (mọi đơn)",
        ),
        "cost_offer_combo": MetricCopy(
            "Combo",
            ("combo", "giảm giá combo"),
            "Tiền giảm từ combo khuyến mãi",
        ),
        "cost_offer_promo": MetricCopy(
            "Khuyến mãi",
            ("khuyến mãi", "giảm giá sản phẩm"),
            "Tiền giảm từ chương trình khuyến mãi của shop",
        ),
        "cost_offer_voucher": MetricCopy(
            "Voucher",
            ("voucher", "mã giảm giá"),
            "Tiền giảm từ voucher của shop",
        ),
        "cost_offers": MetricCopy(
            "Ưu đãi",
            ("ưu đãi", "khuyến mãi", "giảm giá"),
            "Khuyến mãi + voucher của shop + combo đã áp dụng cho đơn; đã trừ sẵn trong số tiền khách trả",
        ),
        "cost_offers_pct": MetricCopy(
            "Ưu đãi %",
            ("% ưu đãi", "% khuyến mãi"),
            "Ưu đãi ÷ doanh thu thực (mọi đơn)",
        ),
        "cost_other": MetricCopy(
            "MKT khác",
            ("chi phí marketing khác",),
            "Các khoản marketing khác shop nhập (ngoài quảng cáo và tiếp thị liên kết)",
        ),
        "cost_other_pct": MetricCopy(
            "MKT khác %",
            ("% marketing khác",),
            "Chi phí marketing khác ÷ doanh thu thực (mọi đơn)",
        ),
        "cost_packaging": MetricCopy(
            "Đóng gói",
            ("chi phí đóng gói", "tiền hộp"),
            "Chi phí đóng gói của các đơn",
        ),
        "cost_packaging_pct": MetricCopy(
            "Đóng gói %",
            ("% đóng gói",),
            "Chi phí đóng gói ÷ doanh thu thực (mọi đơn)",
        ),
        "cost_shipping": MetricCopy(
            "Vận chuyển",
            ("phí vận chuyển", "phí ship"),
            "Phí vận chuyển shop chịu, sau phần khách trả và trợ giá",
        ),
        "cost_shipping_pct": MetricCopy(
            "Vận chuyển %",
            ("% phí vận chuyển",),
            "Chi phí vận chuyển ÷ doanh thu thực (mọi đơn)",
        ),
        "cost_total": MetricCopy(
            "Tổng chi phí",
            ("tổng chi phí", "tất cả chi phí"),
            "Giá vốn + đóng gói + phí sàn + vận chuyển + quảng cáo + hoa hồng + ưu đãi + marketing khác (t3/G1 gap 1 bỏ ưu đãi: đã trừ trong doanh thu thực)",
        ),
        "cost_total_pct": MetricCopy(
            "Tổng chi phí %",
            ("% tổng chi phí",),
            "Tổng chi phí ÷ doanh thu thực (mọi đơn)",
        ),
        "cpa": MetricCopy(
            "CPA",
            ("CPA", "chi phí mỗi đơn quảng cáo"),
            "Chi phí quảng cáo ÷ số đơn quảng cáo",
        ),
        "ctor": MetricCopy(
            "CTOR",
            ("tỷ lệ chuyển đổi", "tỷ lệ ra đơn", "tỷ lệ chốt đơn"),
            "Số đơn ÷ lượt nhấp: trong 100 lượt nhấp có bao nhiêu thành đơn",
        ),
        "ctor_ads": MetricCopy(
            "CTOR QC",
            ("tỷ lệ chuyển đổi quảng cáo",),
            "Đơn quảng cáo ÷ lượt nhấp quảng cáo (đơn đã đặt)",
        ),
        "ctr": MetricCopy(
            "CTR",
            ("tỷ lệ nhấp", "tỷ lệ click"),
            "Lượt nhấp ÷ lượt xem: trong 100 lượt xem có bao nhiêu lượt nhấp",
        ),
        "ctr_ads": MetricCopy(
            "CTR QC",
            ("tỷ lệ nhấp quảng cáo",),
            "Lượt nhấp quảng cáo ÷ lượt xem quảng cáo",
        ),
        "days_left": MetricCopy(
            "Còn (ngày)",
            ("còn bán được bao lâu", "số ngày tồn"),
            "Tồn kho ÷ bán mỗi ngày",
        ),
        "delivered_revenue": MetricCopy(
            "DT thành công",
            ("doanh thu đơn thành công", "doanh thu đã giao"),
            "GMV − đơn hủy − đơn đang giao − đơn hoàn − đơn chưa rõ trạng thái",
        ),
        "flash_sale_product_clicks": MetricCopy(
            "Lượt nhấp SP FS",
            ("lượt nhấp sản phẩm flash sale",),
            "Số lượt nhấp vào sản phẩm trong Flash Sale",
        ),
        "flash_sale_product_ctr": MetricCopy(
            "CTR SP FS",
            ("tỷ lệ nhấp sản phẩm flash sale",),
            "Lượt nhấp sản phẩm Flash Sale ÷ lượt xem sản phẩm Flash Sale",
        ),
        "flash_sale_product_gmv": MetricCopy(
            "GMV SP FS",
            ("GMV sản phẩm flash sale",),
            "GMV của sản phẩm trong Flash Sale",
        ),
        "flash_sale_product_impressions": MetricCopy(
            "Lượt xem SP FS",
            ("lượt xem sản phẩm flash sale",),
            "Số lượt xem sản phẩm trong Flash Sale",
        ),
        "flash_sale_product_orders": MetricCopy(
            "Đơn SP FS",
            ("số đơn sản phẩm flash sale",),
            "Số đơn của sản phẩm trong Flash Sale",
        ),
        "flash_sale_product_units": MetricCopy(
            "SP bán FS",
            ("số lượng bán flash sale",),
            "Số lượng bán của sản phẩm trong Flash Sale",
        ),
        "flash_sale_slot_buyers": MetricCopy(
            "Người mua khung FS",
            ("người mua flash sale",),
            "Số người mua trong khung giờ Flash Sale",
        ),
        "flash_sale_slot_clicks": MetricCopy(
            "Lượt nhấp khung FS",
            ("lượt nhấp flash sale", "lượt click flash sale"),
            "Số lượt nhấp vào khung giờ Flash Sale",
        ),
        "flash_sale_slot_ctr": MetricCopy(
            "CTR khung FS",
            ("tỷ lệ nhấp flash sale",),
            "Lượt nhấp khung Flash Sale ÷ lượt xem khung Flash Sale",
        ),
        "flash_sale_slot_gmv": MetricCopy(
            "GMV khung FS",
            ("doanh số flash sale", "GMV flash sale"),
            "GMV của khung giờ Flash Sale",
        ),
        "flash_sale_slot_gmv_per_buyer": MetricCopy(
            "GMV / người mua FS",
            ("chi tiêu mỗi người mua flash sale",),
            "GMV khung Flash Sale ÷ người mua khung Flash Sale",
        ),
        "flash_sale_slot_impressions": MetricCopy(
            "Lượt xem khung FS",
            ("lượt xem flash sale",),
            "Số lượt xem của khung giờ Flash Sale",
        ),
        "flash_sale_slot_orders": MetricCopy(
            "Đơn khung FS",
            ("số đơn flash sale",),
            "Số đơn trong khung giờ Flash Sale",
        ),
        "flash_sale_slot_units": MetricCopy(
            "SP bán khung FS",
            ("sản phẩm bán flash sale",),
            "Số sản phẩm bán trong khung giờ Flash Sale",
        ),
        "gmv": MetricCopy(
            "GMV",
            ("doanh số", "doanh thu", "tổng tiền bán"),
            "Doanh số của shop theo Seller Centre",
        ),
        "gross_profit": MetricCopy(
            "LN gộp",
            ("lợi nhuận gộp", "lãi gộp"),
            "Doanh thu thực (đơn đủ chi phí) − giá vốn − đóng gói",
        ),
        "in_transit_gmv": MetricCopy(
            "GMV đang giao",
            ("đơn đang giao", "hàng đang giao"),
            "GMV của các đơn chưa giao xong",
        ),
        "in_transit_orders": MetricCopy(
            "Đơn đang giao",
            ("số đơn đang giao",),
            "Số đơn chưa giao xong",
        ),
        "items_per_order": MetricCopy(
            "Món / đơn",
            ("số món mỗi đơn", "sản phẩm mỗi đơn"),
            "Sản phẩm bán ÷ số đơn",
        ),
        "kol_commission": MetricCopy(
            "Hoa hồng KOL",
            ("hoa hồng KOL",),
            "Hoa hồng trả cho KOL trong kỳ",
        ),
        "kol_gmv": MetricCopy(
            "GMV KOL",
            ("doanh số KOL", "GMV của KOL"),
            "GMV từ các đơn do KOL mang về",
        ),
        "kol_net": MetricCopy(
            "LN KOL",
            ("lợi nhuận KOL", "lãi từ KOL"),
            "Lợi nhuận từ các đơn của KOL sau hoa hồng",
        ),
        "kol_share": MetricCopy(
            "% KOL",
            ("tỷ trọng KOL", "% GMV KOL"),
            "GMV KOL ÷ GMV",
        ),
        "kol_status": MetricCopy(
            "Hiệu quả KOL",
            ("KOL có lời không", "đánh giá KOL"),
            "Juli xếp KOL theo lợi nhuận ròng và ROI KOL (tốt / cần xem / lỗ)",
        ),
        "margin": MetricCopy(
            "Biên LN",
            ("biên lợi nhuận", "% lãi", "tỷ suất lợi nhuận"),
            "Lợi nhuận ÷ doanh thu thực (đơn đủ chi phí)",
        ),
        "margin_contribution": MetricCopy(
            "Biên đóng góp",
            ("biên đóng góp", "% lãi trước quảng cáo"),
            "Lợi nhuận đóng góp ÷ doanh thu thực (đơn đủ chi phí)",
        ),
        "margin_gross": MetricCopy(
            "Biên gộp",
            ("biên lợi nhuận gộp", "% lãi gộp"),
            "Lợi nhuận gộp ÷ doanh thu thực (đơn đủ chi phí)",
        ),
        "margin_sale": MetricCopy(
            "Biên ở giá bán",
            ("biên ở giá bán", "lãi mỗi sản phẩm ở giá hiện tại"),
            "(Giá bán sau VAT − phí sàn − giá vốn − đóng gói) ÷ giá bán sau VAT, cho một sản phẩm",
        ),
        "net_revenue": MetricCopy(
            "DT thực",
            ("doanh thu thực", "tiền khách trả sau ưu đãi"),
            "Số tiền khách trả sau ưu đãi, trừ VAT theo thiết lập của shop, mọi đơn",
        ),
        "orders": MetricCopy(
            "Đơn",
            ("số đơn", "đơn hàng"),
            "Số đơn theo Seller Centre (không tính đơn hoàn tiền)",
        ),
        "orders_per_add_to_cart": MetricCopy(
            "Đơn / thêm giỏ",
            ("tỷ lệ giỏ thành đơn",),
            "Số đơn ÷ lượt thêm vào giỏ",
        ),
        "payout": MetricCopy(
            "Thực nhận",
            ("tiền về", "tiền Shopee trả", "thực nhận"),
            "Số tiền Shopee chuyển về cho shop, theo báo cáo thu nhập",
        ),
        "placed_ad_gmv": MetricCopy(
            "GMV QC (đặt)",
            ("GMV quảng cáo Shopee", "GMV quảng cáo đơn đặt"),
            "GMV mà báo cáo quảng cáo ghi cho quảng cáo, tính theo đơn đã đặt (Báo cáo DVHT)",
        ),
        "profit": MetricCopy(
            "Lợi nhuận",
            ("lợi nhuận", "lãi", "lời", "lợi nhuận ròng"),
            "Lợi nhuận đóng góp − quảng cáo − hoa hồng tiếp thị liên kết − marketing khác, trên đơn đủ chi phí",
        ),
        "profit_per_order": MetricCopy(
            "LN / đơn",
            ("lãi mỗi đơn", "lợi nhuận một đơn"),
            "Lợi nhuận ÷ số đơn",
        ),
        "profit_rate_order_value": MetricCopy(
            "LN / giá trị đơn",
            ("lợi nhuận trên giá trị đơn", "% lãi mỗi đơn"),
            "Lợi nhuận mỗi đơn ÷ AOV",
        ),
        "promo_programme_buyers": MetricCopy(
            "Người mua CT",
            ("số người mua chương trình",),
            "Số người mua trong chương trình",
        ),
        "promo_programme_gmv": MetricCopy(
            "GMV CT",
            ("GMV chương trình của shop", "doanh số chương trình"),
            "GMV của các đơn thuộc chương trình khuyến mãi của shop",
        ),
        "promo_programme_gmv_per_buyer": MetricCopy(
            "GMV / người mua CT",
            ("chi tiêu mỗi người mua chương trình",),
            "GMV chương trình ÷ người mua chương trình",
        ),
        "promo_programme_orders": MetricCopy(
            "Đơn CT",
            ("số đơn chương trình",),
            "Số đơn thuộc chương trình",
        ),
        "promo_programme_units": MetricCopy(
            "SP bán CT",
            ("sản phẩm bán trong chương trình",),
            "Số sản phẩm bán trong chương trình",
        ),
        "refund_gmv": MetricCopy(
            "GMV hoàn",
            ("hoàn tiền", "trả hàng", "đơn hoàn", "GMV hoàn trả"),
            "GMV của các đơn hoàn tiền hoặc trả hàng trong kỳ",
        ),
        "refund_orders": MetricCopy(
            "Đơn hoàn",
            ("số đơn hoàn", "số đơn trả hàng"),
            "Số đơn hoàn tiền hoặc trả hàng trong kỳ",
        ),
        "refund_share": MetricCopy(
            "Tỷ lệ hoàn",
            ("tỷ lệ hoàn tiền", "tỷ lệ trả hàng", "% hoàn"),
            "GMV hoàn tiền / trả hàng ÷ GMV",
        ),
        "restock_units": MetricCopy(
            "Nhập thêm",
            ("cần nhập bao nhiêu", "số lượng nhập hàng"),
            "Bán mỗi ngày × (thời gian chờ hàng + số ngày muốn đủ hàng) − tồn kho hiện có, không âm",
        ),
        "roas": MetricCopy(
            "ROAS",
            ("ROAS", "doanh thu trên chi phí quảng cáo"),
            "GMV quảng cáo (đơn đặt) ÷ chi phí quảng cáo",
        ),
        "roas_break_even": MetricCopy(
            "ROAS hoà vốn",
            ("ROAS hoà vốn", "ROAS tối thiểu"),
            "Doanh thu thực (đơn đủ chi phí) ÷ lợi nhuận đóng góp: mức ROAS cần đạt để quảng cáo không lỗ",
        ),
        "roas_direct": MetricCopy(
            "ROAS trực tiếp",
            ("ROAS trực tiếp",),
            "GMV trực tiếp của quảng cáo ÷ chi phí quảng cáo (đơn đặt)",
        ),
        "roi": MetricCopy(
            "ROI",
            ("ROI", "lời bao nhiêu lần chi phí"),
            "Lợi nhuận ÷ Tổng chi phí; một số lần, không phải phần trăm",
        ),
        "roi_kol": MetricCopy(
            "ROI KOL",
            ("KOL lời bao nhiêu lần",),
            "(Lợi nhuận ròng KOL − chi phí mẫu) ÷ (hoa hồng KOL + chi phí mẫu)",
        ),
        "runs_out_on": MetricCopy(
            "Hết hàng",
            ("ngày hết hàng", "bao giờ hết hàng"),
            "Hôm nay + số ngày còn bán được",
        ),
        "units": MetricCopy(
            "SP bán",
            ("số lượng bán", "sản phẩm bán ra"),
            "Tổng số sản phẩm bán trong kỳ",
        ),
        "units_per_day": MetricCopy(
            "Bán / ngày",
            ("bán mỗi ngày", "tốc độ bán"),
            "Sản phẩm bán ÷ số ngày của kỳ",
        ),
        "unknown_status_gmv": MetricCopy(
            "GMV chưa rõ",
            ("đơn chưa rõ trạng thái",),
            "GMV của các đơn Juli chưa đọc được trạng thái",
        ),
        "views": MetricCopy(
            "Lượt xem",
            ("lượt xem", "lượt hiển thị", "số người thấy"),
            "Số lần khách thấy sản phẩm",
        ),
        "voucher_claims": MetricCopy(
            "Lượt lấy",
            ("lượt lưu voucher", "lượt nhận voucher"),
            "Số lượt khách lấy (lưu) voucher",
        ),
        "voucher_cost": MetricCopy(
            "CP voucher",
            ("tiền voucher", "chi phí mã giảm giá"),
            "Tổng tiền giảm của voucher do shop chịu",
        ),
        "voucher_cost_pct": MetricCopy(
            "CP voucher %",
            ("% chi phí voucher",),
            "Chi phí voucher ÷ GMV các đơn dùng voucher",
        ),
        "voucher_cost_per_order": MetricCopy(
            "CP voucher / đơn",
            ("tiền voucher mỗi đơn",),
            "Chi phí voucher ÷ số đơn dùng voucher",
        ),
        "voucher_gmv": MetricCopy(
            "GMV voucher",
            ("doanh số voucher", "GMV đơn dùng voucher"),
            "GMV của các đơn có dùng voucher",
        ),
        "voucher_orders": MetricCopy(
            "Đơn voucher",
            ("số đơn dùng voucher",),
            "Số đơn có dùng voucher",
        ),
        "voucher_units": MetricCopy(
            "SP bán voucher",
            ("sản phẩm bán bằng voucher",),
            "Số sản phẩm bán trong các đơn dùng voucher",
        ),
    }
)
