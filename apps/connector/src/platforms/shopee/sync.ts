// The once-a-day active sync (pure parts): which GET calls to re-issue for
// yesterday and how far apart. The calls are the ones Seller Centre's own pages
// make; the page hook sends them from the seller's open Seller Centre tab, with
// the session params it has seen the page use, at ≤ 1 request / 2 s.

import {
  DATASETS,
  ITEM_READERS_ACTIVE,
  MAX_REQUEST_JITTER_MS,
  MIN_REQUEST_GAP_MS,
  type Dataset,
  type MydataDataset,
} from "./config";
import { ENDPOINTS } from "./endpoints";
import { L1_SOURCES } from "./map";
import { compactDate, gmt7DateStart, yesterdayRange } from "../../core/time";

const DAY = 86_400;

export interface PlannedRequest {
  dataset: MydataDataset;
  path: string;
  /** Query params (without the session params the hook adds). */
  params: Record<string, string>;
  /** Replay the page's own last call to this path instead of `params` (unknown param formats). */
  useTemplate?: boolean;
  /**
   * F4.4: one page of a paged list. The pages of one `group` are sent in order and the rest of the
   * group is skipped once a page comes back with fewer than `pageSize` rows (no more pages); with
   * `untilEmpty` (D469 D16) only once a page comes back with no row.
   */
  page?: { group: string; pageSize: number; untilEmpty?: boolean };
}

/**
 * R0.N1: `item_performance` pages up to this cap. Until 0.3.42 only 5 pages (50 products) were asked, so a larger
 * shop lost every product after the 50th. D469 D16: the pages after an EMPTY page are never sent (a short page in
 * the middle of the list does not end it), so a shop with no product costs one request; the cap is the most a day may ask.
 */
export const ITEM_PERFORMANCE_MAX_PAGES = 100;
const ITEM_PAGE_SIZE = "10";
/**
 * F4.4: `item_by_source` pages per L1 source (the page size is the UI's 10). Until 0.3.28 only page 1
 * was asked, so a source never showed more than its first 10 products. The pages after a short one
 * are not sent, so a small shop costs one request per source.
 */
export const ITEM_SOURCE_PAGES = 8;

type Range = { start_time: string; end_time: string; period: string };

/** Item pages for one range: only while the item readers are active (D31.6). */
function itemRequests(range: Range, wanted: (dataset: MydataDataset) => boolean): PlannedRequest[] {
  const plan: PlannedRequest[] = [];
  if (wanted("item_performance")) {
    for (let page = 1; page <= ITEM_PERFORMANCE_MAX_PAGES; page += 1) {
      plan.push({
        dataset: "item_performance",
        page: { group: "item_performance", pageSize: Number(ITEM_PAGE_SIZE), untilEmpty: true },
        path: ENDPOINTS.item_performance,
        params: {
          ...range,
          keyword: "",
          category_type: "shopee",
          category_id: "-1",
          page_size: ITEM_PAGE_SIZE,
          page_num: String(page),
          order_type: "confirmed",
          order_by: "confirmed_sales.desc",
        },
      });
    }
  }
  if (wanted("item_by_source")) {
    for (const source of L1_SOURCES) {
      for (let page = 1; page <= ITEM_SOURCE_PAGES; page += 1) {
        plan.push({
          dataset: "item_by_source",
          path: ENDPOINTS.item_by_source,
          params: {
            ...range,
            keyword: "",
            order_by: "",
            page_size: ITEM_PAGE_SIZE,
            page_num: String(page),
            category_type: "shopee",
            category_id: "-1",
            l1_source: source,
            order_type: "confirmed",
          },
          page: { group: `item_by_source:${source}`, pageSize: Number(ITEM_PAGE_SIZE) },
        });
      }
    }
  }
  return plan;
}

/**
 * The traffic overview on both order bases (D85.3, 0.3.11): `confirmed` for Tổng quan, cards and
 * plans, `placed` because Quảng cáo reads placed orders. Two calls, spaced like any others.
 */
