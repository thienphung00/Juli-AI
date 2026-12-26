// The Seller Centre data endpoints the connector reads (recon 2026-10-12). Kept
// apart from map.ts so the page hook bundles only this list.

import type { MydataDataset } from "./config";

export const ENDPOINTS: Record<MydataDataset, string> = {
  traffic_overview: "/api/mydata/v1/product/traffic/overview/",
  item_by_source: "/api/mydata/v1/product/traffic/item-list/",
  item_performance: "/api/mydata/v4/product/performance/",
  shop_traffic: "/api/mydata/traffic/dashboard/overview/",
  promotion_daily: "/api/mydata/marketing/new-discount/performance-list/",
  product_overview: "/api/mydata/v2/product/overview/",
  // F6.4 (0.3.30): Flash Sale key metrics of one day (captured 2026-11-19, shapes only).
  flash_sale: "/api/mydata/marketing/flash-sale/key-metrics/",
};

export const WATCHED_PATHS: ReadonlySet<string> = new Set(Object.values(ENDPOINTS));

/**
 * SCA-C1 (0.3.53): the two Quân Sư Bán Hàng reads (capture 2026-12-22, fields-20261222.md; shapes only). GET, only the
 * session params besides: Top Từ Khóa takes none, Cạnh Tranh takes the own `itemid`, `l2catid`, `l3catid`. Kept out
 * of ENDPOINTS: the page's own calls to them are never captured passively.
 */
export const SC_ADVISOR_ENDPOINTS = {
  top_keywords: "/api/mydata/v3/seller-coach/top-keyword/overview/",
  competing: "/api/mydata/v4/seller-coach/seller-competing-products/",
} as const;
export type ScAdvisorEndpoint = keyof typeof SC_ADVISOR_ENDPOINTS;
/** The Quân Sư Bán Hàng page (Phân tích bán hàng › Quân Sư Bán Hàng › Top Từ Khóa) the reads are sent from. */
export const SC_ADVISOR_PAGE_PATH = "/datacenter/selling/top-keywords";

/** Session query params Seller Centre adds to every call; never stored or sent to Juli. */
export const SESSION_PARAMS = ["SPC_CDS", "SPC_CDS_VER"] as const;

// -- page readers (ADR-120 d.14; recon 2026-11-03) --------------------------------------
//
// The report pages' own endpoints. The hook learns each page's request (query, JSON body,
// headers) from the page's own call and replays it with a changed day / page number; it never
// invents values it has not seen. None of these carries buyer data. Allowed pages are listed
// in READER_PAGES: the scheduler opens nothing else.

import type { ReaderId } from "./config";

/** The affiliate service GraphQL path (`?q=<OperationName>`). */
export const AFFILIATE_GQL_PATH = "/api/v3/affiliateplatform/gql";

