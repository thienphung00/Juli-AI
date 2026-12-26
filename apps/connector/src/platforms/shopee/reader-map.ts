// Pure mapping: the responses of one reader job → ingest posts (ADR-120 d.14).
//
// Field names come from the 2026-11-03 recon of the client shop B Seller Centre (response SHAPES only;
// docs/integrations/shopee/seller-centre-recon-2026-11-03.md). Where the recon did not pin a
// wrapper or a unit the mapper is tolerant (it finds the list by its element shape) and the
// open points are named in the reader report. Policy, unlike the `/api/mydata` mappers:
// an UNEXPECTED field is not drift (the recon list is partial); a MISSING identity field, a
// list that cannot be found, or an implausible money scale is drift (dataset stopped, nothing
// posted). Strings the contract does not name never leave the browser.

import { ADS_TARGET_DIVISOR, MAX_PLAUSIBLE_AD_VND, MAX_PLAUSIBLE_PRICE_VND, MONEY_DIVISOR } from "./config";
import { mapAdsProducts } from "./ads-products-map";
import { mapAdsKeywordDaily, mapAdsKeywordSettings, mapShopKeywords } from "./ads-keywords-map";
import { mapFlashSaleProducts, mapFlashSaleSlots, mapVoucherPerformance } from "./promotion-map";
import { mapAffiliateJob } from "./affiliate-map";
import { flagTrafficDays, mapItemLists } from "./replay-map";
import { mapOrderIncome, mapOrderLines } from "./orders-map";
import { mapReturnList } from "./return-map";
import { mapProductPeriod } from "./product-period-map";
import { mapShopTotals } from "./totals-map";
import { type Drift, mapCapturedAll, type Mapped, type Row } from "./map";
import {
  classify,
  isSoftRefusal,
  findList,
  isAdsEntry,
  isComboEntry,
  isProduct,
  isVoucher,
  payloadOf,
  type ReaderJob,
  type ReaderResponse,
  totalOf,
  trafficBlocks,
} from "./reader";
import { gmt7Date, gmt7DateStart, lastFinishedDays } from "../../core/time";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** A finite number from a number or numeric string; undefined otherwise. */
export function num(value: unknown): number | undefined {
  if (typeof value === "number") return Number.isFinite(value) ? value : undefined;
  if (typeof value === "string" && value.trim() !== "" && value.trim() !== "-") {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : undefined;
  }
  return undefined;
}

/** A non-negative number (counts, money, ratios), else undefined. */
function nonNeg(value: unknown): number | undefined {
  const n = num(value);
  return n !== undefined && n >= 0 ? n : undefined;
}

/** A ROAS target from the ads service (sent x ADS_TARGET_DIVISOR, e.g. 550 000 = 5,5). */
function adsTarget(value: unknown): number | undefined {
  const n = nonNeg(value);
  return n === undefined ? undefined : Math.round((n / ADS_TARGET_DIVISOR) * 100) / 100;
}

function money(value: unknown, divisor: number): number | undefined {
  const n = nonNeg(value);
  return n === undefined ? undefined : Math.round((n / divisor) * 100) / 100;
}

/** Money in VND, or undefined when the scaled amount is above the ceiling (an uncapped budget). */
function cappedMoney(value: unknown, divisor: number): number | undefined {
  const n = money(value, divisor);
  return n !== undefined && n <= MAX_PLAUSIBLE_AD_VND ? n : undefined;
}

function text(value: unknown, max: number): string | undefined {
  if (typeof value !== "string") return undefined;
  const trimmed = value.trim();
  return trimmed ? trimmed.slice(0, max) : undefined;
}

/**
 * A campaign's display name on a homepage entry. Seller Centre has moved it before, so every
 * location seen or plausible is tried, the original `title` first (0.3.15).
 */
export function campaignTitle(entry: Record<string, unknown>): string | undefined {
  const campaign = isRecord(entry.campaign) ? entry.campaign : {};
  const info = isRecord(entry.campaign_info) ? entry.campaign_info : {};
  const ad = isRecord(entry.ad) ? entry.ad : {};
  for (const holder of [entry, campaign, info, ad]) {
    for (const key of ["title", "name", "campaign_name", "ad_name", "campaign_title"]) {
      const found = text(holder[key], 255);
      if (found !== undefined) return found;
    }
  }
  return undefined;
}

/** A platform enum sent as a number or a short label. */
function tag(value: unknown): number | string | undefined {
  if (typeof value === "number") return Number.isFinite(value) ? value : undefined;
  return text(value, 64);
}

function flag(value: unknown): boolean | undefined {
  if (typeof value === "boolean") return value;
  if (value === 0 || value === 1) return value === 1;
  return undefined;
}

function digits(value: unknown): string | undefined {
  if (typeof value === "number" && Number.isInteger(value) && value >= 0) return String(value);
  if (typeof value === "string" && /^\d{1,32}$/.test(value)) return value;
  return undefined;
}

/** Unix seconds (or ms) → an ISO UTC instant. */
function instant(value: unknown): string | undefined {
  const n = num(value);
  if (n === undefined || n <= 0) return undefined;
  return new Date((n > 1e12 ? n : n * 1000)).toISOString();
}

/** Unix seconds (or ms) → Seller Centre's wall clock (GMT+7), no zone suffix. */
function wallClock(value: unknown): string | undefined {
  const n = num(value);
  if (n === undefined || n <= 0) return undefined;
  const seconds = n > 1e12 ? Math.floor(n / 1000) : n;
  return new Date((seconds + 7 * 3600) * 1000).toISOString().slice(0, 19);
}

function put(row: Row, key: string, value: unknown): void {
  if (value !== undefined) row[key] = value;
}

function driftOf(unexpected: string[], missing: string[]): Drift | null {
  return unexpected.length || missing.length ? { unexpected, missing } : null;
}

/** The answers that carry data: the first non-data verdict (if any) means nothing to map. */
function dataResponses(responses: ReaderResponse[], endpoint: string): ReaderResponse[] {
  return responses.filter((r) => r.endpoint === endpoint && classify(r.status, r.body) === "ok");
}

const todayOf = (capturedAt: number) => gmt7Date(Math.floor(capturedAt / 1000));

// -- products ------------------------------------------------------------------------------

function stockFields(source: unknown): Row {
  const row: Row = {};
  if (!isRecord(source)) return row;
  put(row, "total_available_stock", nonNeg(source.total_available_stock));
  put(row, "total_seller_stock", nonNeg(source.total_seller_stock));
  put(row, "total_shopee_stock", nonNeg(source.total_shopee_stock));
  put(row, "low_stock_status", tag(source.low_stock_status));
  const advanced = source.advanced_stock;
  if (isRecord(advanced)) {
    put(row, "sellable_stock", nonNeg(advanced.sellable_stock));
    put(row, "in_transit_stock", nonNeg(advanced.in_transit_stock));
  }
  return row;
}

/** Items → active-campaign counts, from the page's own `get_campaign_info_by_item_list` answer. */
export function campaignCounts(body: unknown): Map<string, number> {
  const counts = new Map<string, number>();
  const found = findList(payloadOf(body), (o) => digits(o.item_id ?? o.id ?? o.itemid) !== undefined);
  for (const entry of found?.list ?? []) {
    const id = digits(entry.item_id ?? entry.id ?? entry.itemid);
    const nested = Object.values(entry).find((v) => Array.isArray(v));
    if (id !== undefined && Array.isArray(nested)) counts.set(id, nested.length);
  }
  return counts;
}

