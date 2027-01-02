// The Shopee pack's fixed configuration. The platform-free part (API origin, the shared daily
// request budget, fill-engine timing, fill-job polling) lives in core/config.ts and is re-exported
// here, so Shopee code keeps one import.

export * from "../../core/config";

/** The pack id: the gateway's platform name and the pairing token's `platform`. */
export const PLATFORM_ID = "shopee";
export const SELLER_CENTRE_ORIGIN = "https://banhang.shopee.vn";

/**
 * 0.3.29: Seller Centre answers /api/mydata/* only inside Phân tích bán hàng (/datacenter/...): from any
 * other page it says {"code":10000,"msg":"permission denied","result":"not login"}. Mydata requests go
 * out from such a page only; the answer from another page is never a login verdict.
 */
export const isDatacenterPath = (pathname: string): boolean => pathname.startsWith("/datacenter/");
export const isMydataPath = (pathname: string): boolean => pathname.startsWith("/api/mydata/");

/** The window.postMessage channel between the page hook and the content script. */
export const CHANNEL = "juli-connector/v1";

/** Active sync: at most one Seller Centre request per this many ms, plus jitter. */
export const MIN_REQUEST_GAP_MS = 2_000;
export const MAX_REQUEST_JITTER_MS = 1_500;
/** Daily alarm, and the random start offset so pilot shops do not sync in lock-step. */
export const SYNC_PERIOD_MINUTES = 24 * 60;
export const SYNC_START_JITTER_MINUTES = 90;
/** 0.3.56 (t2 F2): after a daily sync that sent nothing (another computer reads, halted, budget spent, session dead), the start / heartbeat catch-up waits this long before it asks again (the daily alarm's own time is untouched). */
export const SYNC_RETRY_MINUTES = 60;

/**
 * One-time backfill after pairing: the last this-many finished GMT+7 days, one
 * day per round trip to the Seller Centre tab, at the same ≥ 2 s + jitter pace.
 */
export const BACKFILL_DAYS = 30;
/** A backfill day sent to a tab with no answer after this long is sent again. */
export const BACKFILL_IN_FLIGHT_TIMEOUT_MS = 3 * 60_000;
/** Transient Seller Centre failures (5xx, 429, network) tolerated per day before stopping. */
export const BACKFILL_MAX_DAY_ATTEMPTS = 3;

/**
 * Item-level mydata pages (item_performance, item_by_source) in the daily sync and the backfill.
 * Off until 0.3.18 (D31.6: the first recon saw only empty item lists); Connector 0.3.19 turns them
 * on (P100 Part A) now that the 30-day product table and the product list have pinned the item rows.
 */
export const ITEM_READERS_ACTIVE = true;

/** The four `/api/mydata` datasets the page's own responses feed (passive capture + daily sync). */
export type MydataDataset =
  | "traffic_overview"
  | "item_by_source"
  | "item_performance"
  | "shop_traffic"
  | "product_overview"
  /** F4.7: Phân tích bán hàng › Khuyến mãi, per programme type and day (mydata, like traffic_overview). */
  | "promotion_daily"
  /** F6.4: Kênh Marketing › Flash Sale, one day (mydata). Posted as promotion_daily rows (promo_type "Flash Sale"). */
  | "flash_sale";
export const DATASETS: readonly MydataDataset[] = [
  "traffic_overview",
  "item_by_source",
  "item_performance",
  "shop_traffic",
  // F4.8 (Connector 0.3.29): the shop's product funnel by day (Sản phẩm › Tổng quan).
  "product_overview",
  "promotion_daily",
  "flash_sale",
];

/** Datasets the page readers post (ADR-120 d.14); the gateway's names, see services/ingest. */
export type ReaderDataset =
  | "item_catalog"
  | "item_snapshot"
  | "item_traffic_sources"
  | "ads_campaign_daily"
  /** ETL-G2 (0.3.46, Q198): one GMT+7 hour of a finished ads day, whole shop (the day's time graph summed). */
  | "ads_hourly"
  | "ads_campaign_settings"
  | "ads_campaign_detail"
  | "voucher_settings"
  /** 0.3.35 (batch-1124-a C4): the shop's combos with their tiers (Combo Khuyến Mãi read-back). */
  | "combo_settings"
  | "shop_health_daily"
  | "market_search"
  | "shop_overview"
  | "product_period"
  | "ads_campaign_period"
  /** batch 7 (7-B, Connector 0.3.39): DVHT Shop+ keywords (settings + per-keyword report). */
  | "ads_keyword_period"
  /** R0 (0.3.43, D468): one DVHT Shop+ keyword x one finished day (the daily report call per day). */
  | "ads_keyword_daily"
  /** R0 (0.3.43, D468): a DVHT Shop+ keyword's bid, match type and state as the page showed them (a snapshot). */
  | "ads_keyword_settings"
  /** R0 (0.3.43, D468): one SKU (a models[] entry of the product performance answer) x one finished day. */
  | "sku_performance"
  | "order_lines"
  | "order_income"
  /** batch-1204 T2: per-order status from the returns list (held until the gateway accepts it). */
  | "order_returns"
  /** 0.3.29 (F4.7): Kênh Marketing › Khuyến mãi của Shop (Chương trình của Shop). */
  /** F4.7: the programme snapshot, derived from the promotion_daily answers (terms only). */
  | "promotions"
  /** batch 8 (0.3.40, A7): the performance list per programme and day (raw promotion_type id). */
  | "promotion_programme_daily"
  /** batch 8 (0.3.40, A7): Flash Sale per slot (the overview list, placed orders). */
  | "flash_sale_slot_daily"
  /** batch 8 (0.3.40, A7): Flash Sale per product and model of a slot (product ranking, placed orders). */
  | "flash_sale_product_daily"
  /** batch 8 (0.3.40, A7): Voucher per voucher and day (performance list; the DVHT smart voucher kept apart by Juli). */
  | "voucher_daily"
  | "affiliate_order_lines"
  | "affiliate_partner_period"
  | "affiliate_shop_period"
  | "affiliate_product_period"
  | "affiliate_shop_campaigns"
  | "affiliate_commission_period"
  | "affiliate_content_period"
  | "affiliate_bill_period";
export type Dataset = MydataDataset | ReaderDataset;

// -- page readers + tab-opening scheduler (ADR-120 d.14) -----------------------------------
//
// Each reader reads one Seller Centre report page's own endpoints (read-only; the seller's
// own session) and posts mapped rows. Like ITEM_READERS_ACTIVE, a reader is a feature flag
// here, and it runs for the shop of the paired token: `readerActive(id, shopId)`.