export const READER_ENDPOINTS = {
  product_list: { method: "GET", path: "/api/v3/opt/mpsku/list/v2/get_product_list" },
  campaign_info: { method: "POST", path: "/api/v3/opt/product/get_campaign_info_by_item_list/" },
  ads_homepage: { method: "POST", path: "/api/pas/v1/homepage/query/" },
  ads_time_graph: { method: "POST", path: "/api/pas/v1/report/get_time_graph/" },
  // -- one ad campaign's edit page (Connector 0.3.11, recon 2026-11-06). Captured as the page
  // loads them for the campaign it opened, and replayed (only `campaign_id` changed) for the
  // other ongoing campaigns. All four are reads: isReadOnlyPasPath guards every replay.
  ads_product_get: { method: "POST", path: "/api/pas/v1/product/get/", capture: true },
  ads_roi_recommend: { method: "POST", path: "/api/pas/v1/setup_helper/get_recommended_roi_two_target/", capture: true },
  ads_budget_edit: { method: "POST", path: "/api/pas/v1/setup_helper/get_budget_data_for_edit/", capture: true },
  ads_expense_stats: { method: "POST", path: "/api/pas/v1/setup_helper/get_campaign_expense_statistics/", capture: true },
  // -- shop totals (Connector 0.3.11, recon 2026-11-09): Phân tích bán hàng › Tổng quan. Replayed
  // (GET) for a date range from the page's own call.
  shop_key_metrics: { method: "GET", path: "/api/mydata/v3/dashboard/key-metrics/" },
  shop_order_performance: { method: "GET", path: "/api/mydata/dashboard/order-performance/" },
  // -- order list (recon 2026-11-09): the page's own answers are kept (trimmed in the page: buyer
  // name, address and phone never leave it); later list pages are replayed from the page's template.
  order_search: { method: "POST", path: "/api/v3/order/search_order_list_index", capture: true },
  order_cards: { method: "POST", path: "/api/v3/order/get_order_list_card_list", capture: true },
  // -- one order (0.3.20, captured 2026-11-15): the list page loads through Shopee's DRM bundle, so
  // the reader takes the order ids from the page's links and reads each order with this GET. Its
  // answer carries the buyer's address: it is trimmed IN THE PAGE (trimOrderDetail, an allowlist)
  // before it leaves the page, and is never kept as a captured answer.
  order_detail: { method: "GET", path: "/api/v3/order/get_one_order" },
  // -- per-order income (recon 2026-11-09): one GET per completed order, captured from the order
  // page the scheduler opened, replayed for the others with only the order id changed.
  order_income_components: {
    method: "GET",
    path: "/api/v4/accounting/pc/seller_income/income_detail/get_order_income_components",
    capture: true,
  },
  // -- returns list (batch-1204 T2, capture 04/12, shapes only): the page's own list call is kept as it loads
  // (trimmed in the page to six fields: never the buyer). POST with a JSON body (capture 04/12, addendum 2):
  // page_number (1-based) and page_size 40 page the list; the other keys are replayed as the page sent them.
  return_list: { method: "POST", path: "/api/v4/seller_center/return/return_list/get_exceptional_case_list", capture: true },
  // -- product table (Connector 0.3.12, recorded 2026-11-09): the 30-day table of Hiệu quả của sản phẩm.
  // Replayed (GET) page by page from the page's own call, only the range and the page changed.
  product_performance: { method: "GET", path: "/api/mydata/v4/product/performance/" },
  // -- group campaigns' per-product table (manual-mpd page): captured as the page loads it and
  // replayed for the other group campaigns with only `campaign_id` changed (a list read: isReadOnlyPasPath).
  ads_mpd_products: { method: "POST", path: "/api/pas/v1/product/mpd/list_item_product_performance/", capture: true },
  // -- batch 7 (7-B; Chrome capture 2026-12-08, request bodies + field names). Replayed from the ads
  // list page with the captured body (all three are reads: isReadOnlyPasPath). DVHT Shop+ keywords:
  // the settings ({campaign_id}) and the per-keyword report ({campaign_type:"shop", agg_type:"keyword",
  // filter_params:{campaign_id}, start_time, end_time}); the automatic shop-level campaign per product
  // ({reference_id, campaign_id, start_time, end_time, pagination, sorting, filter, use_paid_gmv}).
  ads_shop_keywords: { method: "POST", path: "/api/pas/v1/shop/manual/list_keyword_with_recommended_price/" },
  ads_report: { method: "POST", path: "/api/pas/v1/report/get/" },
  ads_gms_products: { method: "POST", path: "/api/pas/v1/product/gms/list_item_product_performance/" },
  voucher_list: { method: "GET", path: "/api/marketing/v3/voucher/list/" },
  // -- Combo Khuyến Mãi (0.3.35, batch-1124-a C4; P-C2 capture 24/11, shapes only). The list page
  // (discountType=bundle) POSTs the shared discount list with discount_type 3 (no tiers); one GET
  // per combo gives its tiers, buyer limit and products. Both are reads; nothing else is sent.
  combo_list: { method: "POST", path: "/api/marketing/v3/public/discount/list/" },
  combo_detail: { method: "GET", path: "/api/marketing/v3/bundle_deal/" },
  // -- Khuyến mãi của Shop (0.3.29, F4.7; captured 2026-11-19, shapes only). The page's own list /
  // active calls are kept as it loads them; metrics is kept AND replayed (GET) with one day's range.
  promotion_daily: { method: "GET", path: "/api/mydata/marketing/new-discount/performance-list/" },
  flash_sale: { method: "GET", path: "/api/mydata/marketing/flash-sale/key-metrics/" },
  // -- batch 8 (0.3.40, A7; capture 2026-11-19, shapes only): the Flash Sale slot list (one page of the
  // 10 slots that ended last, placed orders), read once per traffic job from the /datacenter tab.
  flash_sale_slots: { method: "GET", path: "/api/mydata/v2/marketing/flash-sale/overview/" },
  // batch 8 (0.3.40, A7): per product of a slot, per voucher of a day (capture 2026-12-09)
  flash_sale_ranking: { method: "GET", path: "/api/mydata/v3/marketing/flash-sale-details/product-ranking/" },
  voucher_performance: { method: "GET", path: "/api/mydata/marketing/voucher/performance/" },
  // -- shop traffic (Connector 0.3.19): the same two GET reads the daily sync and the backfill send
  // (ENDPOINTS above), replayed in the scheduler's own Truy cập tab for each day still missing.
  traffic_overview: { method: "GET", path: "/api/mydata/v1/product/traffic/overview/" },
  shop_traffic: { method: "GET", path: "/api/mydata/traffic/dashboard/overview/" },
  product_overview: { method: "GET", path: "/api/mydata/v2/product/overview/" },
  traffic_details: { method: "GET", path: "/api/mydata/v1/product/traffic/details/" },
  // -- 0.3.38 (contract 3.3, P2): the item lists, replayed per day by the item_lists reader on the /datacenter page.
  // item_performance shares its path with product_performance (the hook learns that one first; the reader sends its own params).
  item_performance: { method: "GET", path: "/api/mydata/v4/product/performance/" },
  item_by_source: { method: "GET", path: "/api/mydata/v1/product/traffic/item-list/" },
  health_overview: { method: "GET", path: "/api/accounthealth/v1/sc/shops/overview" },
  health_metric_list: { method: "GET", path: "/api/accounthealth/v1/sc/shops/metric_list" },
  health_metric_configs: { method: "GET", path: "/api/accounthealth/v1/sc/metric/configs" },
  // -- affiliate ("Tăng Đơn Cùng KOL", recon 2026-11-06). Only the conversion report is replayed
  // (a GET, page by page). Every other affiliate answer is CAPTURED as the page loads it and
  // never replayed. GraphQL calls share one path and are told apart by `?q=<operation>`: only the
  // read-only *Query* operations below are known; a `*Mutation` never matches (HARD RULE).
  affiliate_conversion: { method: "GET", path: "/api/v3/affiliateplatform/conversion/report/list" },
  affiliate_latest_date: { method: "GET", path: "/api/v3/affiliateplatform/dashboard/latest_report_date", capture: true },
  affiliate_performance: { method: "GET", path: "/api/v3/affiliateplatform/dashboard/affiliate_performance", capture: true },
  affiliate_seller_daily: { method: "GET", path: "/api/v3/affiliateplatform/dashboard/seller_daily", capture: true },
  affiliate_item_detail: { method: "GET", path: "/api/v3/affiliateplatform/dashboard/seller_item_detail", capture: true },
  affiliate_validation: { method: "GET", path: "/api/v3/affiliateplatform/validation/list", capture: true },
  affiliate_shop_campaign: { method: "POST", path: AFFILIATE_GQL_PATH, op: "GetShopCampaign", capture: true },
  affiliate_commission_list: { method: "POST", path: AFFILIATE_GQL_PATH, op: "QueryCommissionList", capture: true },
  affiliate_content_summary: { method: "POST", path: AFFILIATE_GQL_PATH, op: "QuerySellerContentSummaryQuery", capture: true },
} as const;

