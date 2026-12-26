/**
 * One label table per platform for traffic sources and stream terms (W3 U-1).
 *
 * Every screen that names a source (Thẻ sản phẩm, Trang shop / Tab cửa hàng, Video, Live, Tiếp thị liên kết,
 * Dịch vụ hiển thị / Quảng cáo) reads it here, so a term is spelled once per marketplace. Shopee strings are
 * unchanged from the maps this table replaced; TikTok follows decision #7:
 * Organic = Thẻ sản phẩm + Video + LIVE, TTLK = Tiếp thị liên kết, these four sum to the shop total, Tab cửa hàng
 * is shown outside the total (`inTotal: false`), Quảng cáo is "—" until the Business API scope exists.
 */

import { METRIC_DEFS } from "./metrics/registry.generated";
import type { ShopPlatform as NavPlatform } from "./shop-platform";

/** The source keys in the URL / layer 4 (`source_metrics_daily.source`). */
export type SourceKey = "all" | "the_san_pham" | "trang_shop" | "live" | "video" | "lien_ket" | "ads";

export interface SourceLabel {
  /** The name on chips, headings and breadcrumbs. */
  readonly name: string;
  /** The name in a funnel row (Quyết định "Chi tiết" by source). */
  readonly funnel: string;
  /** Counted in the shop total? Tab cửa hàng overlaps the other sources on TikTok, so it is not. */
  readonly inTotal: boolean;
  /** The platform gives no numbers for this source: every metric shows "—". */
  readonly unavailable: boolean;
}

const src = (name: string, funnel = name, inTotal = true, unavailable = false): SourceLabel => ({ name, funnel, inTotal, unavailable });

export const SOURCE_LABEL_TABLE: Readonly<Record<NavPlatform, Readonly<Record<SourceKey, SourceLabel>>>> = {
  shopee: {
    all: src("Tất cả"),
    the_san_pham: src("Thẻ sản phẩm", "Thẻ sản phẩm (ngoài Trang shop)"),
    trang_shop: src("Trang shop"),
    live: src("Live"),
    video: src("Video"),
    lien_ket: src("Tiếp thị liên kết", "Liên kết"),
    ads: src("Dịch vụ hiển thị"),
  },
  tiktok: {
    all: src("Tất cả"),
    the_san_pham: src("Thẻ sản phẩm"),
    trang_shop: src("Tab cửa hàng", "Tab cửa hàng", false),
    live: src("LIVE"),
    video: src("Video"),
    lien_ket: src("Tiếp thị liên kết"),
    ads: src("Quảng cáo", "Quảng cáo", true, true),
  },
};

/** Source key for a funnel / flow key from the API (`the_san_pham_khac` is Thẻ sản phẩm). */
export function sourceKeyOfFlow(apiKey: string): string {
  return apiKey === "the_san_pham_khac" ? "the_san_pham" : apiKey;
}

export function isSourceKey(key: string): key is SourceKey {
  return key in SOURCE_LABEL_TABLE.shopee;
}

/** The offer-type filters of the source chips (`src=`), the same on both platforms. */
export const OFFER_NAME_TABLE: Readonly<Record<string, string>> = { none: "Không ưu đãi", voucher: "Voucher", promo: "Khuyến mãi", combo: "Combo" };

/** The name of a source on a platform; an unknown key is returned as is. */
export function sourceName(platform: NavPlatform, key: string): string {
  if (key in OFFER_NAME_TABLE) return OFFER_NAME_TABLE[key]!;
  const k = sourceKeyOfFlow(key);
  return isSourceKey(k) ? SOURCE_LABEL_TABLE[platform][k].name : key;
}

/** The name of a source in a funnel row, or null when the key is not a source (the caller falls back). */
export function sourceFunnelName(platform: NavPlatform, apiKey: string): string | null {
  if (apiKey === "chenh_lech_nguon") return "Chênh lệch nguồn";
  const k = sourceKeyOfFlow(apiKey);
  return isSourceKey(k) ? SOURCE_LABEL_TABLE[platform][k].funnel : null;
}

/** Sources outside the shop total on a platform (TikTok: Tab cửa hàng). */
export function sourcesOutsideTotal(platform: NavPlatform): readonly SourceKey[] {
  return (Object.keys(SOURCE_LABEL_TABLE[platform]) as SourceKey[]).filter((k) => !SOURCE_LABEL_TABLE[platform][k].inTotal);
}

/** True when the platform gives no numbers for the source (render "—", never 0). */
export function sourceUnavailable(platform: NavPlatform, key: string): boolean {
  const k = sourceKeyOfFlow(key);
  return isSourceKey(k) && SOURCE_LABEL_TABLE[platform][k].unavailable;
}

/** Stream ids used by the Ops screens (`product_card`, `shop_tab`, `seller_video`, `seller_live`, `affiliate`). */
export type StreamKey = "product_card" | "shop_tab" | "seller_video" | "seller_live" | "affiliate";