export type ReaderId =
  | "products"
  | "item_traffic"
  | "ads"
  | "ads_detail"
  | "vouchers"
  /** 0.3.35: the Combo Khuyến Mãi list, read only when Juli asks for a read-back (not daily). */
  | "combos"
  | "health"
  | "shop_totals"
  | "product_period"
  | "ads_products"
  | "orders"
  | "order_income"
  /** batch-1204 T2: Trả hàng / Hoàn tiền / Hủy list (read-only, the page's own answer). */
  | "returns"
  /** Connector 0.3.19: Phân Tích Bán Hàng › Truy cập read in the scheduler's own tab (no open tab needed). */
  | "traffic"
  /** 0.3.38 (contract 3.3): the item lists (item_performance, item_by_source) read in the scheduler's own /datacenter tab, no seller tab needed. Planned before item_traffic (READER_IDS). */
  | "item_lists"
  /**
   * R0 (0.3.43, D468): the SKU rows of the product performance answer. Read by the item_lists job (the same
   * answers), never a job of its own: it is in READER_DATASETS for the backend's reader map, not in READER_IDS.
   */
  | "sku_performance"
  /** R0 (0.3.43, D468): DVHT Shop+ keywords per finished day, and their settings (the Shop+ detail page). */
  | "ads_keywords"
  | AffiliateReaderId;
/** The affiliate ("Tăng Đơn Cùng KOL") pages, one reader per page (Connector 0.3.6, every paired shop in 0.3.7). */
export type AffiliateReaderId =
  | "affiliate"
  | "affiliate_kols"
  | "affiliate_dashboard"
  | "affiliate_products"
  | "affiliate_campaigns"
  | "affiliate_commissions"
  | "affiliate_content"
  | "affiliate_bills";
export const AFFILIATE_READER_IDS: readonly AffiliateReaderId[] = [
  "affiliate",
  // 0.3.29 (F4.6): the shop's own daily numbers first: they tell whether an empty KOL / product / campaign period is real.
  "affiliate_dashboard",
  "affiliate_kols",
  "affiliate_products",
  "affiliate_campaigns",
  "affiliate_commissions",
  "affiliate_content",
  "affiliate_bills",
];
/**
 * The run order. 0.3.22: the order list and the per-order income run right after the product list,
 * before every /datacenter (Phân tích bán hàng) page: a password re-confirmation there blocks only
 * those pages, and before 0.3.22 it ended the run before orders ever ran. item_traffic stays last:
 * it runs on the ids the product list just read.
 */
export const READER_IDS: readonly ReaderId[] = [
  "products",
  // Connector 0.3.11 (P97 T1): order lines, then the per-order income of the orders just read.
  "orders",
  "order_income",
  // batch-1204 T2: the returns list, right after the order readers (same Seller Centre portal section).
  "returns",
  "vouchers",
  "ads",
  // Connector 0.3.7: right after the list, on the ongoing campaigns the list just named.
  "ads_detail",
  // R0 (0.3.43): the Shop+ campaigns' keywords per day, right after the per-campaign edit pages.
  "ads_keywords",
  // Connector 0.3.12 (P97 T3): per-product ads of the group campaigns, right after their edit pages.
  "ads_products",
  "health",
  // /datacenter from here (one page at a time like every reader; the shared request budget caps all).
  // Connector 0.3.11 (P97 T1): shop totals.
  "shop_totals",
  // Connector 0.3.19: the shop's traffic overview (traffic_overview, shop_traffic), in the
  // scheduler's own background tab, so the seller no longer has to keep Truy cập open.
  "traffic",
  // Connector 0.3.12 (P97 T3, recorded 2026-11-09): the 30-day product table, once a day.
  "product_period",
  ...AFFILIATE_READER_IDS,
  // 0.3.38 (contract 3.3): the item lists, right before item_traffic (no seller tab needed)
  "item_lists",
  "item_traffic",
];

/** Master flag per reader (a build-time switch). */
export const READERS_ACTIVE: Record<ReaderId, boolean> = {
  products: true,
  item_traffic: true,
  ads: true,
  ads_detail: true,
  vouchers: true,
  combos: true,
  health: true,
  shop_totals: true,
  product_period: true,
  ads_products: true,
  orders: true,
  order_income: true,
  returns: true,
  traffic: true,
  item_lists: true,
  sku_performance: true,
  ads_keywords: true,
  affiliate: true,
  affiliate_kols: true,
  affiliate_dashboard: true,
  affiliate_products: true,
  affiliate_campaigns: true,
  affiliate_commissions: true,
  affiliate_content: true,
  affiliate_bills: true,
};

/** batch-1204 T2: SAFETY STOP of the returns paging inside the date window (40 rows a page; reaching it is reported). */
export const RETURNS_MAX_PAGES = 10;
/** The returns window when the job names none (the scheduler passes the orders' window). */
export const RETURNS_DEFAULT_DAYS = 30;

/** The scheduler that OPENS the report pages itself (a background tab per page, once a day). */
export const SCHEDULER_ACTIVE = true;

/**
 * T11 (2026-11-15): the shop comes only from the pairing token. There is no shop list in the
 * Connector: the readers and the scheduler run for the paired shop (`shopId` = the token's
 * `shop_id`), Juli's server decides what it accepts and serves (it never issues a code for the
 * reviewer sample shop, and its flags gate the fill and the market search per shop).
 */
export function readerActive(id: ReaderId, shopId: string | undefined): boolean {
  return READERS_ACTIVE[id] && !!shopId;
}

export function schedulerActive(shopId: string | undefined): boolean {
  return SCHEDULER_ACTIVE && !!shopId;
}

/** The datasets each reader produces. */
export const READER_DATASETS: Record<ReaderId, readonly Dataset[]> = {
  products: ["item_catalog", "item_snapshot"],
  item_traffic: ["item_traffic_sources"],
  vouchers: ["voucher_settings"],
  combos: ["combo_settings"],
  ads: ["ads_campaign_daily", "ads_campaign_settings", "ads_hourly"],
  ads_detail: ["ads_campaign_detail"],
  health: ["shop_health_daily"],
  shop_totals: ["shop_overview"],
  product_period: ["product_period"],
  ads_products: ["ads_campaign_period"],
  orders: ["order_lines"],
  order_income: ["order_income"],
  returns: ["order_returns"],
  traffic: ["traffic_overview", "shop_traffic", "product_overview", "promotion_daily", "flash_sale"],
  item_lists: ["item_performance", "item_by_source"],
  sku_performance: ["sku_performance"],
  ads_keywords: ["ads_keyword_daily", "ads_keyword_settings"],
  affiliate: ["affiliate_order_lines"],
  affiliate_kols: ["affiliate_partner_period"],
  affiliate_dashboard: ["affiliate_shop_period"],
  affiliate_products: ["affiliate_product_period"],
  affiliate_campaigns: ["affiliate_shop_campaigns"],
  affiliate_commissions: ["affiliate_commission_period"],
  affiliate_content: ["affiliate_content_period"],
  affiliate_bills: ["affiliate_bill_period"],
};

/**
 * Datasets the gateway does not accept yet: the readers still map them, but nothing is posted
 * and a page that only feeds held datasets is not opened. Empty since the backend registered
 * item_snapshot and shop_health_daily (migration 112); add a name here to hold a dataset back.
 */
export const HELD_DATASETS: ReadonlySet<ReaderDataset> = new Set<ReaderDataset>();

