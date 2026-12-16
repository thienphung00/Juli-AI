// DVHT Shop+ keywords (batch 7, 7-B, B3 / D366): one `ads_keyword_period` row per Shop+ campaign x
// keyword over the report window, the settings and the per-keyword report joined.
//
// Source (capture_cache shopee-ads-shopplus-detail, 2026-12-08, real response bodies): the Shop+
// detail page's
// - POST /api/pas/v1/shop/manual/list_keyword_with_recommended_price/ {campaign_id}
//   -> data: a flat list of {bid_price, keyword, match_type, state, recommended_price}
// - POST /api/pas/v1/report/get/ {start_time, end_time, campaign_type:"shop", agg_type:"keyword",
//   filter_params:{campaign_id}, need_ratio:false}
//   -> data: a list of {ratio, key (the keyword), metrics{impression, click, ctr, cost, cpc, broad_gmv,
//   broad_order, broad_roi, direct_gmv, direct_order, direct_roi, avg_rank, ...}}
// Money is the ads service's scale (x100 000). A Shop+ keyword has no product (shop level).
// A keyword the report lists that the settings no longer hold keeps its figures (no settings).

import { MAX_PLAUSIBLE_AD_VND, MONEY_DIVISOR, SHOPEE_NO_VALUE } from "./config";
import type { Drift, Mapped, Row } from "./map";
import { classify, findList, payloadOf, type ReaderResponse } from "./reader";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function nonNeg(value: unknown): number | undefined {
  if (value === SHOPEE_NO_VALUE) return undefined;
  const n = typeof value === "string" && value.trim() !== "" ? Number(value) : value;
  return typeof n === "number" && Number.isFinite(n) && n >= 0 ? n : undefined;
}

function money(value: unknown): number | undefined {
  const n = nonNeg(value);
  if (n === undefined) return undefined;
  const vnd = Math.round((n / MONEY_DIVISOR.ads) * 100) / 100;
  return vnd <= MAX_PLAUSIBLE_AD_VND ? vnd : undefined;
}

/** A ratio the ads service sends as a fraction (0..1) or a percent (up to 100) -> a fraction. */
function ctr(value: unknown): number | undefined {
  const n = nonNeg(value);
  if (n === undefined) return undefined;
  return n <= 1 ? n : n <= 100 ? Math.round((n / 100) * 1e6) / 1e6 : undefined;
}

/** A ROAS ratio (may exceed 1), within the gateway's ceiling. */
function ratio(value: unknown): number | undefined {
  const n = nonNeg(value);
  return n !== undefined && n <= 100_000 ? n : undefined;
}

/** A short ads-service word (match type, state), else undefined. */
function word(value: unknown): string | undefined {
  if (typeof value === "number" && Number.isInteger(value) && value >= 0) return String(value);
  return typeof value === "string" && /^[A-Za-z0-9_]{1,32}$/.test(value) ? value : undefined;
}

function keywordOf(value: unknown): string | undefined {
  if (typeof value !== "string") return undefined;
  const text = value.trim();
  return text === "" ? undefined : text.slice(0, 255);
}

function put(row: Row, key: string, value: unknown): void {
  if (value !== undefined) row[key] = value;
}

const isSetting = (o: Record<string, unknown>) => typeof o.keyword === "string";
const isReportRow = (o: Record<string, unknown>) => typeof o.key === "string" && isRecord(o.metrics);

/** A recognised answer with an empty list where the entries would be. */
function emptyList(body: unknown): boolean {
  const payload = payloadOf(body);
  if (Array.isArray(payload)) return payload.length === 0;
  return isRecord(payload) && Object.values(payload).some((v) => Array.isArray(v) && v.length === 0);
}

function driftOf(unexpected: string[], missing: string[]): Drift | null {
  return unexpected.length || missing.length ? { unexpected, missing } : null;
}