export const STREAM_LABEL_TABLE: Readonly<Record<NavPlatform, Readonly<Partial<Record<StreamKey, string>>>>> = {
  tiktok: { product_card: "Thẻ sản phẩm", shop_tab: "Tab cửa hàng", seller_video: "Video", seller_live: "LIVE" },
  shopee: { product_card: "Thẻ sản phẩm", seller_video: "Video", seller_live: "Live", affiliate: "Tiếp thị liên kết" },
};

/** Short stream names for a settings summary line. */
export const STREAM_SHORT_LABEL_TABLE: Readonly<Record<NavPlatform, Readonly<Partial<Record<StreamKey, string>>>>> = {
  tiktok: { product_card: "Thẻ SP", shop_tab: "Tab", seller_video: "Video", seller_live: "LIVE" },
  shopee: { product_card: "Thẻ SP", seller_video: "Video", seller_live: "Live", affiliate: "TTLK" },
};

export function streamName(platform: NavPlatform, id: string): string {
  return STREAM_LABEL_TABLE[platform][id as StreamKey] ?? id;
}

export function streamShortName(platform: NavPlatform, id: string): string {
  return STREAM_SHORT_LABEL_TABLE[platform][id as StreamKey] ?? id;
}

/** Other terms that were spelled in several places. */
export const TERM_LABEL_TABLE: Readonly<Record<NavPlatform, { readonly affiliate: string; readonly allChannels: string; readonly kol: string }>> = {
  tiktok: { affiliate: "Tiếp thị liên kết", allChannels: "Tất cả kênh", kol: "Tiếp thị liên kết theo KOL" },
  shopee: { affiliate: "Tiếp thị liên kết", allChannels: "Tất cả kênh", kol: "Tiếp thị liên kết theo KOL" },
};

/** Tổng quan channel-split row keys → the source they are. */
const CHANNEL_KEY_SOURCE: Readonly<Record<string, SourceKey>> = {
  organic_card: "the_san_pham",
  organic_shop: "trang_shop",
  organic_video: "video",
  organic_live: "live",
  affiliate: "lien_ket",
};

/** The row that holds what the sources do not explain (a TikTok window with days lacking a breakdown). */
const GAP_KEY = "chenh_lech_nguon";
const GAP_LABEL = "Chênh lệch nguồn";

/** E20 (rule 7): the TTLK row's tag for the orders whose settlement commission it holds without the affiliate flag. Owner copy review pending (D712). */
export const UNFLAGGED_ORDERS_LABEL = "đơn chưa gắn cờ";

/** v10 §6.7 rule 2: the named overlap line of the channel rows (registry `channel_overlap_gmv`). */
export const OVERLAP_KEY = "channel_overlap";

/** A row's label (rule 6): the backend's when it sends one, else this table's; never the raw key. */
export function channelRowLabel(platform: NavPlatform, row: { readonly key: string; readonly label?: string | null }): string {
  return row.label ? row.label : channelName(platform, row.key);
}

/** Names of the channel-split rows of Tổng quan (`ChannelKey`). TikTok has no DVHT: its ad rows read Quảng cáo. */
export function channelName(platform: NavPlatform, key: string): string {
  if (key === GAP_KEY) return GAP_LABEL;
  if (key === "organic") return "Organic";
  if (key === "ads") return "Quảng cáo";
  if (key === "ads_product") return platform === "shopee" ? "DVHT Sản phẩm" : "Quảng cáo";
  if (key === "ads_shop") return platform === "shopee" ? "DVHT Shop+" : "Quảng cáo";
  if (key === "ads_livestream") return "Livestream";
  if (key === "ads_other") return "Khác";
  if (key === OVERLAP_KEY) return METRIC_DEFS.channel_overlap_gmv.label_vi;
  const source = CHANNEL_KEY_SOURCE[key];
  return source ? sourceName(platform, source) : key;
}

/** Names of the Phân tích `channel` values (the luồng a row opens); null when the key is not a channel. */
export function channelLabel(platform: NavPlatform, key: string): string | null {
  if (key === GAP_KEY) return GAP_LABEL;
  if (key === "ads_product" || key === "ads_shop") return channelName(platform, key);
  return isSourceKey(key) && key !== "all" && key !== "ads" ? sourceName(platform, key) : null;
}

/** The marketplace's name on the platform chip and in "no data yet" titles. */
export const PLATFORM_NAME_TABLE: Readonly<Record<NavPlatform, string>> = { shopee: "Shopee", tiktok: "TikTok Shop" };

/** Juli Ops pages under `/ops/shops/<id>/shopee/*` and Mô phỏng: the page title, the tab strip name and the honest empty state (D397). */
export const OPS_PAGE_LABEL = {
  title: (platform: NavPlatform, page: string): string => `${PLATFORM_NAME_TABLE[platform]} · ${page}`,
  navLabel: (platform: NavPlatform): string => `Dashboard ${PLATFORM_NAME_TABLE[platform]}`,
  unavailable: (platform: NavPlatform, what: string): string => `${what} chưa có cho shop ${PLATFORM_NAME_TABLE[platform]}.`,
} as const;

const OUTSIDE_TOTAL_BLANK_CELLS: ReadonlySet<string> = new Set(["orders", "ctor", "aov"]);