export interface ProductMapping {
  catalog: Mapped;
  snapshot: Mapped;
  /**
   * 0.3.x (batch-1204 T1): a campaign row of an unknown shape. Only that model's campaign fields
   * are left out; the rest of the snapshot is posted. NOT part of `snapshot.drift` (that stops the
   * whole dataset), so the caller reports it as a notice.
   */
  softDrift: Drift | null;
}

/** One ongoing campaign of a model (Seller Centre's ``promotion_detail.ongoing_campaigns[]``). */
interface OngoingCampaign {
  campaignType: number;
  start: string;
  end: string;
  price: number;
}

/**
 * The item's ongoing campaigns grouped by ``model_id``. Only ONGOING campaigns are listed by the
 * page. A row of an unknown shape (not an object, no model id, no price or window) is never guessed
 * at: its model (every model of the item when the row names none) gets NO campaign fields, and
 * the shape is reported as soft drift. The rest of the snapshot is kept.
 */
function ongoingCampaigns(
  detail: unknown,
  divisor: number,
): { byModel: Map<string, OngoingCampaign[]>; badModels: Set<string>; badItem: boolean; drift: boolean } {
  const byModel = new Map<string, OngoingCampaign[]>();
  const badModels = new Set<string>();
  let badItem = false;
  let drift = false;
  if (detail === undefined || detail === null) return { byModel, badModels, badItem, drift };
  const list = isRecord(detail) ? detail.ongoing_campaigns : undefined;
  if (list === undefined || list === null) return { byModel, badModels, badItem, drift: !isRecord(detail) };
  if (!Array.isArray(list)) return { byModel, badModels, badItem: true, drift: true };
  for (const entry of list) {
    const modelId = isRecord(entry) ? digits(entry.model_id) : undefined;
    const campaignType = isRecord(entry) ? nonNeg(entry.campaign_type) : undefined;
    const start = isRecord(entry) ? instant(entry.start_time) : undefined;
    const end = isRecord(entry) ? instant(entry.end_time) : undefined;
    const price = isRecord(entry) ? money(entry.promotion_price, divisor) : undefined;
    if (!isRecord(entry) || modelId === undefined || campaignType === undefined || start === undefined || end === undefined || price === undefined) {
      drift = true;
      if (modelId === undefined) badItem = true;
      else badModels.add(modelId);
      continue;
    }
    const rows = byModel.get(modelId) ?? [];
    rows.push({ campaignType, start, end, price });
    byModel.set(modelId, rows);
  }
  return { byModel, badModels, badItem, drift };
}

/** The snapshot fields of a model's campaigns: the lowest promotion price wins, plus a count. */
function campaignFields(campaigns: OngoingCampaign[] | undefined): Row {
  const out: Row = {};
  if (!campaigns || campaigns.length === 0) return out;
  const lowest = campaigns.reduce((a, b) => (b.price < a.price ? b : a));
  out.promo_campaign_type = lowest.campaignType;
  out.promo_start = lowest.start;
  out.promo_end = lowest.end;
  out.promo_campaign_price = lowest.price;
  out.promo_campaign_count = campaigns.length;
  return out;
}

/**
 * The item's category ids, root to leaf, as digit strings (batch-1204 T3-4). Anything that is not a
 * list of 1-8 digit ids is left out whole: absent, never an empty or partial path.
 */
function categoryPath(value: unknown): string[] | undefined {
  if (!Array.isArray(value) || value.length === 0 || value.length > 8) return undefined;
  const ids = value.map((v) => digits(v));
  return ids.every((v): v is string => v !== undefined) ? ids : undefined;
}

export function mapProductList(responses: ReaderResponse[], capturedAt: number): ProductMapping {
  const date = todayOf(capturedAt);
  const unexpected: string[] = [];
  const missing: string[] = [];
  const softUnexpected: string[] = [];
  const items = new Map<string, Record<string, unknown>>();
  for (const response of dataResponses(responses, "product_list")) {
    const found = findList(payloadOf(response.body), isProduct);
    if (!found) {
      // An empty first page is an empty shop; a first page with no list at all is drift.
      if (response.page === 1 && (totalOf(response.body) ?? 1) > 0 && !missing.includes("products")) {
        missing.push("products");
      }
      continue;
    }
    for (const item of found.list) {
      const id = digits(item.id ?? item.item_id);
      if (id === undefined) {
        if (!missing.includes("products[].id")) missing.push("products[].id");
        continue;
      }
      if (!items.has(id)) items.set(id, item);
    }
  }
  const campaigns = new Map<string, number>();
  for (const response of dataResponses(responses, "campaign_info")) {
    for (const [id, count] of campaignCounts(response.body)) campaigns.set(id, count);
  }

  const divisor = MONEY_DIVISOR.products;
  const catalogRows: Row[] = [];
  const snapshotRows: Row[] = [];
  for (const [id, item] of items) {
    const itemRow: Row = { item_id: id };
    put(itemRow, "item_name", text(item.name, 500));
    put(itemRow, "seller_sku", text(item.parent_sku, 100));
    put(itemRow, "status", tag(item.status) === undefined ? undefined : String(tag(item.status)));
    catalogRows.push(itemRow);

    const price = isRecord(item.price_detail) ? item.price_detail : {};
    const snap: Row = { item_id: id };
    put(snap, "image", text(item.cover_image, 300));
    put(snap, "create_time", instant(item.create_time));
    put(snap, "modify_time", instant(item.modify_time));
    put(snap, "price_min", money(price.price_min, divisor));
    put(snap, "price_max", money(price.price_max, divisor));
    put(snap, "selling_price_min", money(price.selling_price_min, divisor));
    put(snap, "selling_price_max", money(price.selling_price_max, divisor));
    put(snap, "has_discount", flag(price.has_discount));
    const percent = nonNeg(price.max_discount_percentage);
    put(snap, "discount_percent", percent !== undefined && percent <= 100 ? percent : undefined);
    put(snap, "max_discount", money(price.max_discount, divisor));
    Object.assign(snap, stockFields(item.stock_detail));
    const stats = isRecord(item.statistics) ? item.statistics : {};
    put(snap, "view_count", nonNeg(stats.view_count));
    put(snap, "liked_count", nonNeg(stats.liked_count));
    put(snap, "sold_count", nonNeg(stats.sold_count));
    const tags = isRecord(item.tag) ? item.tag : {};
    const promotion = isRecord(item.promotion) ? item.promotion : {};
    put(snap, "promo_has_discount", flag(tags.has_discount));
    put(snap, "promo_has_bundle_deal", flag(tags.has_bundle_deal) ?? flag(promotion.has_bundle_deal));
    put(snap, "promo_has_add_on_deal", flag(tags.has_add_on_deal));
    put(snap, "promo_has_ams_commission", flag(tags.has_ams_commission));
    put(snap, "promo_wholesale", flag(promotion.wholesale) ?? (Array.isArray(promotion.wholesale) ? promotion.wholesale.length > 0 : undefined));
    put(snap, "unlisted", flag(tags.unlist));
    put(snap, "campaign_count", campaigns.get(id));
    put(snap, "category_path", categoryPath(item.category_path));
    snapshotRows.push(snap);

    if (price.price_max !== undefined && (nonNeg(price.price_max) ?? 0) / divisor > MAX_PLAUSIBLE_PRICE_VND) {
      if (!unexpected.includes("price_detail.price_max:money_scale")) unexpected.push("price_detail.price_max:money_scale");
    }

    const models = Array.isArray(item.model_list) ? item.model_list.filter(isRecord) : [];
    const ongoing = ongoingCampaigns(item.promotion_detail, divisor);
    if (ongoing.drift && !softUnexpected.includes("promotion_detail.ongoing_campaigns")) {
      softUnexpected.push("promotion_detail.ongoing_campaigns");
    }
    for (const model of models) {
      const modelId = digits(model.id);
      if (modelId === undefined) {
        if (!missing.includes("model_list[].id")) missing.push("model_list[].id");
        continue;
      }
      const variation: Row = { item_id: id, variation_id: modelId };
      put(variation, "variation_name", text(model.name, 255));
      put(variation, "seller_sku", text(model.sku, 100));
      catalogRows.push(variation);

      const modelPrice = isRecord(model.price_detail) ? model.price_detail : {};
      const row: Row = { item_id: id, model_id: modelId };
      put(row, "image", text(model.image, 300));
      put(row, "origin_price", money(modelPrice.origin_price, divisor));
      put(row, "promotion_price", money(modelPrice.promotion_price, divisor));
      if (!ongoing.badItem && !ongoing.badModels.has(modelId)) {
        Object.assign(row, campaignFields(ongoing.byModel.get(modelId)));
      }
      Object.assign(row, stockFields(model.stock_detail));
      const modelStats = isRecord(model.statistics) ? model.statistics : {};
      put(row, "sold_count", nonNeg(modelStats.sold_count));
      put(row, "is_default", flag(model.is_default));
      if (Array.isArray(model.tier_index) && model.tier_index.every((v) => typeof v === "number")) {
        row.tier_index = model.tier_index.join(",").slice(0, 32);
      }
      snapshotRows.push(row);
    }
  }
  const drift = driftOf(unexpected, missing);
  const base = { date, orderType: null, granularity: "period" as const, drift };
  return {
    catalog: { ...base, dataset: "item_catalog", endpoint: "get_product_list", rows: drift ? [] : catalogRows },
    snapshot: { ...base, dataset: "item_snapshot", endpoint: "get_product_list", rows: drift ? [] : snapshotRows },
    softDrift: softUnexpected.length ? { unexpected: softUnexpected, missing: [] } : null,
  };
}