/** The DVHT Shop+ keyword post of one ads run, or null when no Shop+ keyword answer came back. */
export function mapShopKeywords(responses: ReaderResponse[]): Mapped | null {
  const ok = (endpoint: string) =>
    responses.filter((r) => r.endpoint === endpoint && r.campaignId && r.period && classify(r.status, r.body) === "ok");
  const settings = ok("ads_shop_keywords");
  const reports = ok("ads_report");
  if (settings.length === 0 && reports.length === 0) return null;
  const missing: string[] = [];
  const miss = (what: string) => {
    if (!missing.includes(what)) missing.push(what);
  };
  const period = (settings[0] ?? reports[0])?.period as { start: string; end: string };
  const rows = new Map<string, Row>();
  const names = new Map<string, string>();
  for (const r of [...settings, ...reports]) if (r.campaignName) names.set(r.campaignId as string, r.campaignName);
  const base = (campaignId: string, keyword: string): Row => {
    const key = `${campaignId}\u0000${keyword}`;
    let row = rows.get(key);
    if (!row) {
      row = {
        campaign_name: (names.get(campaignId) ?? `Chiến dịch ${campaignId}`).slice(0, 255),
        campaign_id: campaignId,
        keyword,
        ad_type: "shop_manual",
        ordinal: 0,
      };
      rows.set(key, row);
    }
    return row;
  };
  for (const answer of settings) {
    const found = findList(payloadOf(answer.body), isSetting);
    if (!found) {
      if (!emptyList(answer.body)) miss("list[].keyword");
      continue;
    }
    for (const entry of found.list) {
      const keyword = keywordOf(entry.keyword);
      if (!keyword) continue;
      const row = base(answer.campaignId as string, keyword);
      const match = word(entry.match_type);
      put(row, "match_type", match);
      put(row, "keyword_type", match);
      put(row, "bid_price", money(entry.bid_price));
      put(row, "recommended_price", money(entry.recommended_price));
      put(row, "keyword_state", word(entry.state));
    }
  }
  for (const answer of reports) {
    const found = findList(payloadOf(answer.body), isReportRow);
    if (!found) {
      if (!emptyList(answer.body)) miss("list[].key+metrics");
      continue;
    }
    for (const entry of found.list) {
      const keyword = keywordOf(entry.key);
      if (!keyword) continue;
      const m = entry.metrics as Record<string, unknown>;
      const row = base(answer.campaignId as string, keyword);
      put(row, "ads_impressions", nonNeg(m.impression));
      put(row, "ad_clicks", nonNeg(m.click));
      put(row, "ctr", ctr(m.ctr));
      put(row, "ads_expense", money(m.cost));
      put(row, "sales", money(m.broad_gmv));
      put(row, "conversions", nonNeg(m.broad_order));
      put(row, "direct_sales", money(m.direct_gmv));
      put(row, "direct_conversions", nonNeg(m.direct_order));
      put(row, "ads_roas", ratio(m.broad_roi));
      put(row, "direct_roas", ratio(m.direct_roi));
    }
  }
  const drift = driftOf([], missing);
  return {
    dataset: "ads_keyword_period",
    endpoint: "shop/manual/list_keyword_with_recommended_price",
    date: period.end,
    periodStart: period.start,
    // The ads section counts placed orders (D85.3); the Shop+ report is read with use_paid_gmv off.
    orderType: "placed",
    granularity: "period",
    rows: drift ? [] : [...rows.values()],
    drift,
  };
}

// -- R0.N4 (D468): per day and settings -------------------------------------------------------------

/** The settings of each campaign's keywords as the page showed them: keyword -> its (first) match type. */
function settingsOf(responses: ReaderResponse[]): Map<string, Map<string, Record<string, unknown>>> {
  const byCampaign = new Map<string, Map<string, Record<string, unknown>>>();
  for (const answer of responses) {
    if (answer.endpoint !== "ads_shop_keywords" || !answer.campaignId || classify(answer.status, answer.body) !== "ok") continue;
    const found = findList(payloadOf(answer.body), isSetting);
    const keywords = byCampaign.get(answer.campaignId) ?? new Map<string, Record<string, unknown>>();
    for (const entry of found?.list ?? []) {
      const keyword = keywordOf(entry.keyword);
      if (keyword && !keywords.has(keyword)) keywords.set(keyword, entry);
    }
    byCampaign.set(answer.campaignId, keywords);
  }
  return byCampaign;
}

