// Per-product ads of the group campaigns (Connector 0.3.12, P97 T3): the manual-mpd page's table
// (Hiệu quả) → `ads_campaign_period`, one row per campaign x product over the window the page asked for.
//
// Source (recorded 2026-11-09 and 2026-11-10, shape only): POST /api/pas/v1/product/mpd/list_item_product_performance/
// request {reference_id:string, campaign_id:number, start_time:number, end_time:number}; response
// data.result_list[]{item_id:number, name:string (the PRODUCT name: never a campaign name), image,
// trait_list[], report{broad_gmv, broad_order, click, cost, ctr, impression, product_click,
// product_impression, page_views, direct_gmv, direct_order, ...}}. No campaign name in this answer.
// The window comes from the request's `start_time` / `end_time`; money is the ads service's scale (x100 000).
//
// Campaign name, in order: the page's POST /api/pas/v1/product/get/ (request {campaign_id:number,
// reference_id:string}; response data.campaign{campaign_id:number, name:string, type, state, ...}),
// captured on the same manual-mpd page; else the ads list entry's `title` (homepage/query entry:
// title:string, campaign{campaign_id:number, daily_budget, total_budget, start_time, ...} with no
// `type` and no name key; the list is paged, limit 20); else "Chiến dịch <id>" (0.3.15 fallback).
// A missing product id or window is drift (nothing posted, never guessed).

import { MAX_PLAUSIBLE_AD_VND, MONEY_DIVISOR, SHOPEE_NO_VALUE } from "./config";
import type { Drift, Mapped, Row } from "./map";
import { classify, findList, payloadOf, type ReaderJob, type ReaderResponse } from "./reader";
import { flagDay } from "./replay-map";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function nonNeg(value: unknown): number | undefined {
  if (value === SHOPEE_NO_VALUE) return undefined;
  const n = typeof value === "string" && value.trim() !== "" ? Number(value) : value;
  return typeof n === "number" && Number.isFinite(n) && n >= 0 ? n : undefined;
}

function digits(value: unknown): string | undefined {
  if (typeof value === "number" && Number.isInteger(value) && value >= 0) return String(value);
  if (typeof value === "string" && /^\d{1,32}$/.test(value)) return value;
  return undefined;
}

function put(row: Row, key: string, value: unknown): void {
  if (value !== undefined) row[key] = value;
}

/** The product id of one list entry: a top-level key, or inside a nested `item` / `product`. */
function productIdOf(entry: Record<string, unknown>): string | undefined {
  for (const key of ["item_id", "itemid", "product_id"]) {
    const id = digits(entry[key]);
    if (id !== undefined) return id;
  }
  for (const nested of [entry.item, entry.product]) {
    if (isRecord(nested)) {
      for (const key of ["item_id", "itemid", "product_id", "id"]) {
        const id = digits(nested[key]);
        if (id !== undefined) return id;
      }
    }
  }
  return undefined;
}

const hasReport = (o: Record<string, unknown>) => isRecord(o.report) && productIdOf(o) !== undefined;

function money(value: unknown): number | undefined {
  const n = nonNeg(value);
  if (n === undefined) return undefined;
  const vnd = Math.round((n / MONEY_DIVISOR.ads) * 100) / 100;
  return vnd <= MAX_PLAUSIBLE_AD_VND ? vnd : undefined;
}

/** The campaign name some table answers carry next to the list (several places seen on Shopee's ads pages). */
function ownName(data: unknown): string | undefined {
  if (!isRecord(data)) return undefined;
  const campaign = isRecord(data.campaign) ? data.campaign : {};
  for (const holder of [data, campaign]) {
    for (const key of ["campaign_name", "title", "name", "ad_name"]) {
      const value = holder[key];
      if (typeof value === "string" && value.trim() !== "") return value.trim();
    }
  }
  return undefined;
}

/** A recognised answer whose product table is empty (no product of the campaign had ads that window). */
function emptyTable(data: unknown): boolean {
  if (!isRecord(data)) return false;
  return ["result_list", "list", "item_list"].some((key) => Array.isArray(data[key]) && (data[key] as unknown[]).length === 0);
}

/**
 * `job` (0.3.38, contract 4): the campaigns the job asked for. With a contract-2 answer (`job.v2`), a 1-day window every one of them answered with an empty
 * table is a real zero day: a 0-row post (`answeredEmpty`). Without the job, or with a campaign not answered for the
 * window, an empty table posts nothing (as before) but is no drift either.
 */