// -- per-product traffic sources -------------------------------------------------------------

const STATUS_NORMAL = new Set(["1", "normal", "active", "live"]);

/**
 * Item ids worth a traffic read: not unlisted, and a normal status (when none of the statuses
 * looks normal the unlisted filter alone applies, so an unknown status code reads more, not less).
 */
export function activeItemIds(responses: ReaderResponse[]): string[] {
  const unlistedOut: { id: string; normal: boolean }[] = [];
  const seen = new Set<string>();
  for (const response of dataResponses(responses, "product_list")) {
    const found = findList(payloadOf(response.body), isProduct);
    for (const item of found?.list ?? []) {
      const id = digits(item.id ?? item.item_id);
      if (id === undefined || seen.has(id)) continue;
      seen.add(id);
      const tags = isRecord(item.tag) ? item.tag : {};
      if (flag(tags.unlist) === true) continue;
      const status = tag(item.status);
      unlistedOut.push({ id, normal: status === undefined || STATUS_NORMAL.has(String(status).toLowerCase()) });
    }
  }
  const normal = unlistedOut.filter((item) => item.normal);
  return (normal.length > 0 ? normal : unlistedOut).map((item) => item.id);
}

const TRAFFIC_L1 = ["product_card", "live", "video", "affiliate"] as const;
const TRAFFIC_L2 = new Set([
  "search",
  "recommendation",
  "my_purchase",
  "shopping_cart",
  "shop",
  "promotion",
  "others",
]);
const TRAFFIC_METRICS = [
  "sales",
  "orders",
  "units",
  "buyers",
  "product_impressions",
  "unique_product_impressions",
  "product_clicks",
  "unique_product_clicks",
] as const;

/** One source row's numbers (ratios and pct_diff are dropped); undefined when it carries none. */
function trafficMetrics(source: unknown): Row | undefined {
  if (!isRecord(source)) return undefined;
  const row: Row = {};
  for (const key of TRAFFIC_METRICS) put(row, key, nonNeg(source[key]));
  return Object.keys(row).length > 0 ? row : undefined;
}

const allZero = (metrics: Row) => Object.values(metrics).every((v) => v === 0);

/** `psd_label_search` → `search` (the label as the contract names it); undefined when not a source label. */
function l2Of(source: unknown): string | undefined {
  if (typeof source !== "string") return undefined;
  const name = source.startsWith("psd_label_") ? source.slice("psd_label_".length) : source;
  return TRAFFIC_L2.has(name) ? name : undefined;
}

/**
 * traffic/details answers (one per item per day) → one `item_traffic_sources` post per day:
 * a row per (item, l1 stream, l2 source or "total"), numbers only. Level-2 labels the contract
 * does not name are skipped. All-zero rows of the live / video / affiliate streams are not sent
 * (the product-card rows always are); the answer is aggregate numbers per product, no buyer data.
 */
export function mapItemTraffic(responses: ReaderResponse[]): Mapped[] {
  const days = [
    ...new Set(responses.filter((r) => r.endpoint === "traffic_details").map((r) => r.day).filter((d): d is string => typeof d === "string")),
  ].sort();
  const posts: Mapped[] = [];
  for (const day of days) {
    const issues = { unexpected: [] as string[], missing: [] as string[] };
    const rows: Row[] = [];
    const seen = new Set<string>();
    for (const response of dataResponses(responses.filter((r) => r.day === day), "traffic_details")) {
      const itemId = digits(response.itemId);
      if (itemId === undefined || seen.has(itemId)) continue;
      seen.add(itemId);
      // The source blocks wherever the envelope keeps them (0.3.20: with or without code / result).
      const result = trafficBlocks(response.body);
      const card = result && isRecord(result.product_card) ? result.product_card : null;
      if (!card || !isRecord(card.total)) {
        if (!issues.missing.includes("result.product_card.total")) issues.missing.push("result.product_card.total");
        continue;
      }
      for (const l1 of TRAFFIC_L1) {
        const block = result?.[l1];
        if (!isRecord(block)) continue;
        const sources: [string, unknown][] = [["total", block.total]];
        if (Array.isArray(block.breakdown)) {
          for (const entry of block.breakdown) {
            const l2 = isRecord(entry) ? l2Of(entry.source) : undefined;
            if (l2 !== undefined) sources.push([l2, entry]);
          }
        }
        const done = new Set<string>();
        for (const [l2, source] of sources) {
          const metrics = trafficMetrics(source);
          if (!metrics || done.has(l2) || (l1 !== "product_card" && allZero(metrics))) continue;
          done.add(l2);
          rows.push({ date: day, item_id: itemId, l1, l2, ...metrics });
        }
      }
    }
    const drift = driftOf(issues.unexpected, issues.missing);
    posts.push({
      dataset: "item_traffic_sources",
      endpoint: "product/traffic/details",
      date: day,
      orderType: "confirmed",
      granularity: "day",
      rows: drift ? [] : rows,
      drift,
    });
  }
  return posts;
}

/** The days of an item_traffic job for which EVERY item was read (a day cut short is read again). */
export function completedTrafficDays(job: ReaderJob, responses: ReaderResponse[]): string[] {
  const ids = job.itemIds ?? [];
  return (job.days ?? []).filter((day) => {
    const ok = new Set(
      dataResponses(responses.filter((r) => r.day === day), "traffic_details").map((r) => r.itemId),
    );
    return ids.length > 0 && ids.every((id) => ok.has(id));
  });
}

// -- ads -----------------------------------------------------------------------------------

const AD_COUNTS = [
  "impression",
  "click",
  "product_impression",
  "product_click",
  "reach",
  "page_views",
  "unique_visitors",
  "checkout",
  "atc",
  "broad_order",
  "direct_order",
] as const;
const AD_RATIOS = ["ctr", "broad_roi", "broad_cir", "direct_roi", "direct_cir", "product_ctr", "avg_rank", "sov"] as const;
const AD_MONEY = ["cost", "cpc", "cpm", "broad_gmv", "direct_gmv", "voucher_amount", "voucher_sales"] as const;
const AD_REPORT_KNOWN = new Set<string>([...AD_COUNTS, ...AD_RATIOS, ...AD_MONEY]);