export type ReaderEndpoint = keyof typeof READER_ENDPOINTS;

interface EndpointSpec {
  method: string;
  path: string;
  op?: string;
  capture?: boolean;
}

const trimSlash = (path: string) => path.replace(/\/+$/, "");

/** A GraphQL operation the Connector must never send, replay or keep. */
export function isMutationOp(op: string | null | undefined): boolean {
  return typeof op === "string" && /mutation/i.test(op);
}

/**
 * The reader endpoint a (method, pathname[, gql operation]) is, or null. A GraphQL call matches
 * only its own listed operation; a mutation never matches anything.
 */
export function readerEndpointOf(method: string, pathname: string, op?: string | null): ReaderEndpoint | null {
  const wanted = trimSlash(pathname);
  if (isMutationOp(op)) return null;
  for (const [key, endpoint] of Object.entries(READER_ENDPOINTS) as [ReaderEndpoint, EndpointSpec][]) {
    if (endpoint.method !== method.toUpperCase() || trimSlash(endpoint.path) !== wanted) continue;
    if (endpoint.op !== undefined && endpoint.op !== op) continue;
    return key;
  }
  return null;
}

/** Endpoints whose answer is kept as the page loads it (their requests are never replayed). */
export function isCapturedEndpoint(endpoint: ReaderEndpoint): boolean {
  return endpoint === "campaign_info" || (READER_ENDPOINTS[endpoint] as EndpointSpec).capture === true;
}