/** The scheduler's pace: one page (tab) at a time, a gap between pages, a cap on waiting. */
export const READER_RUN_PERIOD_MINUTES = 24 * 60;
export const READER_RUN_START_MIN_MINUTES = 20;
export const READER_RUN_START_JITTER_MINUTES = 100;
export const READER_WATCHDOG_ALARM_MINUTES = 1;
export const READER_PAGE_GAP_MS = 20_000;
export const READER_PAGE_GAP_JITTER_MS = 25_000;
/** A page that has not answered after this long is closed and counted as a timeout. */
export const READER_JOB_TIMEOUT_MS = 4 * 60_000;
/**
 * 0.3.20: the ads page (Quảng Cáo Shopee) reads its catch-up days AND up to ten history days, and
 * timed out at the general cap ("Trang tải quá lâu", nothing posted): twice the cap, and one reload
 * in the same run (without the history days) before the job gives up.
 */
export const ADS_JOB_TIMEOUT_MS = 2 * READER_JOB_TIMEOUT_MS;
/** A tab that has not reported its content script ready after this long is inspected. */
export const READER_LOAD_GRACE_MS = 25_000;
/** How long the page hook waits for the page's own first call (session, request template). */
export const READER_TEMPLATE_WAIT_MS = 40_000;
export const READER_POLL_MS = 500;
/**
 * R0-password-modal-wait (Q169, owner 2026-12-17): on Seller Centre's password re-check modal a
 * reader waits this long (looking only: never typed into or clicked) for the seller to confirm in
 * the open tab, then reads on in the same run; the scheduler adds it to the page's timeout.
 * 0.3.57 (GAP-password-recheck-per-page, S1 D684): 10 minutes, with the reader's tab brought to
 * the front of its window; Shopee asks again in each newly opened tab, so the seller must confirm there.
 */
export const PASSWORD_MODAL_WAIT_MS = 10 * 60_000;
/** Cool-downs after a stop: a CAPTCHA is left alone for days; a login wall is retried sooner. */
export const READER_BLOCK_CAPTCHA_MS = 72 * 3_600_000;
export const READER_BLOCK_LOGIN_MS = 6 * 3_600_000;
/** 0.3.28 (F5.3): Shopee's traffic-check page pauses readers, fills and read-backs together this long. */
export const READER_BLOCK_TRAFFIC_MS = 6 * 3_600_000;

// -- request budget and rate-limit stop (P97 T1, owner concern: no bot detection on the sub-account) --
// DAILY_REQUEST_BUDGET, TODAY_REQUEST_RESERVE and READER_PAGE_LOAD_COST
// (the one shared daily request budget) live in core/config.ts.
/**
 * Order list (0.3.19: by date, not a fixed 5 pages): pages are read until the oldest order on a page
 * was placed before the job's `sinceDay`, at least ORDER_LIST_MIN_PAGES (the 0.3.18 depth, in case
 * the list is not sorted by date) and at most ORDER_LIST_MAX_PAGES_PER_RUN (a safety cap; the daily
 * budget still applies). Each page = an index call + a card call.
 */
export const ORDER_LIST_MIN_PAGES = 5;
export const ORDER_LIST_MAX_PAGES_PER_RUN = 40;
/** The first run reads back this many days; later runs from the last complete read minus the overlap
 *  (orders change status for days), never more than ORDER_CATCHUP_MAX_DAYS back. */
export const ORDER_CATCHUP_FIRST_DAYS = 14;
export const ORDER_CATCHUP_OVERLAP_DAYS = 3;
export const ORDER_CATCHUP_MAX_DAYS = 30;
/**
 * batch-1124-a S1 (owner decision #48): the server's `order_lines_backfill` hole set names the order
 * days read by a Connector older than the server's ORDER_DISCOUNTS_VERSION (0.3.36 since batch-1124-b CONN:
 * combo SKUs and combo discount from the order page). The orders job
 * reads back to the oldest of them it can afford from the backfill's part of the budget, at about
 * this many requests per day of orders (a list page per ~40 orders, one get_one_order per order);
 * the rest waits for a later day.
 */
export const ORDER_LINES_BACKFILL = "order_lines_backfill";
export const ORDER_BACKFILL_DAY_COST = 15;
/**
 * D617 (0.3.53): the server's `order_lines_oneshot` hole set (services/ingest/oneshot_days.py, Connector >= 0.3.53)
 * names order days the owner registered for one more read, older than the 30-day window. The orders job reads back
 * to them like ORDER_LINES_BACKFILL days, past ORDER_CATCHUP_MAX_DAYS but never past ORDER_ONESHOT_MAX_DAYS (the
 * server's MAX_AGE_DAYS); the server clears a day once a post covers it, so it is read once.
 */
export const ORDER_LINES_ONESHOT = "order_lines_oneshot";
export const ORDER_ONESHOT_MAX_DAYS = 90;
/**
 * 7b (owner #101, amended by D6 / #278, contract 5): the server's `order_income_unsettled` hole set
 * names the order days that hold completed orders with no payment read yet, and `unsettled_orders`
 * their keyed refs, listed only when due (pauses of 1, 2, 4, 7 days, then every 7 days, until the
 * order is settled or leaves the 30-day window). The day list only tells the orders job how far back
 * to read the order list to find the named refs (like ORDER_LINES_BACKFILL); it never queues an
 * order that was not named. Named orders are queued for their order page (income) regardless of when
 * they completed: at most this many a run (K), oldest first; the queue's own daily cap
 * (ORDER_INCOME_MAX_PER_DAY) still applies. An order queued only because it was named leaves the
 * queue on the first daily answer that does not name it (0.3.38).
 */
export const ORDER_INCOME_UNSETTLED = "order_income_unsettled";
/**
 * B10-empty-completed-at-x (Q172, 0.3.45): the server's `order_lines_completion` day list names the
 * order days holding a delivered order stored with no completion time (placed over 7 days ago). Like
 * ORDER_INCOME_UNSETTLED it only tells the orders job how far back to read the order list (the list
 * answer carries complete_time once Shopee completes the order); it never widens the income queue.
 */
export const ORDER_LINES_COMPLETION = "order_lines_completion";
export const UNSETTLED_MAX_PER_RUN = 40;
/**
 * batch-1220-w3 ETL-G2 gap 8: at most this many in-transit orders join the order page queue per orders
 * run, for their buyer block only ("Mã giảm giá của Shop" before settlement). Each is read once, after
 * every income / SKU read of the day (inside ORDER_INCOME_MAX_PER_DAY and the daily request budget).
 */