function adRow(day: string, entry: Record<string, unknown>, drift: { missing: string[]; unexpected: string[] }): Row | null {
  const campaign = isRecord(entry.campaign) ? entry.campaign : {};
  const id = digits(campaign.campaign_id);
  // A homepage total / summary sits in the same list with a report and no campaign id.
  // Skipping it keeps the real campaigns; an empty list of campaigns is drift below.
  if (id === undefined) return null;
  const divisor = MONEY_DIVISOR.ads;
  const row: Row = { date: day, campaign_id: id };
  put(row, "campaign_name", campaignTitle(entry));
  put(row, "ad_type", tag(entry.type));
  put(row, "ad_subtype", tag(entry.subtype));
  put(row, "state", tag(entry.state));
  // GMV Max with no cap sends a huge daily/total budget. That is not spend: drop the field.
  // A real day's cost above the ceiling is still a wrong scale and stops the dataset.
  put(row, "daily_budget", cappedMoney(campaign.daily_budget, divisor));
  put(row, "total_budget", cappedMoney(campaign.total_budget, divisor));
  put(row, "roi_two_target", adsTarget(campaign.roi_two_target));
  const report = isRecord(entry.report) ? entry.report : {};
  for (const key of AD_COUNTS) put(row, key, nonNeg(report[key]));
  for (const key of AD_RATIOS) put(row, key, nonNeg(report[key]));
  for (const key of AD_MONEY) put(row, key, cappedMoney(report[key], divisor));
  const extra: Row = {};
  for (const [key, value] of Object.entries(report)) {
    if (AD_REPORT_KNOWN.has(key) || !/^[A-Za-z0-9_.-]{1,64}$/.test(key)) continue;
    const n = nonNeg(value);
    if (n !== undefined && Object.keys(extra).length < 20) extra[key] = n;
  }
  if (Object.keys(extra).length) row.extra = extra;
  return row;
}

/** The ROAS target in force on a day: the last `roi_target_setting.value` of the day's graph. */
export function roasTarget(body: unknown): { value: number; coldStart?: boolean } | null {
  const found = findList(payloadOf(body), (o) => "roi_target_setting" in o);
  let result: { value: number; coldStart?: boolean } | null = null;
  for (const point of found?.list ?? []) {
    const setting = point.roi_target_setting;
    if (!isRecord(setting)) continue;
    const value = adsTarget(setting.value);
    if (value === undefined || value <= 0) continue;
    result = { value, coldStart: flag(setting.is_cold_start) };
  }
  return result;
}

/**
 * What the ads homepage answers for one day said about campaigns (F3, 0.3.11).
 * `withId`: entries that are real campaigns; `skipped`: entries with no `campaign.campaign_id`
 * (a GMV Max shop-level entry, a total) -- counted, never drift; `answeredZero`: Shopee answered
 * with an empty list. `complete`: the day's campaign list was seen (campaigns, only shop-level
 * entries, or zero campaigns) -- the only case in which the day may count as read.
 */
export interface AdsDayAnswer {
  withId: number;
  skipped: number;
  answeredZero: boolean;
  complete: boolean;
}

export function adsDayAnswer(responses: ReaderResponse[], day: string): AdsDayAnswer {
  // batch 7 (7-B): only the page's own (product) list decides whether the day was read; the other
  // ads types' lists (adsSurface) add rows but a type the shop does not use answers nothing.
  const homes = dataResponses(responses.filter((r) => r.day === day && r.adsSurface === undefined), "ads_homepage");
  const ids = new Set<string>();
  let skipped = 0;
  let answeredZero = false;
  for (const response of homes) {
    const found = findList(payloadOf(response.body), isAdsEntry);
    for (const entry of found?.list ?? []) {
      const campaign = isRecord(entry.campaign) ? entry.campaign : {};
      const id = digits(campaign.campaign_id);
      if (id === undefined) skipped += 1;
      else ids.add(id);
    }
    // TODO(first capture): confirm an empty answer is `entry_list: []` (or total 0) on a shop with no ads.
    if (!found && emptyListAnswer(response.body)) answeredZero = true;
  }
  return { withId: ids.size, skipped, answeredZero, complete: ids.size > 0 || skipped > 0 || answeredZero };
}

/** A data answer that holds an empty array (or states `total: 0`) where the entries would be. */
function emptyListAnswer(body: unknown): boolean {
  const payload = payloadOf(body);
  if (!isRecord(payload)) return false;
  if (Object.values(payload).some((v) => Array.isArray(v) && v.length === 0)) return true;
  return totalOf(body, payload) === 0;
}

const ADS_EXTRA_ENDPOINTS = new Set(["ads_gms_products", "ads_shop_keywords", "ads_report"]);

/**
 * batch 7 (7-B): `soft_refused:ads:<read>:http_<status>` for the first extra ads read (another ads
 * type's list, the automatic campaign's products, Shop+ keywords) Shopee refused, else undefined.
 */
export function adsExtrasNotice(responses: ReaderResponse[]): string | undefined {
  const refused = responses.find(
    (r) => (r.adsSurface !== undefined || ADS_EXTRA_ENDPOINTS.has(r.endpoint)) && isSoftRefusal(r.status, r.body),
  );
  if (!refused) return undefined;
  return `soft_refused:ads:${refused.adsSurface ?? refused.endpoint}:http_${refused.status}`;
}

export function mapAdsDaily(responses: ReaderResponse[]): Mapped[] {
  const days = [...new Set(responses.map((r) => r.day).filter((d): d is string => typeof d === "string"))].sort();
  const posts: Mapped[] = [];
  for (const day of days) {
    const issues = { unexpected: [] as string[], missing: [] as string[] };
    const rows: Row[] = [];
    const seen = new Set<string>();
    const homes = dataResponses(responses.filter((r) => r.day === day), "ads_homepage");
    for (const response of homes) {
      const found = findList(payloadOf(response.body), isAdsEntry);
      for (const entry of found?.list ?? []) {
        const row = adRow(day, entry, issues);
        if (row && !seen.has(row.campaign_id as string)) {
          seen.add(row.campaign_id as string);
          rows.push(row);
        }
      }
    }
    for (const response of dataResponses(responses.filter((r) => r.day === day), "ads_time_graph")) {
      const target = roasTarget(response.body);
      if (target) {
        const row: Row = { date: day, roi_target: target.value };
        put(row, "roi_target_cold_start", target.coldStart);
        rows.push(row);
      }
    }
    const usePaid = responses.some((r) => r.day === day && r.usePaidGmv === true);
    const drift = driftOf(issues.unexpected, issues.missing);
    posts.push({
      dataset: "ads_campaign_daily",
      endpoint: "homepage/query",
      date: day,
      orderType: usePaid ? "paid" : "placed",
      granularity: "day",
      rows: drift ? [] : rows,
      drift,
    });
  }
  return posts;
}

// -- ads hour of day (ETL-G2 gap 15, owner Q198 A, Connector 0.3.46) ----------------------------
//
// The DVHT time graph the ads reader already sends once per ads day (POST
// /api/pas/v1/report/get_time_graph/, captured 2026-12-08, cache `shopee-ads-shopplus-detail`):
// data.report_by_time[] = {key: <bucket start, unix s>, metrics: {...}}, buckets 900 s apart, money
// x100 000. The buckets of the day are summed per GMT+7 hour: one `ads_hourly` row per hour that has
// a bucket, no extra request. A graph of another shape, refused or empty posts nothing: it never
// stops the ads day (G-NOBLOCK).
//
// 0.3.47 (GAP-g2-ads-hourly-day-bucket): the reader asks for one-hour buckets (agg_interval 4), and a
// day whose buckets are coarser than one hour posts nothing: a day is coarse when it has fewer than 2
// in-day buckets, or the smallest step between consecutive in-day keys is above 3600 s (Shopee answers
// every bucket of the range, so a 1-day or 3-hour answer is caught; a 900 s or 3600 s answer with gaps
// is not). 0.3.46 replayed the page's own interval and could post a whole day as hour 00.