export const TRAFFIC_ORDER_TYPES = ["confirmed", "placed"] as const;

function trafficOverviewRequests(range: Range): PlannedRequest[] {
  return TRAFFIC_ORDER_TYPES.map((order_type) => ({
    dataset: "traffic_overview" as const,
    path: ENDPOINTS.traffic_overview,
    params: { ...range, order_type },
  }));
}

/**
 * F4.8: Sản phẩm › Tổng quan for one day, as the page sends it (recorded 2026-11-19):
 * `period=day`, end = the next midnight, for yesterday too (the page's `real_time` is for today).
 */
function productOverviewRequest(range: Range): PlannedRequest {
  const start = Number(range.start_time);
  return {
    dataset: "product_overview",
    path: ENDPOINTS.product_overview,
    params: { start_time: String(start), end_time: String(start + DAY), period: "day" },
  };
}

/**
 * F4.7: Phân tích bán hàng › Khuyến mãi, every programme type of one day (`promotion_type=1`), on the
 * two order bases the file import has (placed, confirmed). `end_time` must be the next midnight
 * (start + 86399 is refused with code 10006), for yesterday too (recorded 2026-11-19).
 */
export const PROMOTION_ORDER_TYPES = ["placed", "confirmed"] as const;
function promotionRequests(range: Range): PlannedRequest[] {
  const start = Number(range.start_time);
  return PROMOTION_ORDER_TYPES.map((order_type) => ({
    dataset: "promotion_daily" as const,
    path: ENDPOINTS.promotion_daily,
    params: { start_time: String(start), end_time: String(start + DAY), period: "day", promotion_type: "1", order_type },
  }));
}

/**
 * F6.4: Kênh Marketing › Flash Sale key metrics of one day, placed and confirmed (recorded 2026-11-19):
 * `period=day`, end = the next midnight. A day with no flash sale answers code 40001 "no campaign": an
 * empty day (a zero row), not an error.
 */
function flashSaleRequests(range: Range): PlannedRequest[] {
  const start = Number(range.start_time);
  return PROMOTION_ORDER_TYPES.map((order_type) => ({
    dataset: "flash_sale" as const,
    path: ENDPOINTS.flash_sale,
    params: { start_time: String(start), end_time: String(start + DAY), period: "day", order_type },
  }));
}

export function buildSyncPlan(
  nowMs: number,
  stopped: ReadonlySet<Dataset>,
  itemReadersActive: boolean = ITEM_READERS_ACTIVE,
): PlannedRequest[] {
  const day = yesterdayRange(nowMs);
  const range = {
    start_time: String(day.start_time),
    end_time: String(day.end_time),
    period: "yesterday",
  };
  const plan: PlannedRequest[] = [];
  const wanted = (dataset: MydataDataset) => DATASETS.includes(dataset) && !stopped.has(dataset);

  if (wanted("traffic_overview")) {
    plan.push(...trafficOverviewRequests(range));
  }
  if (wanted("shop_traffic")) {
    // The daily sync replays the page's own "yesterday" call (kept as it works);
    // the backfill uses the recorded `period=day&dt=YYYYMMDD` shape instead.
    plan.push({ dataset: "shop_traffic", path: ENDPOINTS.shop_traffic, params: {}, useTemplate: true });
  }
  if (wanted("product_overview")) plan.push(productOverviewRequest(range));
  if (wanted("promotion_daily")) plan.push(...promotionRequests(range));
  if (wanted("flash_sale")) plan.push(...flashSaleRequests(range));
  if (itemReadersActive) plan.push(...itemRequests(range, wanted));
  return plan;
}

/** The datasets the backfill asks for (item datasets only while their readers are active). */
export function backfillDatasets(itemReadersActive: boolean = ITEM_READERS_ACTIVE): MydataDataset[] {
  return DATASETS.filter(
    (dataset) => itemReadersActive || (dataset !== "item_performance" && dataset !== "item_by_source"),
  );
}