export const BUYER_VOUCHER_MAX_PER_RUN = 20;
/** 40 pages x (20-45 s gap + 2 calls) can take ~30 min: the orders job has its own timeout. */
export const ORDERS_JOB_TIMEOUT_MS = 45 * 60_000;
/** Extra wait before an order-list page after the first (ms, plus jitter): 20-45 s like page gaps. */
export const ORDER_LIST_PAGE_GAP_MS = 20_000;
/** 0.3.20: at most this many orders are read one by one (get_one_order) in one run (a safety cap). */
export const ORDER_DETAIL_MAX_PER_RUN = 300;
export const ORDER_LIST_PAGE_GAP_JITTER_MS = 25_000;
/** Per-order income: only orders completed since the last run, oldest first, at most this many a day. */
export const ORDER_INCOME_MAX_PER_DAY = 100;
/** On the first run only orders completed in the last this-many days are queued (never a sweep). */
export const ORDER_INCOME_FIRST_RUN_DAYS = 3;
/** Completed orders waiting for their income read are kept at most this long / this many. */
export const ORDER_INCOME_QUEUE_MAX = 600;
/** 0.3.29 (F4.9): 30 days (was 14): an income page that could not be read for two weeks lost its orders. */
export const ORDER_INCOME_QUEUE_DAYS = 30;
/** 0.3.26: an order whose income read failed on this many days is dropped from the queue. */
export const ORDER_INCOME_MAX_FAILED_DAYS = 3;
/** Shop totals: the 30 days after pairing, then the last 7 each day (placed / paid settle late). */
export const SHOP_TOTALS_BACKFILL_DAYS = 30;
export const SHOP_TOTALS_REFRESH_DAYS = 7;
/** Rate limit / 403 / CAPTCHA stops ALL readers for the shop for this long (the CAPTCHA cool-down). */
export const READER_BLOCK_RATE_MS = READER_BLOCK_CAPTCHA_MS;

/**
 * Product table (Hiệu quả của sản phẩm, recorded 2026-11-09): the last 30 finished days, ordered by
 * confirmed sales, 10 a page, at most this many pages a run. One answer holds placed, paid and
 * confirmed values per item, so one read posts both order types Tổng quan and Quảng cáo need.
 */
export const PRODUCT_PERIOD_DAYS = 30;
export const PRODUCT_PERIOD_PAGE_SIZE = 10;
/** 0.3.19: every row (until the answer's own total / a short page); this is only a safety cap. */
export const PRODUCT_PERIOD_MAX_PAGES = 100;
/** Group-campaign pages whose per-product table is read (the page opened + the others replayed). */
export const ADS_PRODUCTS_MAX_CAMPAIGNS = 10;

/** Shop traffic (0.3.19): yesterday plus up to this many earlier finished days not read yet. */
export const TRAFFIC_OVERVIEW_CATCHUP_DAYS = 3;

/**
 * Stock (0.3.19, P100 stock alert): every day at 06:30 GMT+7 a run of ONLY the product list
 * (item_snapshot carries each variation's stock), on its own alarm; when Chrome was closed at that
 * time it runs at the next start. It may use the whole daily budget (not only the readers' part).
 */
export const STOCK_READ_HOUR_GMT7 = 6;
export const STOCK_READ_MINUTE = 30;
export const STOCK_MAX_ATTEMPTS_PER_DAY = 2;
/**
 * 0.3.38 (contract 3.2): the window, in days, of each per-day dataset: 60 only where Shopee was
 * shown to answer past 30 days (captures P1-P3b, probe 2026-12-01); every other dataset keeps 30.
 * The server's read-days answer (`windows`, contract >= 2) overrides these; they apply when it is
 * missing. Nothing reads them below 0.3.38 behaviour: CATCHUP_WINDOW_DAYS stays 30.
 */
export const DEFAULT_WINDOW_DAYS = 30;
export const EXTENDED_WINDOW_DAYS = 60;
export const DATASET_WINDOW_DAYS: Readonly<Record<string, number>> = {
  item_traffic_sources: 60,
  item_by_source: 60,
  affiliate_shop_period: 60,
  affiliate_product_period: 60,
  affiliate_content_period: 60,
  affiliate_partner_period: 60,
  affiliate_commission_period: 60,
  ads_campaign_daily: 60,
};
/** Catch-up turn (contract 8): each reader's job gets as many of its oldest days as fit this many requests (min 1 day). */
export const CATCHUP_TURN_CAP = 60;
/** Affiliate replay of old days: at most this many per page per catch-up turn (a CAPTCHA came after 12-15 quick replays). */
export const AFFILIATE_DAYS_PER_TURN = 3;
/** Answer pages of one replayed affiliate day (page size 20): a longer list ends the day incomplete. */
export const AFFILIATE_REPLAY_MAX_PAGES = 5;
/** Requests held back until the second pass starts (13:35 GMT+7): the affiliate_content page and its catch-up. */
export const SECOND_PASS_RESERVE = 40;
/**
 * Request lanes of the daily budget (contract 8), counted INCLUDING the READER_PAGE_LOAD_COST
 * charged per opened tab. The fill reserve (FILL_REQUEST_RESERVE, core) is never touched by a reader.
 * Estimates, not measured: the run report's `req_*` tunes them.
 */
export const STOCK_LANE_DEFAULT_REQUESTS = 20;
export const STOCK_LANE_MAX_REQUESTS = 50;
/**
 * Fresh lane (yesterday + snapshots): per-reader cap. The affiliate readers share FRESH_LANE_AFFILIATE_CAP together.
 * 0.3.42 (R2-3, D417 c): re-balanced from the run reports' `req_*` and `waiting_budget` outcomes: item_traffic and the
 * affiliate readers were the lanes held back by their cap, orders and order_income never reached theirs. The fresh
 * total (the caps plus the affiliate cap) is unchanged at 515 (test/b9-t2-round2.test.ts pins it).
 */
export const FRESH_LANE_CAPS: Readonly<Partial<Record<ReaderId, number>>> = {
  products: 20,
  orders: 40,
  order_income: 85,
  returns: 10,
  vouchers: 15,
  ads: 25,
  ads_detail: 30,
  ads_products: 15,
  health: 10,
  shop_totals: 15,
  traffic: 30,
  item_lists: 30,
  product_period: 20,
  item_traffic: 70,
};
export const FRESH_LANE_AFFILIATE_CAP = 100;
/** The page-load charge of one catch-up job (the core's READER_PAGE_LOAD_COST, repeated here so the plan is pure). */
export const READER_PAGE_LOAD_COST_CATCHUP_TAB = 10;
/**
 * Standby takeover (contract 2.4): the standby asks again at this GMT+7 minute of the day (09:30). The backend hands the day
 * over sooner when the primary has been silent for 3 h (D401 / Q110: read_day_claims.PRIMARY_HANDOFF, read_lease.READ_LEASE_SILENT);
 * 48 h of silence stays the fallback. The Connector only obeys the role and `skip_reads` it is given.
 */
export const STANDBY_TAKEOVER_MINUTE_GMT7 = 9 * 60 + 30;
/** Main pass (contract 9): not before 06:35 GMT+7 plus 0-25 minutes of jitter. */
export const MAIN_PASS_MINUTE_GMT7 = 6 * 60 + 35;
export const MAIN_PASS_JITTER_MINUTES = 25;
/**
 * 0.3.42 (R2-2, D417 b): the evening pass, 20:35 GMT+7 plus 0-25 minutes of jitter: the catch-up and history lanes
 * the main pass no longer reads (the main pass keeps today's fresh pages only). Seven hours after the 13:35 second
 * pass, while a shop's computer is usually still on, and late enough that a run at its 3 h limit (latest start 21:00)
 * still ends inside the GMT+7 day whose budget it spends.
 */