const HOURLY_COUNTS = ["impression", "click", "broad_order", "direct_order", "product_impression", "product_click", "checkout", "atc"] as const;
const HOURLY_MONEY = ["cost", "broad_gmv", "direct_gmv", "voucher_amount", "voucher_sales"] as const;
const HOUR_S = 3_600;
const DAY_S = 86_400;

/** True when the day's bucket keys are at most one hour apart: at least 2 keys, smallest step <= 3600 s. */
function finerThanAnHour(keys: number[]): boolean {
  const sorted = [...new Set(keys)].sort((a, b) => a - b);
  if (sorted.length < 2) return false;
  let step = Infinity;
  for (let i = 1; i < sorted.length; i += 1) step = Math.min(step, (sorted[i] as number) - (sorted[i - 1] as number));
  return step <= HOUR_S;
}

/** One day's graph answer -> {hour -> summed raw metrics}; empty when it is not the captured shape or coarser than one hour. */
function hourSums(body: unknown, dayStart: number): Map<number, Record<string, number>> {
  const hours = new Map<number, Record<string, number>>();
  const data = payloadOf(body);
  const points = isRecord(data) && Array.isArray(data.report_by_time) ? data.report_by_time.filter(isRecord) : [];
  const inDay = points.filter((point) => {
    const at = num(point.key);
    return at !== undefined && isRecord(point.metrics) && at >= dayStart && at < dayStart + DAY_S;
  });
  if (!finerThanAnHour(inDay.map((point) => num(point.key) as number))) return hours;
  for (const point of inDay) {
    const at = num(point.key) as number;
    if (!isRecord(point.metrics)) continue;
    const hour = Math.floor((at - dayStart) / HOUR_S);
    const sums = hours.get(hour) ?? {};
    for (const key of [...HOURLY_COUNTS, ...HOURLY_MONEY]) {
      const value = nonNeg(point.metrics[key]);
      if (value !== undefined) sums[key] = (sums[key] ?? 0) + value;
    }
    hours.set(hour, sums);
  }
  return hours;
}

export function mapAdsHourly(responses: ReaderResponse[]): Mapped[] {
  const graphs = dataResponses(responses, "ads_time_graph").filter((r) => typeof r.day === "string");
  const days = [...new Set(graphs.map((r) => r.day as string))].sort();
  const posts: Mapped[] = [];
  for (const day of days) {
    // one graph call per day; a second answer for the same day (a retry) replaces the first
    const answer = graphs.filter((r) => r.day === day).at(-1) as ReaderResponse;
    const sums = hourSums(answer.body, gmt7DateStart(day));
    const rows: Row[] = [...sums.entries()]
      .sort(([a], [b]) => a - b)
      .map(([hour, sum]) => {
        const row: Row = { date: day, hour };
        for (const key of HOURLY_COUNTS) put(row, key, sum[key]);
        for (const key of HOURLY_MONEY) put(row, key, cappedMoney(sum[key], MONEY_DIVISOR.ads));
        return row;
      });
    if (rows.length === 0) continue;
    const usePaid = responses.some((r) => r.day === day && r.usePaidGmv === true);
    posts.push({ dataset: "ads_hourly", endpoint: "report/get_time_graph", date: day, orderType: usePaid ? "paid" : "placed", granularity: "day", rows, drift: null });
  }
  return posts;
}

// -- ad campaign settings and edit pages (Connector 0.3.11) --------------------------------

/** A ROAS value of the setup helpers: x100 000 like the targets (a value above 1 000), else plain. */
function roas(value: unknown): number | undefined {
  const n = nonNeg(value);
  if (n === undefined) return undefined;
  return n > 1_000 ? Math.round((n / ADS_TARGET_DIVISOR) * 100) / 100 : n;
}

/** A short platform word (state, type, placement ...), else undefined. */
function word(value: unknown): string | undefined {
  const t = text(value, 32);
  return t !== undefined && /^[A-Za-z0-9_]{1,32}$/.test(t) ? t : undefined;
}

function adsEntries(responses: ReaderResponse[]): Record<string, unknown>[] {
  const entries: Record<string, unknown>[] = [];
  for (const response of dataResponses(responses, "ads_homepage")) {
    entries.push(...(findList(payloadOf(response.body), isAdsEntry)?.list ?? []));
  }
  return entries;
}

/** Each campaign's settings as the list shows them (the newest answer wins); null with no list. */
export function mapAdsSettings(responses: ReaderResponse[], capturedAt: number): Mapped | null {
  const entries = adsEntries(responses);
  if (entries.length === 0) return null;
  const divisor = MONEY_DIVISOR.ads;
  const issues = { unexpected: [] as string[], missing: [] as string[] };
  const rows = new Map<string, Row>();
  for (const entry of entries) {
    const campaign = isRecord(entry.campaign) ? entry.campaign : {};
    const id = digits(campaign.campaign_id);
    if (id === undefined) {
      if (!issues.missing.includes("entry.campaign.campaign_id")) issues.missing.push("entry.campaign.campaign_id");
      continue;
    }
    const manual = isRecord(entry.manual_product_ads) ? entry.manual_product_ads : {};
    const row: Row = { campaign_id: id };
    put(row, "campaign_name", campaignTitle(entry));
    put(row, "campaign_type", word(entry.type));
    put(row, "state", word(entry.state));
    put(row, "starts_at", wallClock(campaign.start_time));
    put(row, "ends_at", wallClock(campaign.end_time)); // 0 = no end: left out
    put(row, "daily_budget", money(campaign.daily_budget, divisor));
    put(row, "total_budget", money(campaign.total_budget, divisor));
    put(row, "roi_two_target", adsTarget(campaign.roi_two_target));
    put(row, "item_id", digits(manual.item_id));
    put(row, "product_placement", word(manual.product_placement));
    put(row, "bidding_strategy", word(manual.bidding_strategy));
    put(row, "enhanced_bid_price", nonNeg(manual.enhanced_bid_price));
    row.editable = Array.isArray(entry.editable_list)
      ? entry.editable_list.map(word).filter((w): w is string => w !== undefined).slice(0, 10)
      : [];
    row.is_group = entry.group_image !== undefined && entry.group_image !== null && entry.group_image !== "";
    const biggest = Math.max(nonNeg(campaign.daily_budget) ?? 0, nonNeg(campaign.total_budget) ?? 0);
    if (biggest / divisor > MAX_PLAUSIBLE_AD_VND && !issues.unexpected.includes("ads_settings:money_scale")) {
      issues.unexpected.push("ads_settings:money_scale");
    }
    rows.set(id, row);
  }
  const drift = driftOf(issues.unexpected, issues.missing);
  return {
    dataset: "ads_campaign_settings",
    endpoint: "homepage/query",
    date: todayOf(capturedAt),
    orderType: null,
    granularity: "period",
    rows: drift ? [] : [...rows.values()],
    drift,
  };
}

const DETAIL_KINDS: Record<string, string> = { product_manual: "manual", product_mpd: "mpd" };

