// Seller Centre advisor reads, "Quân Sư Bán Hàng" (SCA-C1, Connector 0.3.53; spec G-1221-sc-advisor v1 §6), pure
// parts: what is due, the verdict on an answer (ok / empty / refused / not logged in / drift), and the post bodies
// the gateway's `sc_top_keywords` / `sc_competing_products` datasets declare (services/ingest/schemas.py
// ShopeeScTopKeywordRow / ShopeeScCompetingProductRow, services/ingest/sc_advisor.check_post).
//
// Shapes from the 2026-12-22 field capture (fields-20261222.md; the fixtures in test/fixtures/readers/sc_advisor):
//  - every answer is `{code:int, msg, result}`; code 0 = ok; a non-zero code is a refused read (one marker row,
//    never data), except mydata's "not login" (10000), which is a session that cannot read: nothing is posted;
//  - Top Từ Khóa: `result[]` of L1 categories `{l1_cat_id, l1_cat_name, items[30] {keyword, search_cnt, score}}`;
//  - Cạnh Tranh: bare `result[]` of at most 5 `{shopid, itemid, title, image, price, price_min, price_max, units_sold}`;
//    the own item is not echoed, so it comes from the request.
// Wire rules (SCA-B1): `l1_cat_name` is posted as `l1_cat_title` (the allowlist drops keys with "name"); `code` on
// every row; a refused or empty read is one marker row; the period is the VN read day; ids are digit strings; a field
// Shopee leaves out is left out (stored NULL, never 0). A field of another type is drift: nothing is posted.

import {
  SC_ADVISOR_MAX_PER_RUN,
  SC_ADVISOR_MIN_DAYS_BETWEEN_READS,
  SC_MAX_CATEGORIES,
  SC_MAX_KEYWORDS_PER_CATEGORY,
  SC_MAX_MATCHES,
  SC_NOT_LOGIN_CODE,
} from "./config";
import { SC_ADVISOR_ENDPOINTS, type ScAdvisorEndpoint } from "./endpoints";
import type { IngestBody } from "../../core/ingest/client";
import { gmt7Date } from "../../core/time";

type Row = Record<string, unknown>;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

// -- the plan (GET /v1/ingest/market/keywords, SCA-B1 fields) ---------------------------------------

/** One own product the server says is due: its id and its L2 / L3 category ids (the Cạnh Tranh request). */
export interface ScDueItem {
  itemid: string;
  l2catid: string;
  l3catid: string;
}

/** The advisor fields of Juli's keyword answer (independent of `enabled`, which is the market search switch). */
export interface ScAdvisorPlan {
  sc_enabled?: boolean;
  sc_due_items?: unknown;
  sc_keywords_due?: boolean;
}

/** The server switch: anything but `true` (a missing field included) means off. */
export function scAdvisorEnabled(plan: ScAdvisorPlan | null | undefined): boolean {
  return !!plan && plan.sc_enabled === true;
}

const DIGITS = /^[0-9]{1,32}$/;

/** A Shopee id as a digit string (number or digit string), else null. */
function idOf(value: unknown): string | null {
  if (typeof value === "number" && Number.isSafeInteger(value) && value >= 0) return String(value);
  if (typeof value === "string" && DIGITS.test(value)) return value;
  return null;
}

const daysBetween = (from: string, to: string): number => Math.floor((Date.parse(`${to}T00:00:00Z`) - Date.parse(`${from}T00:00:00Z`)) / 86_400_000);

/**
 * The own products to read now: the server's `sc_due_items` in its order, deduplicated, well-formed only, minus any
 * read here in the last SC_ADVISOR_MIN_DAYS_BETWEEN_READS days (the 7-day gap), at most `cap` (SC_ADVISOR_MAX_PER_RUN).
 */
export function pickDueItems(plan: ScAdvisorPlan, lastRead: Record<string, string>, today: string, cap: number = SC_ADVISOR_MAX_PER_RUN): ScDueItem[] {
  if (!scAdvisorEnabled(plan) || !Array.isArray(plan.sc_due_items)) return [];
  const limit = Math.max(0, Math.min(cap, SC_ADVISOR_MAX_PER_RUN));
  const out: ScDueItem[] = [];
  const seen = new Set<string>();
  for (const raw of plan.sc_due_items) {
    if (out.length >= limit) break;
    if (!isRecord(raw)) continue;
    const itemid = idOf(raw.itemid);
    const l2catid = idOf(raw.l2catid);
    const l3catid = idOf(raw.l3catid);
    if (!itemid || !l2catid || !l3catid || seen.has(itemid)) continue;
    seen.add(itemid);
    const last = lastRead[itemid];
    if (last && daysBetween(last, today) < SC_ADVISOR_MIN_DAYS_BETWEEN_READS) continue;
    out.push({ itemid, l2catid, l3catid });
  }
  return out;
}

/** The VN week of a VN day: the Monday it starts on (YYYY-MM-DD). */
export function vnWeekOf(day: string): string {
  const at = Date.parse(`${day}T00:00:00Z`);
  const weekday = (new Date(at).getUTCDay() + 6) % 7; // Monday 0
  return new Date(at - weekday * 86_400_000).toISOString().slice(0, 10);
}