export const EVENING_PASS_MINUTE_GMT7 = 20 * 60 + 35;
export const EVENING_PASS_JITTER_MINUTES = 25;
/** Outcome keys of one run report (contract 6.2): 40 with a v1 backend, 96 with contract >= 2. */
export const LANE_NAMES = ["fresh", "catchup", "history", "stock", "second"] as const;
/** A tick that found the backfill busy tries again after this long (a one-off alarm). */
export const READER_KICK_RETRY_MINUTES = 5;
/**
 * batch 8 (0.3.40, A5): no page read and posted for this long while the computer is paired, active and
 * not a standby means the run loop is stuck (a run left without its watchdog, a lost alarm): the scheduler
 * drops the stuck run, re-arms today's pass and tells Juli (`scheduler: blocked:stalled`, shown in Ops).
 * 26 h = one daily cycle (24 h) plus the main pass window (06:35 GMT+7 + up to 25 min) and margin, so a
 * day whose pass simply ran late never counts as a stall.
 */
export const READER_STALL_MS = 26 * 3_600_000;
/** 0.3.55: a run in progress tells Juli after a job at most this often (the server takes 30 ticks an hour per shop). */
export const READER_PROGRESS_TICK_MS = 10 * 60_000;
/**
 * batch 8 (G6): heartbeats closer than this form one unbroken chain (the poll is every 3 min; Chrome
 * may delay alarms). A longer gap means the computer was off or asleep: the stall clock starts again.
 */
export const READER_BEAT_GAP_MS = 30 * 60_000;
/** After pairing / a service-worker start that finds today's run not done: start after this long. */
export const READER_KICK_DELAY_MINUTES = 1;
/** 0.3.25: pages blocked by a login / password wall are read again this long after a data call proves the session. */
export const READER_REREAD_DELAY_MINUTES = 2;
/** 0.3.25: at most this many re-read starts a day (a dialog that keeps coming back cannot loop). */
export const READER_REREAD_MAX_PER_DAY = 3;
/** 0.3.31: a page that ends without posting waits until tomorrow after this many failed runs a day. */
export const READER_FAIL_ATTEMPTS_PER_DAY = 2;
/**
 * 0.3.54 (D706 (5)): a shop_overview hole day whose key-metrics answer came back with GMV but no day points (a soft
 * no-post) is asked at most this many times a GMT+7 day; past it, the day waits for tomorrow's handout.
 */
export const SHOP_TOTALS_SOFT_DRIFT_TRIES_PER_DAY = 2;
/**
 * 0.3.39 (D379): a page whose tab did not open (Chrome had no window, or was closing) is opened again in
 * the same run after these waits (ms); only after the last one does it end "open_failed". A tab that
 * did not open is not a failed read of the page (it does not count toward READER_FAIL_ATTEMPTS_PER_DAY).
 */
/**
 * 0.3.39 (D379): an affiliate period page that answers "empty" while the programme showed data is
 * "waiting_data" (read again, not failed) for days of the last this-many finished days; an older day's
 * empty is accepted. The backend holds the same lag (read_days.AFFILIATE_EMPTY_SETTLED, 3 days after the day).
 */
export const AFFILIATE_EMPTY_SETTLED_DAYS = 2;
export const OPEN_RETRY_DELAYS_MS: readonly number[] = [2 * 60_000, 10 * 60_000, 30 * 60_000];

/**
 * 0.3.29 (F4.2, contract C2): the backend's hole list names, per dataset, the days of the last
 * CATCHUP_WINDOW_DAYS with no accepted row. A run reads at most this many hole days per page (after
 * yesterday's reads, oldest first), and only while the backfill's part of the budget has room; a
 * day's cost is the requests it takes (item traffic: one per product).
 */
export const CATCHUP_WINDOW_DAYS = 30;
export const CATCHUP_DAYS_PER_JOB: Partial<Record<string, number>> = { traffic: 5, ads: 5, item_traffic: 2, shop_totals: 30, ads_products: 10 };
export const CATCHUP_DAY_COST: Partial<Record<string, number>> = { traffic: 10, ads: 3, item_traffic: 40, shop_totals: 1, ads_products: 6 };
/** Mydata datasets (daily sync / backfill) a hole is closed through the per-day backfill plan. */
export const CATCHUP_BACKFILL_DATASETS: readonly string[] = ["item_performance", "item_by_source", "product_overview", "promotion_daily", "flash_sale"];

/** 0.3.29 (F4.6): pages that capture the page's own request: a miss opens the page once more, in the same run. */
export const READER_RELOAD_ONCE: readonly ReaderId[] = [
  "affiliate_kols",
  "affiliate_dashboard",
  "affiliate_products",
  "affiliate_campaigns",
  "affiliate_commissions",
  "affiliate_content",
  "affiliate_bills",
  "order_income",
];
/** 0.3.29 (F4.6): the captured-only affiliate / promotion pages answer within about 90 s; the first open gets this long. */
export const READER_CAPTURE_JOB_TIMEOUT_MS = 2 * 60_000;

/** Ads: yesterday plus up to this many earlier finished days not read yet (one day per call). */
export const ADS_CATCHUP_DAYS = 3;
/**
 * Ads history (0.3.19, owner 2026-11-14: no more Shopee ad report files): once per shop the same
 * per-day list read goes back over the last ADS_HISTORY_DAYS finished days, newest first, a few days
 * per daily run, inside the backfill's part of the budget (what is left above TODAY_REQUEST_RESERVE),
 * resumable. The first day Shopee refuses ends it there (its earliest readable day is recorded).
 */
export const ADS_HISTORY_DAYS = 90;
export const ADS_HISTORY_DAYS_PER_RUN = 10;
/** Requests one history day is planned at (list page(s) + the ROAS graph). */
export const ADS_HISTORY_DAY_COST = 3;
export const ADS_MAX_ROWS_PER_DAY = 300;
export const ADS_PAGE_LIMIT_DEFAULT = 20;
/**
 * batch 7 (7-B, D366/D367; Chrome capture 2026-12-08, request bodies + field names): the ads list
 * (`homepage/query`) is read per ads type. The page's own query is the product one; each of these
 * `filter_list[].campaign_type` values is read too, for the same day, so every ads type adds up in
 * ads spend and stays split per type and campaign: DVHT Shop+ (`shop_homepage`, entries
 * `shop_manual`), DVHT Livestream (`live_stream_homepage`, entries `live_stream`), and the
 * automatic shop-level campaign (`product_gms`). A type Shopee refuses is skipped, never a job error.
 */