/** The ongoing / scheduled product campaigns whose edit page the detail reader opens. */
export function ongoingAdsCampaigns(responses: ReaderResponse[]): { id: string; kind: string; name?: string }[] {
  const out = new Map<string, { kind: string; name?: string }>();
  for (const entry of adsEntries(responses)) {
    const campaign = isRecord(entry.campaign) ? entry.campaign : {};
    const id = digits(campaign.campaign_id);
    const kind = DETAIL_KINDS[String(entry.type ?? "")];
    const name = campaignTitle(entry);
    if (id !== undefined && kind !== undefined && (entry.state === "ongoing" || entry.state === "scheduled")) {
      out.set(id, { kind, ...(name ? { name } : {}) });
    }
  }
  return [...out].map(([id, v]) => ({ id, ...v }));
}

function bound(node: unknown): { value?: number; percentile?: number } {
  if (!isRecord(node)) return { value: roas(node) };
  return { value: roas(node.value), percentile: nonNeg(node.percentile) };
}

/** One row per campaign from its edit page's four read answers. */
export function mapAdsDetail(responses: ReaderResponse[], capturedAt: number): Mapped {
  const divisor = MONEY_DIVISOR.ads;
  const issues = { unexpected: [] as string[], missing: [] as string[] };
  const rows = new Map<string, Row>();
  const rowOf = (id: string): Row => {
    const found = rows.get(id);
    if (found) return found;
    const row: Row = { campaign_id: id };
    rows.set(id, row);
    return row;
  };
  for (const response of responses) {
    const id = response.campaignId;
    if (id === undefined || !/^\d{1,32}$/.test(id) || classify(response.status, response.body) !== "ok") continue;
    const data = payloadOf(response.body);
    if (!isRecord(data)) continue;
    const row = rowOf(id);
    if (response.endpoint === "ads_product_get") {
      const campaign = isRecord(data.campaign) ? data.campaign : {};
      const roi = isRecord(campaign.roi_two) ? campaign.roi_two : {};
      const estimate = isRecord(roi.estimate) ? roi.estimate : {};
      put(row, "product_selection", word(campaign.product_selection));
      put(row, "display_location", word(campaign.display_location));
      put(row, "rapid_boost", flag(roi.rapid_boost) ?? flag(campaign.rapid_boost));
      const ads = Array.isArray(data.ads_list) ? data.ads_list.filter(isRecord) : [];
      row.item_ids = ads.map((a) => digits(a.item_id)).filter((x): x is string => x !== undefined).slice(0, 100);
      row.item_count = ads.length;
      row.out_of_stock_count = ads.filter((a) => nonNeg(a.stock) === 0).length;
      const lows = ads.map((a) => money(a.price_lower_bound, divisor)).filter((x): x is number => x !== undefined);
      const highs = ads.map((a) => money(a.price_upper_bound, divisor)).filter((x): x is number => x !== undefined);
      if (lows.length) row.price_low = Math.min(...lows);
      if (highs.length) row.price_high = Math.max(...highs);
      put(row, "roas_estimate_low", roas(estimate.lower_bound));
      put(row, "roas_estimate_high", roas(estimate.upper_bound));
      if (Math.max(...highs, 0) > MAX_PLAUSIBLE_PRICE_VND && !issues.unexpected.includes("ads_detail:money_scale")) {
        issues.unexpected.push("ads_detail:money_scale");
      }
    } else if (response.endpoint === "ads_roi_recommend") {
      const exact = bound(data.exact);
      const low = bound(data.lower_bound);
      const high = bound(data.upper_bound);
      put(row, "roas_recommended", roas(data.recommended_target_roi));
      put(row, "roas_exact", exact.value);
      put(row, "roas_exact_percentile", exact.percentile);
      put(row, "roas_low", low.value);
      put(row, "roas_low_percentile", low.percentile);
      put(row, "roas_high", high.value);
      put(row, "roas_high_percentile", high.percentile);
      put(row, "roas_min", roas(data.hard_lower_bound));
      put(row, "roas_max", roas(data.hard_upper_bound));
      put(row, "gmv_order_uplift", nonNeg(data.gmv_order_uplift));
      put(row, "roas_daily_edits", nonNeg(data.roi_two_target_daily_edit_count));
    } else if (response.endpoint === "ads_budget_edit") {
      const daily = isRecord(data.daily_budget) ? data.daily_budget : {};
      put(row, "budget_min", money(daily.min, divisor));
      put(row, "budget_max", money(daily.max, divisor));
      put(row, "budget_recommended", money(daily.recommended, divisor));
      put(row, "budget_low_threshold", money(daily.low_threshold, divisor));
      put(row, "budget_multiple", money(daily.multiple, divisor));
      put(row, "budget_allow_decrease", flag(daily.is_allow_decrease));
      put(row, "budget_previous_expense", money(daily.previous_expense, divisor));
    } else if (response.endpoint === "ads_expense_stats") {
      put(row, "total_expense", money(data.total_expense, divisor));
      put(row, "today_expense", money(data.today_expense, divisor));
      put(row, "max_7d_expense", money(data.max_seven_day_expense, divisor));
      put(row, "avg_7d_expense", money(data.avg_seven_day_expense, divisor));
    }
  }
  const drift = driftOf(issues.unexpected, issues.missing);
  return {
    dataset: "ads_campaign_detail",
    endpoint: "product/get",
    date: todayOf(capturedAt),
    orderType: null,
    granularity: "period",
    rows: drift ? [] : [...rows.values()],
    drift,
  };
}

// -- combos (0.3.35, batch-1124-a C4) --------------------------------------------------------

type ComboDiscount = "pct" | "amount" | "special_price";

/**
 * One tier of a combo's rule (P-C2 capture): the quantity and the one non-zero value field. The
 * kind comes from WHICH field is set, never from `rule_type` alone (only 2 = percent was seen).
 */
function comboTier(rule: Record<string, unknown>): { qty: number; type: ComboDiscount; value: number } | null {
  const qty = num(rule.min_amount);
  if (qty === undefined || !Number.isInteger(qty) || qty < 1) return null;
  const pct = nonNeg(rule.discount_percentage) ?? 0;
  const off = money(rule.discount_value, MONEY_DIVISOR.vouchers) ?? 0;
  const fixed = money(rule.fix_price, MONEY_DIVISOR.vouchers) ?? 0;
  const set = [pct > 0, off > 0, fixed > 0].filter(Boolean).length;
  if (set !== 1) return null;
  if (pct > 0) return pct <= 100 ? { qty, type: "pct", value: pct } : null;
  return off > 0 ? { qty, type: "amount", value: off } : { qty, type: "special_price", value: fixed };
}

/** The combo's detail answers by combo id (`bundle_deal_id`). */
function comboDetails(responses: ReaderResponse[]): Map<string, Record<string, unknown>> {
  const out = new Map<string, Record<string, unknown>>();
  for (const response of dataResponses(responses, "combo_detail")) {
    const data = payloadOf(response.body);
    if (!isRecord(data)) continue;
    const id = digits(data.bundle_deal_id);
    if (id !== undefined) out.set(id, data);
  }
  return out;
}

/**
 * The Combo tab's list (+ each read detail) -> `combo_settings` rows: id, name, times, the list's
 * time_status; from the detail the tiers (`[{qty, value}]` with one `discount_type`), the buyer
 * limit and the product count. A combo whose detail was not read keeps the list's product count.
 */