/** The source a Tổng quan channel row is (`organic_shop` is Tab cửa hàng); null for the parents. */
export function sourceOfChannelKey(key: string): SourceKey | null {
  if (key === "ads" || key === "ads_product" || key === "ads_shop" || key === "ads_livestream" || key === "ads_other") return "ads";
  return CHANNEL_KEY_SOURCE[key] ?? null;
}

/** Is the channel row outside the shop total on this platform (TikTok: Tab cửa hàng)? */
export function channelOutsideTotal(platform: NavPlatform, key: string): boolean {
  const source = sourceOfChannelKey(key);
  return source !== null && !SOURCE_LABEL_TABLE[platform][source].inTotal;
}

/**
 * A cell the platform never gives, whatever the response carries: it shows "—", never 0 (R-2).
 * TikTok: every figure of Quảng cáo (no Business API scope yet); orders / CTOR / AOV of Tab cửa hàng.
 */
export function channelCellBlank(platform: NavPlatform, key: string, cell: string): boolean {
  // The gap row carries only what the sources leave out: GMV, orders and share; the rate cells are "—".
  if (key === GAP_KEY || key === OVERLAP_KEY) return !["gmv", "orders", "share"].includes(cell);
  const source = sourceOfChannelKey(key);
  if (source === null) return false;
  if (SOURCE_LABEL_TABLE[platform][source].unavailable) return true;
  return channelOutsideTotal(platform, key) && OUTSIDE_TOTAL_BLANK_CELLS.has(cell);
}

/** Rows in display order: rows outside the total go last, standing alone (not children of Organic). */
export function channelRowsForDisplay<R extends { readonly key: string; readonly parent: string | null }>(platform: NavPlatform, rows: readonly R[]): readonly R[] {
  const outside = rows.filter((r) => channelOutsideTotal(platform, r.key)).map((r) => ({ ...r, parent: null }) as R);
  const inTotal = rows.filter((r) => !channelOutsideTotal(platform, r.key));
  // Chênh lệch nguồn closes the table (absent when the whole window has a breakdown), standing alone.
  const body = inTotal.filter((r) => r.key !== GAP_KEY);
  const gap = inTotal.filter((r) => r.key === GAP_KEY).map((r) => ({ ...r, parent: null }) as R);
  return [...body, ...outside, ...gap];
}

/**
 * D399: the platform-specific words of the shared screens, one row per marketplace. A shared screen reads
 * its marketplace's words here (never spells "Shopee", "TikTok" or "Seller Centre" itself), so a Shopee shop
 * never reads TikTok's names and a TikTok shop never reads Shopee's. Sources and streams stay in the tables above.
 */
export interface PlatformLabelRow {
  /** The marketplace in a sentence. */
  readonly name: string;
  /** Its seller back office. */
  readonly sellerCentre: string;
  /** "Các bước trên …" heading of a draft card's steps. */
  readonly stepsHeading: string;
  /** Ops: label of the product-id field (Shopee ids are the only ones, so Shopee says no name; TikTok names its own). */
  readonly productIdField: string;
  /** Ops: the same label with the marketplace named (the contract-shop cycle form). */
  readonly productIdNamed: string;
  /** Ops, Nhóm thử nghiệm: the marketplace's own GMV (with cancelled / refunded orders). */
  readonly grossGmv: string;
  readonly grossGmvOnly: string;
  /** Ops, Cài đặt shop: the content-card row, the content cells and the quota help. */
  readonly contentCardsTitle: string;
  readonly contentLiveCell: string;
  readonly quotaPerCellHelp: string;
  /** Ops, Huỷ kết nối: what the disconnect does on the marketplace. */
  readonly revokeAccess: string;
  readonly noMoreWrites: string;
}

const row = (name: string, sellerCentre: string, live: string, nameProductId: boolean): PlatformLabelRow => ({
  name,
  sellerCentre,
  stepsHeading: `Các bước trên ${name}`,
  productIdField: nameProductId ? `Mã sản phẩm ${name}` : "Mã sản phẩm",
  productIdNamed: `Mã sản phẩm ${name}`,
  grossGmv: `GMV ${name} (gồm huỷ/hoàn)`,
  grossGmvOnly: `GMV (gồm đơn huỷ/hoàn, theo ${name})`,
  contentCardsTitle: `Thẻ nội dung (Video/${live})`,
  contentLiveCell: `${live} (nội dung)`,
  quotaPerCellHelp: `Mỗi chỉ số × kênh (và Video, ${live})`,
  revokeAccess: `Juli thu hồi quyền ${name} của shop và ngừng lấy dữ liệu, ngừng tạo thẻ.`,
  noMoreWrites: `Lượt chạy đang chờ được huỷ; không ghi gì thêm lên ${name}.`,
});

export const PlatformLabels: Readonly<Record<NavPlatform, PlatformLabelRow>> = {
  tiktok: row("TikTok", "Seller Center", STREAM_LABEL_TABLE.tiktok.seller_live!, true),
  shopee: row("Shopee", "Seller Centre", STREAM_LABEL_TABLE.shopee.seller_live!, false),
};