export const ADS_EXTRA_SURFACES = ["shop_homepage", "live_stream_homepage", "product_gms"] as const;
export type AdsSurface = (typeof ADS_EXTRA_SURFACES)[number];
/** The list filter as the page sends it (capture 2026-12-08), when the page's own query has none. */
export const ADS_SURFACE_FILTER_DEFAULT = { state: "all", search_term: "", is_valid_rebate_only: false } as const;
/** DVHT Shop+ keywords (B3): the report window (finished GMT+7 days) and a cap on campaigns per run. */
export const ADS_SHOP_KEYWORD_DAYS = 30;
export const ADS_SHOP_KEYWORD_MAX_CAMPAIGNS = 5;
/** Requests a Shop+ campaign's keywords cost (settings + keyword report). */
export const ADS_SHOP_KEYWORD_COST = 2;
/** Automatic shop-level campaign per product (B1): page size as the page sends it, and a page cap. */
export const ADS_GMS_PRODUCT_LIMIT = 10;
export const ADS_GMS_PRODUCT_MAX_PAGES = 10;
/** Ads edit pages (Connector 0.3.7): at most this many ongoing / scheduled campaigns a day. */
export const ADS_DETAIL_MAX_CAMPAIGNS = 20;
/**
 * Per-product traffic sources (/datacenter/product/traffic): yesterday plus up to this many
 * earlier finished days not read yet; one request per item per day, so a job is capped.
 */
export const TRAFFIC_CATCHUP_DAYS = 3;
export const TRAFFIC_MAX_ITEMS = 300;
export const TRAFFIC_MAX_REQUESTS_PER_JOB = 600;
/** A traffic job makes hundreds of paced requests: it gets its own, longer, timeout. */
export const TRAFFIC_JOB_TIMEOUT_MS = 45 * 60_000;
/** Transient per-item errors tolerated in a row before the traffic job stops. */
export const TRAFFIC_MAX_CONSECUTIVE_ERRORS = 5;
export const PRODUCT_MAX_PAGES = 40;
export const VOUCHER_MAX_ROWS = 600;
export const VOUCHER_PAGE_LIMIT_DEFAULT = 20;
/** 0.3.35: the combo list's pages (its own call asks 10) and the combos whose detail is read. */
export const COMBO_MAX_ROWS = 200;
export const COMBO_PAGE_LIMIT_DEFAULT = 10;
/** Only upcoming / running combos are read in detail (a read-back targets a new one), newest first. */
export const COMBO_DETAIL_MAX = 15;
/**
 * Affiliate conversion report (Báo cáo chuyển đổi): the last this-many finished GMT+7 days by
 * purchase time, re-read every day (orders change status and commission for weeks). One post's
 * period may not exceed the gateway's 31 days.
 */
export const AFFILIATE_WINDOW_DAYS = 30;
/** Connector 0.3.17: once per shop, the conversion report is also read for the ~6 months before
 *  that window, in 30-day windows (Juli takes ≤ 31 days per post), so affiliate cost and
 *  performance can be compared over time. Seller Centre kept ≥ 6 months on 2026-11-13. */
export const AFFILIATE_HISTORY_WINDOWS = 6;
export const AFFILIATE_MAX_ROWS = 2_000;
export const AFFILIATE_PAGE_SIZE_DEFAULT = 20;
/**
 * The affiliate service's money unit is NOT pinned yet (recon saw shapes only). Where a number
 * has its display twin (`dis_<field>`, e.g. "₫126.360") the scale is read from the pair; where
 * it has none this divisor is assumed (VND x 100 000 like the ads service) and the plausibility
 * floor below turns a wrong guess into drift instead of a wrong number. To verify on the first
 * capture.
 */
export const AFFILIATE_MONEY_DIVISOR_FALLBACK = 100_000;
/** A non-zero affiliate amount below this (VND) after scaling is read as a wrong scale. */
export const AFFILIATE_MIN_PLAUSIBLE_VND = 100;

/** Rows per ingest post (the gateway takes 2 000 rows and ~1 MB). */
export const MAX_ROWS_PER_POST = 400;

/**
 * 0.3.34 (C-H2): the longest period one post may span, the gateway's `MAX_PERIOD_DAYS`
 * (`period_too_long` above it). Only `ads_campaign_period` is allowed more (100 days), and its
 * rows are period totals with no day of their own, so it is never split: 31 is the ceiling.
 */
export const MAX_POST_PERIOD_DAYS = 31;

/**
 * Checked on the first live run (2026-11-04): the ads service (`/api/pas`) sends money AND the
 * per-campaign ROAS target in VND x 100 000 (daily budget 8 000 000 000 = 80 000 đ; ROAS target
 * 550 000 = 5,5); product prices and vouchers arrive in VND. A reader divides by these; the
 * plausibility ceilings below still turn a wrong scale into drift instead of a wrong number.
 */
export const MONEY_DIVISOR = { products: 1, ads: 100_000, vouchers: 1 } as const;
/** The ads service's ratio scale for ROAS targets (`roi_two_target`, `roi_target_setting.value`). */
export const ADS_TARGET_DIVISOR = 100_000;
/** Shopee's "no value" placeholder in mydata metrics (e.g. paid_ads ctr / conversion). */
export const SHOPEE_NO_VALUE = -1_000_000;
export const MAX_PLAUSIBLE_PRICE_VND = 500_000_000;
export const MAX_PLAUSIBLE_AD_VND = 5_000_000_000;

// -- listing fill-in (p91 D-13, flag `fill_listing`) ----------------------------------------
//
// On a product's edit page the Connector can type an APPROVED card's text into the title and the
// first line of the description, highlight the fields and say "kiểm tra rồi bấm Lưu của Shopee".
// It NEVER clicks or submits anything (no Lưu / Cập nhật / Xác nhận / Ẩn), never navigates, and
// reads no buyer data. It runs only when ALL of these hold: this flag is on, a shop is paired, the
// address carries `#juli-fill=<card code>` (set by the Juli button "Điền bằng Connector"), and
// Juli's server (CONNECTOR_FILL_LISTING) serves the card for the token's shop. An unknown layout
// fills nothing and shows copy buttons.

export const FILL_LISTING_ACTIVE = true;

/** The product edit page: `/portal/product/<item id>` (list pages and the new-product form never match). */
export const FILL_EDIT_PATH = /^\/portal\/product\/(\d{1,20})(?:\/|$)/;

/**
 * Visible Vietnamese labels the fields are found by, as the real edit page draws them (read-only
 * recon 2026-11-04, client shop B product edit page): the required star is part of the label text and the
 * title shows a counter ("23/120"). Matching ignores the star, the colon and the counter, so
 * "*Tên sản phẩm", "Tên sản phẩm" and "Tên sản phẩm 23/120" are the same label. The title is an
 * `<input type=text>`, the description a contenteditable rich editor (one block per line).
 */
export const FILL_LABELS = {
  title: "*Tên sản phẩm",
  description_first_line: "*Mô tả sản phẩm",
} as const;

export function fillActive(shopId: string | undefined): boolean {
  return FILL_LISTING_ACTIVE && !!shopId;
}

// -- fill jobs (P97 D85.6): approved cards queued by Juli, opened and filled page by page -------
//
// The allowlist is "this token's shop" (a paired Connector): Juli serves jobs
// only for the token's own shop and only while its server flag CONNECTOR_FILL_LISTING is on (the
// kill switch). Same rules as the listing fill: the Connector types and highlights, the person
// presses Shopee's own Lưu / Xác nhận / Gửi. A job page open costs READER_PAGE_LOAD_COST against
// the shared daily request budget; a CAPTCHA / login wall / password prompt stops it. The runner
// and its constants are core's (core/jobs/fill-jobs.ts, core/config.ts); the pages are Shopee's.