export function mapComboList(responses: ReaderResponse[], capturedAt: number): Mapped {
  const date = todayOf(capturedAt);
  const issues = { unexpected: [] as string[], missing: [] as string[] };
  const note = (list: string[], key: string) => {
    if (!list.includes(key)) list.push(key);
  };
  const details = comboDetails(responses);
  const rows: Row[] = [];
  const seen = new Set<string>();
  for (const response of dataResponses(responses, "combo_list")) {
    const found = findList(payloadOf(response.body), isComboEntry);
    for (const entry of found?.list ?? []) {
      const deal = entry.bundle_deal as Record<string, unknown>;
      const id = digits(deal.discount_id);
      const name = text(deal.name, 255);
      const starts = wallClock(deal.start_time);
      if (id === undefined || name === undefined || starts === undefined) {
        note(issues.missing, `combos[].${id === undefined ? "discount_id" : name === undefined ? "name" : "start_time"}`);
        continue;
      }
      if (seen.has(id)) continue;
      seen.add(id);
      const row: Row = { combo_id: id, program_name: name, starts_at: starts };
      put(row, "ends_at", wallClock(deal.end_time));
      const status = tag(deal.time_status);
      put(row, "status", status === undefined ? undefined : String(status));
      const preview = isRecord(deal.item_preview) ? deal.item_preview : {};
      put(row, "product_count", nonNeg(preview.item_count));
      const detail = details.get(id);
      if (detail) {
        const extinfo = isRecord(detail.extinfo) ? detail.extinfo : {};
        if (Array.isArray(extinfo.itemid_list)) row.product_count = extinfo.itemid_list.length;
        put(row, "usage_limit", nonNeg(detail.usage_limit));
        const rule = isRecord(detail.bundle_deal_rule) ? detail.bundle_deal_rule : undefined;
        const more = Array.isArray(rule?.additional_tiers) ? (rule.additional_tiers as unknown[]) : [];
        const tiers = rule ? [rule, ...more].map((t) => (isRecord(t) ? comboTier(t) : null)) : [];
        const types = new Set(tiers.map((t) => t?.type));
        if (tiers.length > 0 && tiers.every((t) => t !== null) && types.size === 1) {
          row.discount_type = [...types][0];
          row.tiers = tiers.map((t) => ({ qty: t!.qty, value: t!.value })).sort((a, b) => a.qty - b.qty);
          if (tiers.some((t) => t!.type !== "pct" && t!.value > MAX_PLAUSIBLE_PRICE_VND)) note(issues.unexpected, "combos:money_scale");
        }
        // a rule this mapper cannot read (two value fields, mixed kinds): that combo has no tiers,
        // so its read-back compares nothing on them; never a drift that stops the whole list
      }
      rows.push(row);
    }
  }
  const drift = driftOf(issues.unexpected, issues.missing);
  return {
    dataset: "combo_settings",
    endpoint: "discount/list",
    date,
    orderType: null,
    granularity: "period",
    rows: drift ? [] : rows,
    drift,
  };
}

// -- vouchers ------------------------------------------------------------------------------

export function mapVoucherList(responses: ReaderResponse[], capturedAt: number): Mapped {
  const date = todayOf(capturedAt);
  const issues = { unexpected: [] as string[], missing: [] as string[] };
  const rows: Row[] = [];
  const seen = new Set<string>();
  const divisor = MONEY_DIVISOR.vouchers;
  for (const response of dataResponses(responses, "voucher_list")) {
    const found = findList(payloadOf(response.body), isVoucher);
    for (const voucher of found?.list ?? []) {
      const id = digits(voucher.voucher_id);
      const name = text(voucher.name, 255);
      const starts = wallClock(voucher.start_time);
      if (id === undefined || name === undefined || starts === undefined) {
        const key = id === undefined ? "voucher_id" : name === undefined ? "name" : "start_time";
        if (!issues.missing.includes(`vouchers[].${key}`)) issues.missing.push(`vouchers[].${key}`);
        continue;
      }
      if (seen.has(id)) continue;
      seen.add(id);
      const rule = isRecord(voucher.rule) ? voucher.rule : {};
      const row: Row = { voucher_id: id, program_name: name, starts_at: starts };
      put(row, "voucher_code", text(voucher.voucher_code, 64));
      put(row, "ends_at", wallClock(voucher.end_time));
      const status = text(voucher.fe_status, 64) ?? (tag(voucher.status) === undefined ? undefined : String(tag(voucher.status)));
      put(row, "status", status);
      const amount = money(voucher.value, divisor);
      put(row, "discount_amount", amount !== undefined && amount > 0 ? amount : undefined);
      const percent = nonNeg(voucher.discount);
      put(row, "discount_percent", percent !== undefined && percent > 0 && percent <= 100 ? percent : undefined);
      const cap = money(voucher.max_value, divisor);
      put(row, "max_value", cap !== undefined && cap > 0 ? cap : undefined);
      put(row, "min_spend", money(voucher.min_price, divisor));
      put(row, "usage_limit", nonNeg(voucher.usage_limit));
      put(row, "current_usage", nonNeg(voucher.current_usage));
      put(row, "distributed_count", nonNeg(voucher.distributed_count));
      put(row, "usage_limit_per_user", nonNeg(rule.usage_limit_per_user));
      const asInt = (v: unknown) => {
        const n = num(v);
        return n !== undefined && Number.isInteger(n) ? n : undefined;
      };
      put(row, "use_type", asInt(voucher.use_type));
      put(row, "reward_type", asInt(rule.reward_type));
      put(row, "purpose", asInt(rule.purpose));
      put(row, "is_seller_absorbed", flag(rule.is_seller_absorbed));
      if (Array.isArray(rule.items)) {
        row.item_count = rule.items.length;
        row.item_scope = rule.items.length > 0 ? "items" : "shop";
      }
      rows.push(row);
      const biggest = Math.max(nonNeg(voucher.value) ?? 0, nonNeg(voucher.max_value) ?? 0, nonNeg(voucher.min_price) ?? 0);
      if (biggest / divisor > MAX_PLAUSIBLE_PRICE_VND && !issues.unexpected.includes("vouchers:money_scale")) {
        issues.unexpected.push("vouchers:money_scale");
      }
    }
  }
  const drift = driftOf(issues.unexpected, issues.missing);
  return {
    dataset: "voucher_settings",
    endpoint: "voucher/list",
    date,
    orderType: null,
    granularity: "period",
    rows: drift ? [] : rows,
    drift,
  };
}

// -- account health ------------------------------------------------------------------------

/** The first number in a display value ("92,5%", "3 ngày"); undefined when there is none. */
export function numberIn(value: unknown): number | undefined {
  if (typeof value === "number") return Number.isFinite(value) ? value : undefined;
  if (typeof value !== "string") return undefined;
  const found = /-?\d+(?:[.,]\d+)?/.exec(value);
  if (!found) return undefined;
  const n = Number(found[0].replace(",", "."));
  return Number.isFinite(n) ? n : undefined;
}

/** pass / fail from `compare_result` when it says so unambiguously (booleans, clear words). */
export function passedOf(value: unknown): boolean | undefined {
  if (typeof value === "boolean") return value;
  if (typeof value !== "string") return undefined;
  const lower = value.toLowerCase();
  if (/not|fail|below|unmet|miss|bad|worse/.test(lower)) return false;
  if (/pass|meet|ok|good|achiev|reach/.test(lower)) return true;
  return undefined;
}

const NAME_KEYS = ["metric_name", "name", "title", "display_name", "metric_title"] as const;