/** The Seller Centre report pages the scheduler may open (read-only; one per reader). */
export const READER_PAGES: Record<ReaderId, { path: string }> = {
  products: { path: "/portal/product/list/all" },
  item_traffic: { path: "/datacenter/product/traffic" },
  vouchers: { path: "/portal/marketing/vouchers/list" },
  // 0.3.35: Kênh Marketing › Khuyến Mãi, Combo tab (readerPageUrl adds the tab's query)
  combos: { path: "/portal/marketing/list/discount" },
  ads: { path: "/portal/marketing/pas/index" },
  // The prefix of every campaign edit page; readerPageUrl names the campaign.
  ads_detail: { path: "/portal/marketing/pas/product/" },
  health: { path: "/portal/accounthealth" },
  shop_totals: { path: "/datacenter/overview" },
  product_period: { path: "/datacenter/product/performance" },
  // The prefix of every group campaign's page; readerPageUrl names the campaign.
  ads_products: { path: "/portal/marketing/pas/product/manual-mpd/" },
  orders: { path: "/portal/sale/order" },
  // The prefix of every order page; readerPageUrl names the order.
  order_income: { path: "/portal/sale/order/" },
  returns: { path: "/portal/sale/returnrefundcancel" },
  traffic: { path: "/datacenter/traffic/overview" },
  // 0.3.38: the item lists are read from the same /datacenter page as item_traffic (contract 3.3)
  item_lists: { path: "/datacenter/product/traffic" },
  // R0 (0.3.43): the SKU rows come out of the item_lists answers (same page, no job of its own)
  sku_performance: { path: "/datacenter/product/performance" },
  // R0 (0.3.43): the prefix of every DVHT Shop+ detail page; readerPageUrl names the campaign.
  ads_keywords: { path: "/portal/marketing/pas/shop/detail/" },
  affiliate: { path: "/portal/web-seller-affiliate/conversion_report" },
  affiliate_kols: { path: "/portal/web-seller-affiliate/affiliate_analytics" },
  affiliate_dashboard: { path: "/portal/web-seller-affiliate/dashboard" },
  affiliate_products: { path: "/portal/web-seller-affiliate/product_analytics" },
  affiliate_campaigns: { path: "/portal/web-seller-affiliate/open_campaign" },
  affiliate_commissions: { path: "/portal/web-seller-affiliate/commission_analytics" },
  affiliate_content: { path: "/portal/web-seller-affiliate/content_analytics" },
  affiliate_bills: { path: "/portal/web-seller-affiliate/validation_bill" },
};

/**
 * The Seller Centre section a reader's page is in (0.3.22): "datacenter" (Phân tích bán hàng, which
 * asks for the password again on its own) or "portal" (everything else). A login wall on one
 * section's page, while the other section reads fine, blocks that section's readers only.
 */
export function readerSection(id: ReaderId): string {
  return READER_PAGES[id].path.split("/")[1] ?? "";
}

/**
 * A /api/pas/ path the Connector may replay: its last segment must read (get / query / list).
 * The ads pages also call create / edit / update / delete / modify endpoints (the list page
 * itself calls banner/modify); none of them is ever sent by the Connector.
 */
export function isReadOnlyPasPath(pathname: string): boolean {
  const segments = pathname.replace(/\/+$/, "").split("/");
  const last = segments[segments.length - 1] ?? "";
  if (!pathname.startsWith("/api/pas/")) return false;
  if (/(create|edit|update|delete|modify|save|submit|set|toggle|pause|resume|enable|disable)/i.test(last.replace(/^get_.*$/, ""))) {
    return false;
  }
  return /^(get|query|list)(_|$)/.test(last);
}

/** The only order-service paths the Connector replays: both are list / search reads. */
export function isReadOnlyOrderPath(pathname: string): boolean {
  const last = pathname.replace(/\/+$/, "").split("/").pop() ?? "";
  return pathname.startsWith("/api/v3/order/") && /^(search_|get_)[a-z_]*list/.test(last);
}

/** The one order-detail path the Connector reads (0.3.20): a GET of one order, nothing else. */
export function isReadOnlyOrderDetailPath(pathname: string): boolean {
  return pathname.replace(/\/+$/, "") === "/api/v3/order/get_one_order";
}

/** The page a reader job opens: the campaign's own edit page for ads_detail, else the reader's page. */
export function readerPageUrl(job: {
  id: ReaderId;
  campaignIds?: string[];
  campaignKinds?: string[];
  orderIds?: string[];
}): string {
  if (job.id === "order_income") return `${READER_PAGES.order_income.path}${job.orderIds?.[0] ?? ""}`;
  if (job.id === "ads_keywords") return `${READER_PAGES.ads_keywords.path}${job.campaignIds?.[0] ?? ""}`;
  if (job.id === "ads_products") return `${READER_PAGES.ads_products.path}${job.campaignIds?.[0] ?? ""}`;
  if (job.id === "ads_detail") {
    const id = job.campaignIds?.[0] ?? "";
    const kind = job.campaignKinds?.[0] === "mpd" ? "manual-mpd" : "manual";
    return `${READER_PAGES.ads_detail.path}${kind}/${id}`;
  }
  if (job.id === "combos") return `${READER_PAGES.combos.path}?${COMBO_LIST_QUERY}`;
  return READER_PAGES[job.id].path;
}

/** The query of the discount list's Combo tab (P-C2 capture). */
export const COMBO_LIST_QUERY = "discountType=bundle&status=all&page=1";