/** Top Từ Khóa is read when the server says the week has no stored read and this install stored none this VN week. */
export function keywordsDue(plan: ScAdvisorPlan, lastKeywordsWeek: string | undefined, today: string): boolean {
  return scAdvisorEnabled(plan) && plan.sc_keywords_due === true && lastKeywordsWeek !== vnWeekOf(today);
}

/** The Cạnh Tranh request's query (besides the session params the page adds). */
export function competingParams(item: ScDueItem): Record<string, string> {
  return { itemid: item.itemid, l2catid: item.l2catid, l3catid: item.l3catid };
}

// -- the verdict on an answer --------------------------------------------------------------------------

export type ScVerdict =
  | { kind: "ok"; rows: Row[] }
  | { kind: "empty"; rows: Row[] }
  | { kind: "refused"; code: number; rows: Row[] }
  | { kind: "not_logged_in" }
  /** A passing failure (no answer, 429, 5xx, another 4xx, a body that is not a JSON object): retried at the next run, never drift. */
  | { kind: "transient"; reason: string }
  /** A well-formed JSON answer of another shape. `missing` names a field that is absent, `unexpected` one of another type. */
  | { kind: "drift"; reason: string; missing: boolean };

const drift = (reason: string, missing = false): ScVerdict => ({ kind: "drift", reason, missing });
const absent = (value: unknown): boolean => value === undefined || value === null;

/**
 * The envelope (F2): 401 / 403 or mydata's "not login" is not logged in (C5); no answer, 429, 5xx, another 4xx or a body
 * that is not a JSON object is transient; then refused (marker), empty (marker) or the `result` to map. Only a JSON object
 * of another shape is drift.
 */
function envelope(status: number, body: unknown, marker: (code: number) => Row): ScVerdict | { result: unknown[] } {
  if (status === 401 || status === 403) return { kind: "not_logged_in" };
  if (status === 0) return { kind: "transient", reason: "no_answer" };
  if (status < 200 || status >= 300) return { kind: "transient", reason: `http_${status}` };
  if (!isRecord(body)) return { kind: "transient", reason: "not_json" };
  const code = body.code;
  if (typeof code !== "number" || !Number.isInteger(code)) return drift("code", absent(code));
  if (code === SC_NOT_LOGIN_CODE) return { kind: "not_logged_in" };
  // a refused read is keyed on the code only, never on the shape of `result`
  if (code !== 0) return { kind: "refused", code, rows: [marker(code)] };
  // the empty answer was never captured: [], null and a missing key are each read as empty, explicitly
  if (!("result" in body) || body.result === null || (Array.isArray(body.result) && body.result.length === 0)) {
    return { kind: "empty", rows: [marker(0)] };
  }
  if (!Array.isArray(body.result)) return drift("result");
  return { result: body.result };
}

/** The server's ceiling on SC_COUNT and SC_MICRO_PRICE (schemas.py `le=10**15`). */
const SC_VALUE_MAX = 10 ** 15;

/**
 * An optional count: absent stays absent; a non-negative integer is kept; one above the server's ceiling is left out
 * (stored NULL, F6: the server would refuse the whole post); anything else is drift (null).
 */
function count(value: unknown): number | undefined | null {
  if (value === undefined || value === null) return undefined;
  if (typeof value !== "number" || !Number.isInteger(value) || value < 0) return null;
  return value <= SC_VALUE_MAX ? value : undefined;
}

/** Top Từ Khóa's answer: one row per keyword (rank within its category), or a marker; drift on another shape. */
export function topKeywordsVerdict(status: number, body: unknown): ScVerdict {
  const head = envelope(status, body, (code) => ({ code }));
  if (!("result" in head)) return head;
  const rows: Row[] = [];
  for (const cat of head.result.slice(0, SC_MAX_CATEGORIES)) {
    if (!isRecord(cat)) return drift("category");
    const l1 = idOf(cat.l1_cat_id);
    if (!l1) return drift("l1_cat_id", absent(cat.l1_cat_id));
    if (cat.l1_cat_name !== undefined && cat.l1_cat_name !== null && typeof cat.l1_cat_name !== "string") return drift("l1_cat_name");
    if (!Array.isArray(cat.items)) return drift("items", absent(cat.items));
    const title = typeof cat.l1_cat_name === "string" ? cat.l1_cat_name.slice(0, 200) : undefined;
    let rank = 0;
    for (const item of cat.items.slice(0, SC_MAX_KEYWORDS_PER_CATEGORY)) {
      if (!isRecord(item)) return drift("item");
      if (typeof item.keyword !== "string" || item.keyword.trim() === "") return drift("keyword", absent(item.keyword));
      const searchCnt = count(item.search_cnt);
      if (searchCnt === null) return drift("search_cnt");
      let score: number | undefined;
      if (item.score !== undefined && item.score !== null) {
        if (typeof item.score !== "number" || !Number.isFinite(item.score) || item.score < 0 || item.score > 100) return drift("score");
        score = item.score;
      }
      rank += 1;
      rows.push({
        code: 0,
        l1_cat_id: l1,
        ...(title !== undefined ? { l1_cat_title: title } : {}),
        rank,
        keyword: item.keyword.slice(0, 200),
        ...(searchCnt !== undefined ? { search_cnt: searchCnt } : {}),
        ...(score !== undefined ? { score } : {}),
      });
    }
  }
  return rows.length > 0 ? { kind: "ok", rows } : { kind: "empty", rows: [{ code: 0 }] };
}