/**
 * One backfill day's calls, in the shapes Seller Centre's own date picker sends
 * (recorded 2026-10-26): yesterday as "Hôm qua" (`period=yesterday`, end = start +
 * 86399); any older day as "Theo ngày" (`period=day`, end = start + 86400, the next
 * midnight; + 86399 is refused with code 10006); the traffic dashboard as
 * `period=day&dt=YYYYMMDD` (no page template needed). `skip`: datasets already
 * accepted for that day or stopped.
 */
export function buildBackfillDayPlan(
  date: string,
  nowMs: number,
  skip: ReadonlySet<Dataset>,
  itemReadersActive: boolean = ITEM_READERS_ACTIVE,
): PlannedRequest[] {
  const start = gmt7DateStart(date);
  const isYesterday = date === yesterdayRange(nowMs).date;
  const range: Range = isYesterday
    ? { start_time: String(start), end_time: String(start + DAY - 1), period: "yesterday" }
    : { start_time: String(start), end_time: String(start + DAY), period: "day" };
  const datasets = backfillDatasets(itemReadersActive);
  const wanted = (dataset: MydataDataset) => datasets.includes(dataset) && !skip.has(dataset);
  const plan: PlannedRequest[] = [];
  if (wanted("traffic_overview")) {
    plan.push(...trafficOverviewRequests(range));
  }
  if (wanted("shop_traffic")) {
    plan.push({
      dataset: "shop_traffic",
      path: ENDPOINTS.shop_traffic,
      params: { period: "day", dt: compactDate(date) },
    });
  }
  if (wanted("product_overview")) plan.push(productOverviewRequest(range));
  if (wanted("promotion_daily")) plan.push(...promotionRequests(range));
  if (wanted("flash_sale")) plan.push(...flashSaleRequests(range));
  if (itemReadersActive) plan.push(...itemRequests(range, wanted));
  return plan;
}

/**
 * Wait before the next Seller Centre request when the previous one went at
 * `lastSentAt` (ms; undefined = none yet): ≥ 2 s + jitter after it, across plans,
 * so a daily sync followed by backfill days never bunches up.
 */
export function waitBefore(lastSentAt: number | undefined, nowMs: number, random: () => number = Math.random): number {
  if (lastSentAt === undefined) return 0;
  const due = lastSentAt + MIN_REQUEST_GAP_MS + Math.floor(random() * MAX_REQUEST_JITTER_MS);
  return Math.max(0, due - nowMs);
}

/** Wait before request `index` (the first goes at once): ≥ 2 s apart, plus jitter. */
export function gapBefore(index: number, random: () => number = Math.random): number {
  if (index === 0) return 0;
  return MIN_REQUEST_GAP_MS + Math.floor(random() * MAX_REQUEST_JITTER_MS);
}

/** The URL the hook sends: planned params (or the page's template) + the session params. */
export function requestUrl(
  origin: string,
  request: PlannedRequest,
  session: Record<string, string>,
  template?: Record<string, string>,
): string | null {
  const params = request.useTemplate ? template : request.params;
  if (!params) return null;
  if (request.useTemplate && params.period !== "yesterday") return null;
  const query = new URLSearchParams({ ...params, ...session });
  return `${origin}${request.path}?${query.toString()}`;
}

/**
 * 0.3.55: what a sync plan's replays cost. A request that got an HTTP response is counted against the day's budget;
 * one with no response at all (the fetch threw) is `failed`, free, and drives the sync's probe / stop.
 */
export interface PlanTally {
  sent: number;
  failed: number;
}
export function tallyReplay(tally: PlanTally, responded: boolean): PlanTally {
  return responded ? { sent: tally.sent + 1, failed: tally.failed } : { sent: tally.sent, failed: tally.failed + 1 };
}