/** The only Seller Centre pages a job may open (path only; a query string is allowed on vouchers). */
/** Shopee's anti-bot page ("Trang không khả dụng", /verify/traffic/error, 2026-11-18): a job that lands there stops. */
export const TRAFFIC_CHECK = "shopee_traffic_check";
export function trafficCheckUrl(url: string | undefined): boolean {
  try {
    return /\/verify\/traffic/.test(new URL(url ?? "").pathname);
  } catch {
    return false;
  }
}

export const FILL_JOB_PAGES = {
  product_edit: /^\/portal\/product\/(\d{1,20})$/,
  voucher_new: /^\/portal\/marketing\/vouchers\/new$/,
  ads_edit: /^\/portal\/marketing\/pas\/product\/(manual|manual-mpd)\/(\d{1,20})$/,
  affiliate_open: /^\/portal\/web-seller-affiliate\/open_campaign$/,
  bundle_new: /^\/portal\/marketing\/bundle\/new$/,
  /** 0.3.27: the lists a revert (voucher_end / combo_end) opens and a save lands on. */
  voucher_list: /^\/portal\/marketing\/vouchers\/list$/,
  bundle_list: /^\/portal\/marketing\/bundle\/list$/,
  /** batch-1123-a F: the create forms of Chương Trình Của Shop, Flash Sale Của Shop and Deal Sốc. */
  discount_new: /^\/portal\/marketing\/discount\/create$/,
  flash_sale_new: /^\/portal\/marketing\/shop-flash-sale\/create$/,
  deal_new: /^\/portal\/marketing\/add-on-deal\/create$/,
  /** The lists their saves land on and their undo opens (assumed: E-case for the first E2E run). */
  discount_list: /^\/portal\/marketing\/list\/discount$/,
  flash_sale_list: /^\/portal\/marketing\/shop-flash-sale\/list$/,
} as const;

// -- market search reader (P92 B-10, Connector 0.3.5) -----------------------------------------
//
// Once a week per keyword the Connector opens the PUBLIC Shopee search page for a product's 1-3
// main keywords (the list comes from Juli: GET /v1/ingest/market/keywords) in a background tab,
// keeps the page's OWN search answer (page 1, relevancy) and posts the cards to the dataset
// `market_search`. No login, no buyer data, never clicks. For the paired shop; Juli's server
// decides per shop whether it has keywords to read (`market.enabled`, else an empty list).
// The current answer's field paths and price unit are verified on the 01/12 read-only capture;
// everything marked "to verify" is not on any capture (docs/integrations/shopee/market-search-recon.md).

export const MARKET_ORIGIN = "https://shopee.vn";
/** The window.postMessage channel between the market hook and its relay (not the Seller Centre one). */
export const MARKET_CHANNEL = "juli-connector/market/v1";
/** The page's own search answer (to verify on a real capture). */
export const MARKET_SEARCH_PATH = "/api/v4/search/search_items";
/** The public search page the tab is opened on: `${MARKET_ORIGIN}${MARKET_PAGE_PATH}?keyword=...`. */
export const MARKET_PAGE_PATH = "/search";
/** The old `item_basic` answer: money as VND x 100 000, e.g. 12900000000 = 129 000 d (to verify). */
export const MARKET_PRICE_DIVISOR = 100_000;
/**
 * The current answer's money (`item_data.item_card_display_price`): VND x 100 000, verified on 15
 * cards against the screen (01/12 capture). A price that is not a whole multiple of it is not posted.
 */
export const MARKET_CARD_PRICE_DIVISOR = 100_000;
/** A page whose cards have a median price below this is read as a wrong scale -> drift. */
export const MARKET_MIN_PLAUSIBLE_VND = 100;
/** Cards kept from page 1 (Shopee shows about 60). */
export const MARKET_MAX_CARDS = 80;
/** Keywords per product and per run, and the minimum days between two reads of one keyword. */
export const MARKET_MAX_PER_PRODUCT = 3;
export const MARKET_MAX_KEYWORDS_PER_RUN = 12;
export const MARKET_MIN_DAYS_BETWEEN_READS = 6;
/** The market run's own daily alarm starts after the Seller Centre readers (minutes, plus jitter). */
export const MARKET_RUN_START_MIN_MINUTES = 150;
export const MARKET_RUN_START_JITTER_MINUTES = 120;
/**
 * 0.3.56 (t2-alarms, row iv): the market lane's own daily cap of search tabs (one run a day). Its own count,
 * never charged to the shop's Seller Centre request budget (the public search page is not Seller Centre).
 */
export const MARKET_DAILY_CAP = 12;
/** 0.3.56 (row iv): no market run starts before 08:00 GMT+7 (the readers' main pass is 06:35); minutes of the GMT+7 day. */
export const MARKET_START_MINUTE_GMT7 = 8 * 60;
/** 0.3.56: after a plan that failed or named last_collected_error, the catch-up asks again after this long (the alarm tick is not held). */
export const MARKET_RETRY_MINUTES = 30;
/**
 * 0.3.56 (t2 round 4): until today's readers are known, market waits; from 12:00 GMT+7 (minutes of the day) the stored
 * role decides anyway, so a read-days call that never answers or a fresh install still runs market once that day.
 */
export const MARKET_LATE_CUTOFF_MINUTE_GMT7 = 12 * 60;
/** 0.3.56: a local read made by an older Connector holds nothing back (its capture is re-collected server-side). */
export const MARKET_FIXED_CAPTURE_VERSION = "0.3.56";
/** A search tab with no answer after this long is closed and counted as a timeout. */
export const MARKET_JOB_TIMEOUT_MS = 90_000;
export const MARKET_SORT = "relevancy";
/** ETL-I2 (capture 23/12, owner Q242): the seller label Shopee shows as "Mall" -> shop type official. */
export const MARKET_OFFICIAL_FLAG = "OFFICIAL_SHOP";
/** The label names seen: OFFICIAL_SHOP, PREFERRED_PLUS, PREFERRED, PREMIUM. Another shape is not read. */
export const MARKET_SELLER_FLAG_PATTERN = /^[A-Z][A-Z0-9_]{0,31}$/;
/** The brand's display name is cut to this many characters (the ingest row's limit). */
export const MARKET_BRAND_MAX = 200;
/** A card's category path (global_cat.catid, root first) longer than this is not read. */
export const MARKET_CATEGORY_PATH_MAX = 8;

export function marketActive(shopId: string | undefined): boolean {
  return !!shopId;
}

// -- Seller Centre advisor reads, "Quân Sư Bán Hàng" (SCA-C1, Connector 0.3.53; spec G-1221-sc-advisor v1 §6) --------
//
// Two GET reads in the seller's logged-in Seller Centre session, from Phân tích bán hàng (mydata answers there only):
// Top Từ Khóa (one call, the reply carries the shop's L1 categories) and Sản Phẩm Cạnh Tranh (one call per own
// product, at most 5 matches). Every connected Shopee shop (D567); the server's switch and due list come with the market
// keyword answer (`sc_enabled`, `sc_due_items`, `sc_keywords_due`). Never clicks; trending, live board and the keyword
// similar-product call are never read (D563, D571).