export function mapShopHealth(responses: ReaderResponse[], capturedAt: number): Mapped {
  const date = todayOf(capturedAt);
  const issues = { unexpected: [] as string[], missing: [] as string[] };
  const rows: Row[] = [];

  const overview = dataResponses(responses, "health_overview")[0];
  const summary = isRecord(payloadOf(overview?.body)) ? (payloadOf(overview?.body) as Record<string, unknown>) : null;
  if (summary) {
    const row: Row = { date };
    put(row, "failed_metric_count", nonNeg(summary.failed_metric_count));
    put(row, "penalty_point", nonNeg(summary.penalty_point));
    put(row, "performance_rating", tag(summary.performance_rating));
    if (Object.keys(row).length > 1) rows.push(row);
  }

  const labels = new Map<string, string>();
  for (const response of dataResponses(responses, "health_metric_configs")) {
    const found = findList(payloadOf(response.body), (o) => digits(o.metric_id) !== undefined);
    for (const config of found?.list ?? []) {
      const id = digits(config.metric_id);
      const key = NAME_KEYS.find((k) => typeof config[k] === "string");
      if (id !== undefined && key) labels.set(id, (config[key] as string).trim().slice(0, 255));
    }
  }

  for (const response of dataResponses(responses, "health_metric_list")) {
    const found = findList(payloadOf(response.body), (o) => "metric_id" in o);
    if (!found) {
      issues.missing.push("metric_list");
      continue;
    }
    const seen = new Set<string>();
    for (const metric of found.list) {
      const id = digits(metric.metric_id);
      if (id === undefined) {
        if (!issues.missing.includes("metric_list[].metric_id")) issues.missing.push("metric_list[].metric_id");
        continue;
      }
      if (seen.has(id)) continue;
      seen.add(id);
      const row: Row = { date, metric_id: id };
      put(row, "label", labels.get(id));
      const display = typeof metric.display_value === "number" ? String(metric.display_value) : text(metric.display_value, 64);
      put(row, "display_value", display);
      put(row, "value", numberIn(metric.display_value));
      const targetDisplay = typeof metric.target_value === "number" ? String(metric.target_value) : text(metric.target_value, 64);
      put(row, "target_display", targetDisplay);
      put(row, "target", numberIn(metric.target_value));
      put(row, "compare_result", tag(metric.compare_result));
      put(row, "passed", passedOf(metric.compare_result));
      put(row, "metric_tag", tag(metric.metric_tag));
      rows.push(row);
    }
  }
  const drift = driftOf(issues.unexpected, issues.missing);
  return {
    dataset: "shop_health_daily",
    endpoint: "accounthealth/metric_list",
    date,
    orderType: null,
    granularity: "day",
    rows: drift ? [] : rows,
    drift,
  };
}

// -- one job -------------------------------------------------------------------------------

export function mapReaderJob(job: ReaderJob, responses: ReaderResponse[], capturedAt: number): Mapped[] {
  const affiliate = mapAffiliateJob(job.id, responses, capturedAt, job);
  if (affiliate) return affiliate;
  switch (job.id) {
    case "products": {
      const { catalog, snapshot, softDrift } = mapProductList(responses, capturedAt);
      // batch-1205 T7-2: a soft drift is named on the snapshot post (field names only), no longer dropped
      return [catalog, softDrift ? { ...snapshot, notice: `soft_drift:${snapshot.dataset}:${softDrift.unexpected.join(",")}` } : snapshot];
    }
    case "item_traffic":
      // 0.3.38: a day whose items were not all read is posted incomplete; a past-30 day of zeros is reported, not posted
      return flagTrafficDays(job, mapItemTraffic(responses), responses, completedTrafficDays(job, responses));
    case "item_lists":
      return mapItemLists(job, responses);
    case "ads": {
      const settings = mapAdsSettings(responses, capturedAt);
      // batch 7 (7-B): the automatic shop-level campaign per product (B1) and DVHT Shop+ keywords (B3)
      // 0.3.52 (D651, ETL-B9): a GMV Max post holds only the GMV Max campaigns, never the day's whole per-product
      // ads: it is partial (`complete: false`), so the day stays a hole until the group campaigns' 1-day read lands
      const gms = responses.some((r) => r.endpoint === "ads_gms_products")
        ? mapAdsProducts(responses, capturedAt, undefined, "ads_gms_products").map((post) => (post.drift ? post : { ...post, complete: false }))
        : [];
      const keywords = mapShopKeywords(responses);
      const daily = mapAdsDaily(responses);
      // batch 7 (7-B): an extra ads read Shopee refused (403 / rate) stopped the other extra reads:
      // logged as a soft notice on the day posts (or the settings post), never drift, never a block
      const notice = adsExtrasNotice(responses);
      const carrier = daily.length > 0 ? daily : settings ? [settings] : [];
      for (const post of carrier) if (notice && !post.notice) post.notice = notice;
      // ETL-G2 (Q198): the ads hours ride on the day's time graph (no extra request)
      const hourly = mapAdsHourly(responses);
      return [...daily, ...hourly, ...(settings ? [settings] : []), ...gms, ...(keywords ? [keywords] : [])];
    }
    case "ads_detail":
      return [mapAdsDetail(responses, capturedAt)];
    case "ads_keywords": {
      // R0.N4: the day posts, then the settings snapshot (dated the last finished day before the read)
      const settings = mapAdsKeywordSettings(responses, lastFinishedDays(capturedAt, 1)[0] as string);
      return [...mapAdsKeywordDaily(responses, job.campaignIds ?? []), ...(settings ? [settings] : [])];
    }
    case "vouchers":
      return [mapVoucherList(responses, capturedAt)];
    case "combos":
      return [mapComboList(responses, capturedAt)];
    case "health":
      return [mapShopHealth(responses, capturedAt)];
    case "shop_totals":
      return mapShopTotals(responses, capturedAt, job);
    case "product_period":
      return mapProductPeriod(responses, capturedAt);
    case "ads_products":
      return mapAdsProducts(responses, capturedAt, job);
    case "orders":
      return [mapOrderLines(responses, capturedAt)];
    case "order_income": {
      // 0.3.32 (C1): an order page that put its SKUs on a stored answer re-posts that order's lines
      const lines = responses.filter((r) => r.endpoint === "order_detail");
      return [mapOrderIncome(responses, capturedAt), ...(lines.length > 0 ? [mapOrderLines(lines, capturedAt)] : [])];
    }
    case "returns":
      return [mapReturnList(responses, capturedAt)];
    case "traffic":
      return mapTrafficJob(responses);
    default:
      return [];
  }
}

/**
 * The traffic reader's answers (0.3.19) through the same mapper as the page's own mydata answers:
 * one Mapped per data answer (traffic_overview per day and order type, shop_traffic per day). An
 * answer that is not data (a Seller Centre error code, a failed call) is left out.
 */
export function mapTrafficJob(responses: ReaderResponse[]): Mapped[] {
  const out: Mapped[] = [];
  for (const response of responses) {
    if (response.endpoint === "flash_sale_slots") {
      // batch 8 (0.3.40, A7): one post per slot start day
      if (classify(response.status, response.body) === "ok") out.push(...mapFlashSaleSlots(response.body));
      continue;
    }
    if (response.endpoint === "flash_sale_ranking") {
      // batch 8 (0.3.40, A7): the slot's products and models
      if (response.flashSlot && classify(response.status, response.body) === "ok") out.push(...mapFlashSaleProducts(response.body, response.flashSlot));
      continue;
    }
    if (response.endpoint === "voucher_performance") {
      // batch 8 (0.3.40, A7): the day's vouchers on one order basis
      if (response.day && classify(response.status, response.body) === "ok") {
        out.push(...mapVoucherPerformance(response.body, response.day, new URL(response.url, "https://x.invalid").searchParams));
      }
      continue;
    }
    if (response.endpoint !== "traffic_overview" && response.endpoint !== "shop_traffic" && response.endpoint !== "product_overview" && response.endpoint !== "promotion_daily" && response.endpoint !== "flash_sale") continue;
    if (classify(response.status, response.body) !== "ok") continue;
    out.push(...mapCapturedAll({ url: response.url, body: response.body, capturedAt: response.capturedAt }));
  }
  return out;
}