/**
 * One `ads_keyword_daily` post per finished day: the campaign x keyword rows of the day's report calls
 * (`agg_type: keyword`, one call per day). A day is posted only when every campaign the job read had an
 * answered report for it (otherwise the day was cut short: nothing is posted for it, so it stays a hole and
 * is read again). The match type comes from the settings (the report names the keyword only).
 */
export function mapAdsKeywordDaily(responses: ReaderResponse[], campaignIds: readonly string[]): Mapped[] {
  const settings = settingsOf(responses);
  const reports = responses.filter((r) => r.endpoint === "ads_report" && r.campaignId && r.day);
  const days = [...new Set(reports.map((r) => r.day as string))].sort();
  const out: Mapped[] = [];
  for (const day of days) {
    const ofDay = reports.filter((r) => r.day === day);
    const answered = (id: string) => ofDay.some((r) => r.campaignId === id && classify(r.status, r.body) === "ok");
    if (!campaignIds.every(answered)) continue;
    const rows: Row[] = [];
    const missing: string[] = [];
    for (const answer of ofDay) {
      if (classify(answer.status, answer.body) !== "ok") continue;
      const found = findList(payloadOf(answer.body), isReportRow);
      if (!found) {
        if (!emptyList(answer.body) && !missing.includes("list[].key+metrics")) missing.push("list[].key+metrics");
        continue;
      }
      const campaignId = answer.campaignId as string;
      for (const entry of found.list) {
        const keyword = keywordOf(entry.key);
        if (!keyword) continue;
        const m = entry.metrics as Record<string, unknown>;
        const row: Row = { date: day, campaign_id: campaignId, keyword };
        put(row, "match_type", word(settings.get(campaignId)?.get(keyword)?.match_type));
        put(row, "impression", nonNeg(m.impression));
        put(row, "click", nonNeg(m.click));
        put(row, "cost", money(m.cost));
        put(row, "broad_gmv", money(m.broad_gmv));
        put(row, "broad_order", nonNeg(m.broad_order));
        put(row, "direct_gmv", money(m.direct_gmv));
        put(row, "direct_order", nonNeg(m.direct_order));
        rows.push(row);
      }
    }
    const drift = driftOf([], missing);
    out.push({
      dataset: "ads_keyword_daily",
      endpoint: "report/get",
      date: day,
      // the ads section counts placed orders (D85.3); the Shop+ report is read with use_paid_gmv off
      orderType: "placed",
      rows: drift ? [] : rows,
      drift,
    });
  }
  return out;
}

/**
 * The `ads_keyword_settings` snapshot of one ads_keywords job: the campaign x keyword rows of the settings
 * answers (bid, recommended price, match type, state), dated the last finished day it read. Null when no settings
 * answer came back.
 */
export function mapAdsKeywordSettings(responses: ReaderResponse[], snapshotDay: string): Mapped | null {
  const answered = responses.filter((r) => r.endpoint === "ads_shop_keywords" && r.campaignId && classify(r.status, r.body) === "ok");
  if (answered.length === 0) return null;
  const rows: Row[] = [];
  const missing: string[] = [];
  for (const [campaignId, keywords] of settingsOf(responses)) {
    for (const [keyword, entry] of keywords) {
      const row: Row = { campaign_id: campaignId, keyword };
      put(row, "match_type", word(entry.match_type));
      put(row, "bid_price", money(entry.bid_price));
      put(row, "recommended_price", money(entry.recommended_price));
      put(row, "keyword_state", word(entry.state));
      rows.push(row);
    }
  }
  for (const answer of answered) {
    if (!findList(payloadOf(answer.body), isSetting) && !emptyList(answer.body) && !missing.includes("list[].keyword")) missing.push("list[].keyword");
  }
  const drift = driftOf([], missing);
  return {
    dataset: "ads_keyword_settings",
    endpoint: "shop/manual/list_keyword_with_recommended_price",
    date: snapshotDay,
    periodStart: snapshotDay,
    // a snapshot of bid / match type / state: the backend spec has no order type (has_order_type false)
    orderType: null,
    granularity: "period",
    rows: drift ? [] : rows,
    drift,
  };
}