/** The gateway datasets (POST /v1/ingest/shopee/<dataset>), Connector >= 0.3.53. */
export const SC_TOP_KEYWORDS_DATASET = "sc_top_keywords";
export const SC_COMPETING_DATASET = "sc_competing_products";
/** Own products read per daily run (spec Q2, owner D640 a: start at 10, tuned after SCA-L1). The server caps its list at 10 too. */
export const SC_ADVISOR_MAX_PER_RUN = 10;
/** Pause between two advisor calls: this, plus 0..SC_ADVISOR_GAP_JITTER_MS of jitter (Shopee's rate limits are unseen). */
export const SC_ADVISOR_GAP_MS = 6_000;
export const SC_ADVISOR_GAP_JITTER_MS = 6_000;
/** An own product read (stored ok / empty / refused) is not read again before this many days, whatever the list says. */
export const SC_ADVISOR_MIN_DAYS_BETWEEN_READS = 7;
/** Mydata's "not login" answer (`{"code":10000,"result":"not login"}`): the session is not usable, never a refused read. */
export const SC_NOT_LOGIN_CODE = 10000;
/** Top Từ Khóa: at most this many L1 categories and keywords per category are posted (the capture: 3 x 30). */
export const SC_MAX_CATEGORIES = 3;
export const SC_MAX_KEYWORDS_PER_CATEGORY = 30;
/** Cạnh Tranh: at most this many matches per own product are posted (the capture: <= 5, no paging). */
export const SC_MAX_MATCHES = 5;

// -- ShopeeAnalytics market reader (ETL-I4, D601; ADR-126) ----------------------------------
//
// shopeeanalytics.com is a third-party site, not Shopee. The Connector opens its PUBLIC market tool
// page for a keyword in a background tab, logged out, and keeps the page's OWN
// /api/market/index.php answer (page 1, 20 rows). Juli's servers never fetch the site. Off unless
// the seller granted the optional host AND Juli's keyword answer says `sa_enabled: true`.
// Shape: work/batch-1222-w4-market/evidence/sa-platform-capture-20261223.md (2026-12-23).

export const SA_ORIGIN = "https://www.shopeeanalytics.com";
/** The optional host permission (manifest optional_host_permissions; never host_permissions, Q234). */
export const SA_ORIGIN_PATTERN = `${SA_ORIGIN}/*`;
/** The market tool page the tab is opened on: `${SA_ORIGIN}${SA_MARKET_PAGE_PATH}?keywords=...`. */
export const SA_MARKET_PAGE_PATH = "/vn/search/market";
/** The page's own data call (one GET: q, limit=20, offset=0, sort=revenue_all). */
export const SA_MARKET_API_PATH = "/api/market/index.php";
/** The window.postMessage channel between the SA hook and its relay. */
export const SA_MARKET_CHANNEL = "juli-connector/sa-market/v1";
/** The ingest dataset of the post (phase 2 builds its server side; ADR-126 holds the contract). */
export const SA_MARKET_DATASET = "shopeeanalytics_market";
/** Rows kept from page 1 (the page asks for 20). */
export const SA_MAX_ROWS = 20;
/** Keywords per run (<= the Shopee market reader's 12); one tab each, weekly per keyword. */
export const SA_MAX_KEYWORDS_PER_RUN = 12;
/** Prices are whole VND (no x 100 000 scale): a page whose median is below this is a wrong scale. */
export const SA_MIN_PLAUSIBLE_VND = 1_000;
/** The SA run's own daily alarm starts after the Shopee market run's window (minutes, plus jitter). */
export const SA_RUN_START_MIN_MINUTES = 300;
export const SA_RUN_START_JITTER_MINUTES = 120;
/** A market tool tab with no answer after this long is closed and counted as a timeout. */
export const SA_JOB_TIMEOUT_MS = 90_000;

// -- ShopeeAnalytics keyword page (ETL-I4 keyword half, Q249, Q236; ADR-126 keyword note) ---------
//
// The keyword page's server-rendered `#keyword-summary` card is read from the DOM, logged out. Its
// own POST /api/keyword_planner/ is only watched for the wall: logged out it answers an empty
// `keywordtool`, which is "no data", never volume 0. Each page load spends one of the browser's 5
// anonymous daily lookups. Shape: work/batch-1222-w4-market-2/evidence/sa-keyword-capture-20261224.md.

/** The keyword page the tab is opened on: `${SA_ORIGIN}${SA_KEYWORD_PAGE_PATH}?keyword=...`. */
export const SA_KEYWORD_PAGE_PATH = "/vn/search/keyword";
/** The page's own planner call (POST), watched only to tell the wall from "no data". */
export const SA_KEYWORD_PLANNER_PATH = "/api/keyword_planner/";
/** The window.postMessage channel between the keyword hook and its relay. */
export const SA_KEYWORD_CHANNEL = "juli-connector/sa-keyword/v1";
/** The ingest dataset of the keyword post. */
export const SA_KEYWORD_DATASET = "shopeeanalytics_keyword";
/** Keyword pages per GMT+7 day per browser: one below the 5 anonymous lookups (Q236). */
export const SA_KEYWORD_MAX_PER_DAY = 4;
/** Related keywords kept from `ul.kw-related` (the page shows about 12). */
export const SA_KEYWORD_MAX_RELATED = 50;
/** The relay waits this long after the planner answer for the limit modal to show. */
export const SA_KEYWORD_SETTLE_MS = 2_500;
/** ...and decides from the HTML alone when no planner answer came in this long. */
export const SA_KEYWORD_WAIT_MS = 20_000;
/** The keyword run's own daily alarm starts after the SA market run's window (minutes, plus jitter). */
export const SA_KEYWORD_RUN_START_MIN_MINUTES = 420;
export const SA_KEYWORD_RUN_START_JITTER_MINUTES = 120;


/**
 * 0.3.32 (batch-1123-a C3): Phân tích Nội dung (KOL content) has day D from about 13:30 GMT+7 on
 * D+1 ("Lần cập nhật gần nhất: 13:30"). Its page is read from this minute of the GMT+7 day on; a
 * daily run that ends earlier arms its own read-back run for then.
 */
export const CONTENT_READY_MINUTE_GMT7 = 13 * 60 + 35;
/**
 * Datasets whose empty answer is still posted (0 rows), so Juli counts the day as read (0.3.32,
 * owner rule: fix every staleness gap together): the affiliate period pages that can be a real zero.
 */
export const POST_EMPTY_DATASETS: ReadonlySet<string> = new Set([
  // 0.3.38 (contract 4, R8): every per-day dataset, for a day <= 30 days old; an HTTP / code error is never a 0-row post.
  "item_performance",
  "item_by_source",
  "item_traffic_sources",
  "ads_campaign_period",
  "affiliate_shop_period",
  "affiliate_content_period",
  "affiliate_partner_period",
  "affiliate_product_period",
  "affiliate_commission_period",
]);
