/** Card kind words, shared by Shopee and TikTok Đo lường (no host imports). */

const KIND_LABEL: Readonly<Record<string, string>> = {
  title: "Tên sản phẩm",
  description_first_line: "Mô tả sản phẩm",
  variation_set: "Phân loại hàng",
  cover_image: "Ảnh bìa",
  price_display: "Ghi đơn giá trên ảnh bìa",
  listing_hide: "Ẩn / hiện",
  listing_status: "Trạng thái",
  min_spend_voucher: "Mã Giảm Giá · đơn tối thiểu",
  review_voucher: "Mã Giảm Giá · không đơn tối thiểu",
  voucher: "Mã Giảm Giá",
  product_discount: "Chương Trình Của Shop",
  flash_sale: "Flash Sale Của Shop",
  promotion: "Khuyến mãi",
  combo_multi: "Combo Khuyến Mãi",
  bundle_deal: "Combo Khuyến Mãi",
  add_on: "Mua Kèm Deal Sốc",
  gift: "Mua Để Nhận Quà",
  price: "Giá",
  ads: "Dịch vụ hiển thị",
  ads_budget: "Ngân sách",
  daily_budget: "Ngân sách",
  ads_pause: "Tạm dừng",
  affiliate_sample: "Gửi mẫu",
  affiliate_invite: "Mời KOL",
  ads_roas_target: "Dịch vụ hiển thị · Mục tiêu ROAS",
  ads_remove_product: "Dịch vụ hiển thị · Xoá sản phẩm khỏi chiến dịch",
  affiliate_commission: "Tiếp thị liên kết · Hoa hồng",
  affiliate_target_campaign: "Tiếp thị liên kết · Chiến dịch mục tiêu",
  mega_sale: "Mega sale",
  ads_purpose: "Đặt mục đích chiến dịch",
  ads_keywords: "Từ khoá và giá thầu quảng cáo",
  ads_new_campaign: "Chiến dịch quảng cáo mới",
  ads_add_product: "Thêm sản phẩm vào chiến dịch nhóm",
  voucher_cap: "Mức giảm tối đa",
  program_registration: "Đăng ký chương trình Shopee",
  variation_restructure: "Gom lại phân loại",
  listing_relist: "Đưa sản phẩm trở lại (nhập hàng)",
  keyword: "Đổi từ khoá Chính",
  listing_combo: "Listing combo mới",
};

/** The kind of a card in one or two words ("Tiêu đề", "Ảnh bìa"); empty when unknown. */
export function kindLabel(card: { readonly change_kind: string }): string {
  return KIND_LABEL[card.change_kind] ?? "";
}

/**
 * One kind label end to end (B8-card-kind-label): "Combo Khuyến Mãi · Mua Kèm Deal Sốc" in Đề xuất, Thực hiện and Đo lường.
 * The Thực hiện / Đo lường rows used to print the family alone, so an approved Deal Sốc read "Combo Khuyến Mãi".
 */
export function groupText(card: { readonly family_label: string; readonly change_kind: string }): string {
  const kind = kindLabel(card);
  return [card.family_label, kind].filter((x, i, all) => x && all.indexOf(x) === i).join(" · ");
}