export function mapAdsProducts(
  responses: ReaderResponse[],
  capturedAt: number,
  job?: Pick<ReaderJob, "campaignIds" | "budgetCut" | "v2">,
  endpoint: "ads_mpd_products" | "ads_gms_products" = "ads_mpd_products",
): Mapped[] {
  // batch 7 (7-B, B1/D367): the automatic shop-level campaign's per-product table
  // (product/gms/list_item_product_performance, one day per answer) maps the same way. Its answer body is
  // not recorded yet (shape: request bodies + field names 2026-12-08, response bodies pending), so an
  // answer it cannot read is a soft notice, never a drift that would stop ads_campaign_period.
  const soft = endpoint === "ads_gms_products";
  const label = soft ? "product/gms/list_item_product_performance" : "product/mpd/list_item_product_performance";
  const answers = responses.filter((r) => r.endpoint === endpoint && classify(r.status, r.body) === "ok");
  const posts: Mapped[] = [];
  // One post per window (campaigns read together share the page's window).
  const windows = new Map<string, { period: { start: string; end: string }; rows: Row[]; empty: Set<string> }>();
  const issues = { unexpected: [] as string[], missing: [] as string[] };
  for (const answer of answers) {
    // The title from the ads list; failing that the answer's own, failing that the campaign id
    // (a campaign id is enough to key the rows: the name is only a label).
    const name =
      answer.campaignName ?? ownName(payloadOf(answer.body)) ?? (answer.campaignId ? `Chiến dịch ${answer.campaignId}` : undefined);
    if (!answer.period) {
      if (!issues.missing.includes("request.window")) issues.missing.push("request.window");
      continue;
    }
    if (!name) {
      if (!issues.missing.includes("campaign_name")) issues.missing.push("campaign_name");
      continue;
    }
    const found = findList(payloadOf(answer.body), hasReport);
    const key = `${answer.period.start}|${answer.period.end}`;
    if (!found) {
      if (emptyTable(payloadOf(answer.body))) {
        const slot = windows.get(key) ?? { period: answer.period, rows: [], empty: new Set<string>() };
        windows.set(key, slot);
        if (answer.campaignId) slot.empty.add(answer.campaignId);
        continue;
      }
      if (!issues.missing.includes("list[].item_id+report")) issues.missing.push("list[].item_id+report");
      continue;
    }
    const slot = windows.get(key) ?? { period: answer.period, rows: [], empty: new Set<string>() };
    windows.set(key, slot);
    let ordinal = 0;
    for (const entry of found.list) {
      const id = productIdOf(entry);
      const report = isRecord(entry.report) ? entry.report : {};
      if (id === undefined) continue;
      const row: Row = { campaign_name: name.slice(0, 255), item_id: id, ordinal: ordinal++ };
      // F4.5 (C4): Shopee's own campaign id, so the same campaign keeps one key across days and periods.
      if (answer.campaignId) row.campaign_id = answer.campaignId;
      put(row, "ads_impressions", nonNeg(report.impression));
      put(row, "ad_clicks", nonNeg(report.click));
      put(row, "ctr", ctr(report.ctr));
      put(row, "ads_expense", money(report.cost));
      put(row, "sales", money(report.broad_gmv));
      put(row, "direct_sales", money(report.direct_gmv));
      put(row, "conversions", nonNeg(report.broad_order));
      put(row, "direct_conversions", nonNeg(report.direct_order));
      put(row, "product_views", nonNeg(report.product_impression ?? report.page_views));
      put(row, "product_clicks", nonNeg(report.product_click));
      slot.rows.push(row);
    }
  }
  const found = driftOf(issues.unexpected, issues.missing);
  const drift = soft ? null : found;
  const notice = soft && found ? `soft_drift:ads_campaign_period:${[...found.unexpected, ...found.missing].join(",")}` : undefined;
  if (drift && windows.size === 0) {
    const today = new Date().toISOString().slice(0, 10);
    return [{ dataset: "ads_campaign_period", endpoint: label, date: today, orderType: "placed", granularity: "period", rows: [], drift }];
  }
  for (const { period, rows, empty } of windows.values()) {
    const post: Mapped = {
      dataset: "ads_campaign_period",
      endpoint: label,
      ...(notice ? { notice } : {}),
      date: period.end,
      periodStart: period.start,
      // The ads section counts placed orders (D85.3).
      orderType: "placed",
      granularity: "period",
      rows: drift ? [] : rows,
      drift,
    };
    // 0.3.38: a whole 1-day window with no product row, every asked campaign answering an empty table
    const asked = job?.campaignIds ?? [];
    const whole = asked.length > 0 && asked.every((id) => empty.has(id)) && job?.v2 === true && !job.budgetCut;
    posts.push(!drift && rows.length === 0 && period.start === period.end && whole && job ? flagDay(post, true, job, capturedAt) : post);
  }
  return posts;
}

function driftOf(unexpected: string[], missing: string[]): Drift | null {
  return unexpected.length || missing.length ? { unexpected, missing } : null;
}

/** A ratio the ads service sends as a fraction (0..1) or a percent (up to 100) -> a fraction. */
function ctr(value: unknown): number | undefined {
  const n = nonNeg(value);
  if (n === undefined) return undefined;
  return n <= 1 ? n : n <= 100 ? Math.round((n / 100) * 1e6) / 1e6 : undefined;
}