const IMAGE_HASH = /^[0-9A-Za-z_-]{8,100}$/;

/** Cạnh Tranh's answer for one own product: its matches (at most 5), or its one marker row; drift on another shape. */
export function competingVerdict(item: ScDueItem, status: number, body: unknown): ScVerdict {
  const request = { own_itemid: item.itemid, l2catid: item.l2catid, l3catid: item.l3catid };
  const head = envelope(status, body, (code) => ({ ...request, code }));
  if (!("result" in head)) return head;
  const rows: Row[] = [];
  for (const match of head.result.slice(0, SC_MAX_MATCHES)) {
    if (!isRecord(match)) return drift("match");
    const shopid = idOf(match.shopid);
    const itemid = idOf(match.itemid);
    if (!shopid) return drift("shopid", absent(match.shopid));
    if (!itemid) return drift("itemid", absent(match.itemid));
    const row: Row = { ...request, code: 0, shopid, itemid };
    if (match.title !== undefined && match.title !== null) {
      if (typeof match.title !== "string") return drift("title");
      row.title = match.title.slice(0, 500);
    }
    if (match.image !== undefined && match.image !== null) {
      // a hash, never a URL
      if (typeof match.image !== "string" || !IMAGE_HASH.test(match.image)) return drift("image");
      row.image = match.image;
    }
    for (const field of ["price", "price_min", "price_max", "units_sold"] as const) {
      const value = count(match[field]);
      if (value === null) return drift(field);
      if (value !== undefined) row[field] = value;
    }
    // F6: the server refuses a range with price_min above price_max: both are left out (NULL), the match is kept
    if (typeof row.price_min === "number" && typeof row.price_max === "number" && row.price_min > row.price_max) {
      delete row.price_min;
      delete row.price_max;
    }
    rows.push(row);
  }
  return { kind: "ok", rows };
}

// -- the post ---------------------------------------------------------------------------------------------

/** The post body: the rows as read, dated by the VN day of the read (`period.start == period.end`, granularity period). */
export function scPostBody(rows: Row[], capturedAt: number, version: string): IngestBody {
  const day = gmt7Date(Math.floor(capturedAt / 1000));
  return {
    source: "extension",
    source_version: version,
    captured_at: new Date(capturedAt).toISOString(),
    period: { start: day, end: day, granularity: "period" },
    order_type: null,
    rows,
  };
}

// -- the page request (the hook sends it from Phân tích bán hàng with the session params it learned) ---------

/** The drift report's body parts (POST /v1/ingest/status, the server's DriftReport): the drifted field by name. */
export function scDriftDetail(verdict: { reason: string; missing: boolean }): { unexpected: string[]; missing: string[] } {
  return verdict.missing ? { unexpected: [], missing: [verdict.reason] } : { unexpected: [verdict.reason], missing: [] };
}

/** One advisor GET as the service worker asks the page hook for it (relayed by the content script). */
export interface ScAdvisorRequest {
  id: string;
  endpoint: ScAdvisorEndpoint;
  params: Record<string, string>;
}

/** The only query keys each read may carry (besides the session params): Top Từ Khóa none, Cạnh Tranh the own item's ids. */
const ADVISOR_PARAMS: Record<ScAdvisorEndpoint, readonly string[]> = { top_keywords: [], competing: ["itemid", "l2catid", "l3catid"] };

/** A well-formed advisor request: a known read, exactly its query keys, digit ids, a short request id. Anything else is dropped. */
export function isScAdvisorRequest(value: unknown): value is ScAdvisorRequest {
  if (!isRecord(value) || typeof value.id !== "string" || !/^[A-Za-z0-9_-]{1,40}$/.test(value.id)) return false;
  if (typeof value.endpoint !== "string" || !Object.hasOwn(SC_ADVISOR_ENDPOINTS, value.endpoint) || !isRecord(value.params)) return false;
  const wanted = ADVISOR_PARAMS[value.endpoint as ScAdvisorEndpoint];
  const keys = Object.keys(value.params);
  return keys.length === wanted.length && wanted.every((key) => typeof (value.params as Record<string, unknown>)[key] === "string" && DIGITS.test((value.params as Record<string, string>)[key] as string));
}

/** The URL the hook sends: the read's path, its query and the session params the page itself used (never invented). */
export function scAdvisorRequestUrl(origin: string, request: ScAdvisorRequest, session: Record<string, string>): string {
  const query = new URLSearchParams({ ...request.params, ...session });
  return `${origin}${SC_ADVISOR_ENDPOINTS[request.endpoint]}?${query.toString()}`;
}
