// ShopeeAnalytics (SA) market reader, pure parts (ETL-I4, D601; ADR-126): which keywords to read,
// how to recognise and trim the market tool page's own /api/market/index.php answer, the verdict on
// it, and the post contract phase 2's gateway dataset mirrors.
//
// Shape from the 2026-12-23 logged-out capture
// (work/batch-1222-w4-market/evidence/sa-platform-capture-20261223.md):
//  - `{status, fetchedAt, proxyCached, data: {sanPham[20], mauPhanTich[200], toanCanh, topShop[10],
//    theoKy30Ngay, tuKhoa, phanTrang, ...}}`;
//  - every `sanPham` field is sent twice (camelCase and snake_case): the camelCase one is kept;
//  - prices are whole VND;
//  - null stays null; on an untracked row (daysTracked 0) priceMin / priceMax / priceCv are 0 for
//    "unknown" and are sent as null; a tracked row's 0 is real;
//  - no shop-type field: shopName is kept verbatim (its "(Cửa hàng chính hãng)" suffix included).
// A field not in the lists below never leaves the page (the privacy cut, as market.ts does).

import {
  MAX_PLAUSIBLE_PRICE_VND,
  SA_MARKET_API_PATH,
  SA_MARKET_DATASET,
  SA_MARKET_PAGE_PATH,
  SA_MAX_KEYWORDS_PER_RUN,
  SA_MAX_ROWS,
  SA_MIN_PLAUSIBLE_VND,
  SA_ORIGIN,
} from "./config";
import type { MarketPlan } from "./market";
import { gmt7Date } from "../../core/time";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

// -- the contract (ADR-126; phase 2's gateway dataset mirrors these types) ------------------------

/** One `sanPham` row: the camelCase fields only. A missing or unreadable value is null, never 0. */
export interface SaMarketRow {
  itemId: string | null;
  shopId: string | null;
  shopName: string | null;
  productName: string | null;
  productLink: string | null;
  catId: string | null;
  /** The page's `cat_l1` / `catL1` (level-1 category), as given. */
  catL1: string | number | null;
  imageUrl: string | null;
  /** Whole VND. */
  price: number | null;
  /** Whole VND; null on an untracked row (daysTracked 0). */
  priceMin: number | null;
  priceMax: number | null;
  /** Price variation; null on an untracked row. */
  priceCv: number | null;
  sold30d: number | null;
  sold7d: number | null;
  historicalSold: number | null;
  revenue30d: number | null;
  revenueAll: number | null;
  sales: number | null;
  salesWindow: string | null;
  rating: number | null;
  commissionRate: number | null;
  daysTracked: number | null;
  growth: number | null;
}

export interface SaMarketData {
  sanPham: SaMarketRow[];
  toanCanh: Record<string, unknown> | null;
  topShop: Record<string, unknown>[];
  tuKhoa: Record<string, unknown> | null;
  phanTrang: Record<string, unknown> | null;
}

export type SaOutcome = "ok" | "blocked" | "drift" | "error";

/** The body of one post per keyword to `POST /v1/ingest/shopee/shopeeanalytics_market` (phase 2). */
export interface SaMarketPost {
  dataset: typeof SA_MARKET_DATASET;
  keyword: string;
  /** The GMT+7 date of the Connector clock when the page answered. */
  collected_at: string;
  /** The same moment, ISO UTC. */
  captured_at: string;
  /** The Connector version. */
  source_version: string;
  outcome: SaOutcome;
  /** Why it was not `ok`: captcha | rate | unavailable | login | status | empty | not_json | <missing field> | price_scale | http_<n>. */
  reason?: string;
  /** The trimmed answer; null unless `ok` (a wall is never stored as zero demand). */
  data: SaMarketData | null;
}

/** Juli's keyword answer (`GET /v1/ingest/market/keywords`) with the SA switch (phase 2 adds it). */
export interface SaPlan extends MarketPlan {
  /** The server switch: anything but `true` (a missing field included) means off. */
  sa_enabled?: boolean;
  /** SA's own due list (Q240): the only keywords the SA run opens; missing or empty opens nothing. */
  sa_due_keywords?: string[];
}

/** The row's camelCase field -> its snake_case twin (read only when the camelCase copy is absent). */
const ROW_TWINS = {
  itemId: "item_id",
  shopId: "shop_id",
  shopName: "shop_name",
  productName: "product_name",
  productLink: "product_link",
  catId: "cat_id",
  catL1: "cat_l1",
  imageUrl: "image_url",
  price: "price",
  priceMin: "price_min",
  priceMax: "price_max",
  priceCv: "price_cv",
  sold30d: "sold_30d",
  sold7d: "sold_7d",
  historicalSold: "historical_sold",
  revenue30d: "revenue_30d",
  revenueAll: "revenue_all",
  sales: "sales",
  salesWindow: "sales_window",
  rating: "rating",
  commissionRate: "commission_rate",
  daysTracked: "days_tracked",
  growth: "growth",
} as const satisfies Record<keyof SaMarketRow, string>;

/** The row fields a post may carry (the allow list). */
export const SA_ROW_FIELDS = Object.keys(ROW_TWINS) as (keyof SaMarketRow)[];

const TOAN_CANH_KEYS = [
  "soSanPham",
  "soShop",
  "tongDoanhThu",
  "tongLuotBan",
  "giaTrungBinh",
  "giaThapNhat",
  "giaCaoNhat",
  "hhi",
  "diemDaiDuongXanh",
  "tyLeBanDuoc",
  "hoaHongTrungBinh",
  "hoaHongCaoNhat",
] as const;
const TOP_SHOP_KEYS = ["shop_id", "shop_name", "rv", "c"] as const;
const TU_KHOA_KEYS = ["goc", "chuanHoa", "mucKhop", "daNoiLong"] as const;
const PHAN_TRANG_KEYS = ["limit", "offset", "sapXep"] as const;
const TOP_SHOP_MAX = 10;

// -- the server switch and the keywords -----------------------------------------------------------

export function saEnabled(plan: SaPlan | null | undefined): boolean {
  return !!plan && plan.sa_enabled === true;
}

/**
 * The keywords to read today: exactly Juli's own SA due list (`sa_due_keywords`, Q240: the shop's
 * own seeds, weekly per keyword, never-read first), deduplicated, at most SA_MAX_KEYWORDS_PER_RUN.
 * A missing or empty list opens nothing: there is no local fallback. The Shopee `due_keywords`
 * list is NOT used: it belongs to the Shopee market reader, whose reads the same day would empty it.
 */
/** Case, Unicode form and spacing do not make a second keyword (as Juli's `fold`). */
function foldKeyword(keyword: string): string {
  return keyword.normalize("NFC").trim().toLowerCase().replace(/\s+/g, " ");
}

export function pickSaKeywords(plan: SaPlan): string[] {
  if (!saEnabled(plan) || !Array.isArray(plan.sa_due_keywords)) return [];
  const picked: string[] = [];
  const seen = new Set<string>();
  for (const raw of plan.sa_due_keywords) {
    const keyword = typeof raw === "string" ? raw.trim() : "";
    const key = foldKeyword(keyword);
    if (!keyword || keyword.length > 200 || seen.has(key)) continue;
    seen.add(key);
    picked.push(keyword);
    if (picked.length >= SA_MAX_KEYWORDS_PER_RUN) break;
  }
  return picked;
}

// -- the page -------------------------------------------------------------------------------------

/** The market tool page for a keyword (the only URL the SA run opens). */
export function saMarketPageUrl(keyword: string): string {
  return `${SA_ORIGIN}${SA_MARKET_PAGE_PATH}?keywords=${encodeURIComponent(keyword)}`;
}

/** Whether a URL is the page's own page-1 market call; the keyword it was for. */
export function saMarketCall(rawUrl: string): { keyword: string } | null {
  try {
    const url = new URL(rawUrl, SA_ORIGIN);
    if (url.origin !== SA_ORIGIN || url.pathname !== SA_MARKET_API_PATH) return null;
    const offset = url.searchParams.get("offset");
    if (offset !== null && Number(offset) !== 0) return null; // page 2+: not read
    const keyword = url.searchParams.get("q");
    return keyword ? { keyword } : null;
  } catch {
    return null;
  }
}

/** The tab's path is a login page or a challenge (bot check). */
export function saBlockedPath(pathname: string): "login" | "captcha" | null {
  if (/^\/cdn-cgi\//i.test(pathname) || /(^|\/)(captcha|challenge)(\/|$)/i.test(pathname)) return "captcha";
  if (/(^|\/)(login|signin|sign-in|dang-?nhap)(\/|$)/i.test(pathname)) return "login";
  return null;
}

// -- trimming -------------------------------------------------------------------------------------

function pick(source: Record<string, unknown>, keys: readonly string[]): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const key of keys) if (source[key] !== undefined) out[key] = scalar(source[key]);
  return out;
}

/** A JSON scalar is kept as given; an object / array value is dropped (null). */
function scalar(value: unknown): unknown {
  return value === null || ["string", "number", "boolean"].includes(typeof value) ? value : null;
}

function num(value: unknown): number | null {
  if (typeof value === "number") return Number.isFinite(value) ? value : null;
  if (typeof value === "string" && value.trim() !== "" && Number.isFinite(Number(value))) return Number(value);
  return null;
}

function id(value: unknown): string | null {
  if (typeof value === "number" && Number.isInteger(value) && value >= 0) return String(value);
  if (typeof value === "string" && /^\d{1,32}$/.test(value)) return value;
  return null;
}

function str(value: unknown, max: number): string | null {
  return typeof value === "string" && value !== "" ? value.slice(0, max) : null;
}

/** One row, camelCase first, snake_case twin when the camelCase copy is absent. */
function trimRow(raw: Record<string, unknown>): SaMarketRow {
  const get = (field: keyof SaMarketRow): unknown => (raw[field] !== undefined ? raw[field] : raw[ROW_TWINS[field]]);
  const catL1 = get("catL1");
  const row: SaMarketRow = {
    itemId: id(get("itemId")),
    shopId: id(get("shopId")),
    shopName: str(get("shopName"), 200),
    productName: str(get("productName"), 500),
    productLink: str(get("productLink"), 300),
    catId: id(get("catId")),
    catL1: typeof catL1 === "string" ? catL1.slice(0, 120) : typeof catL1 === "number" && Number.isFinite(catL1) ? catL1 : null,
    imageUrl: str(get("imageUrl"), 300),
    price: num(get("price")),
    priceMin: num(get("priceMin")),
    priceMax: num(get("priceMax")),
    priceCv: num(get("priceCv")),
    sold30d: num(get("sold30d")),
    sold7d: num(get("sold7d")),
    historicalSold: num(get("historicalSold")),
    revenue30d: num(get("revenue30d")),
    revenueAll: num(get("revenueAll")),
    sales: num(get("sales")),
    salesWindow: str(get("salesWindow"), 20),
    rating: num(get("rating")),
    commissionRate: num(get("commissionRate")),
    daysTracked: num(get("daysTracked")),
    growth: num(get("growth")),
  };
  if (row.daysTracked === 0) {
    // untracked: the page's 0 means "unknown" here, never a 0 d price
    row.priceMin = null;
    row.priceMax = null;
    row.priceCv = null;
  }
  return row;
}

function rowsOf(data: Record<string, unknown>): Record<string, unknown>[] | null {
  const rows = data.sanPham;
  return Array.isArray(rows) && rows.every(isRecord) ? (rows as Record<string, unknown>[]) : null;
}

/**
 * The page's answer cut down to the allowed fields, so nothing else (the 200-row sample, tracking,
 * any new field) leaves the page hook. Pure and idempotent; the hook and the background both call it.
 */
export function trimSaMarketBody(body: unknown): { status: unknown; data: SaMarketData | null } | null {
  if (!isRecord(body)) return null;
  const status = scalar(body.status);
  if (!isRecord(body.data)) return { status, data: null };
  const data = body.data;
  const rows = rowsOf(data);
  if (rows === null) return { status, data: null };
  return {
    status,
    data: {
      sanPham: rows.slice(0, SA_MAX_ROWS).map(trimRow),
      toanCanh: isRecord(data.toanCanh) ? pick(data.toanCanh, TOAN_CANH_KEYS) : null,
      topShop: Array.isArray(data.topShop) ? data.topShop.filter(isRecord).slice(0, TOP_SHOP_MAX).map((s) => pick(s, TOP_SHOP_KEYS)) : [],
      tuKhoa: isRecord(data.tuKhoa) ? pick(data.tuKhoa, TU_KHOA_KEYS) : null,
      phanTrang: isRecord(data.phanTrang) ? pick(data.phanTrang, PHAN_TRANG_KEYS) : null,
    },
  };
}

// -- the verdict ----------------------------------------------------------------------------------

function median(values: number[]): number {
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? (sorted[mid] as number) : ((sorted[mid - 1] as number) + (sorted[mid] as number)) / 2;
}

/**
 * HTTP status + body -> ok | blocked | drift | error, with the reason. A wall (403 / 429 / 503, a
 * 2xx answer that is not JSON, a non-`success` status, an empty product list) is `blocked`, never
 * zero demand; a JSON success answer of another shape is `drift`.
 */
export function classifySaAnswer(httpStatus: number, body: unknown): { outcome: SaOutcome; reason?: string } {
  if (httpStatus === 403) return { outcome: "blocked", reason: "captcha" };
  if (httpStatus === 429) return { outcome: "blocked", reason: "rate" };
  // F3: a 503 is the usual challenge / overload status: back off, never open the next tab against it
  if (httpStatus === 503) return { outcome: "blocked", reason: "unavailable" };
  if (httpStatus < 200 || httpStatus >= 300) return { outcome: "error", reason: `http_${httpStatus}` };
  // F3: a 2xx page that is not JSON is a wall page (HTML interstitial), not a changed answer shape
  if (!isRecord(body)) return { outcome: "blocked", reason: "not_json" };
  if (body.status !== "success") return { outcome: "blocked", reason: "status" };
  const data = isRecord(body.data) ? body.data : null;
  const rows = data ? rowsOf(data) : null;
  if (rows === null) return { outcome: "drift", reason: "sanPham" };
  if (rows.length === 0) return { outcome: "blocked", reason: "empty" };
  const trimmed = rows.slice(0, SA_MAX_ROWS).map(trimRow);
  for (const field of ["itemId", "productName", "price"] as const) {
    if (trimmed.some((row) => row[field] === null)) return { outcome: "drift", reason: `sanPham[].${field}` };
  }
  const prices = trimmed.map((row) => row.price as number);
  if (prices.some((p) => p > MAX_PLAUSIBLE_PRICE_VND) || median(prices) < SA_MIN_PLAUSIBLE_VND) {
    return { outcome: "drift", reason: "price_scale" };
  }
  return { outcome: "ok" };
}

/** The post for one keyword's page-1 answer; `data` only when the verdict is `ok`. */
export function buildSaMarketPost(input: {
  keyword: string;
  httpStatus: number;
  body: unknown;
  capturedAt: number;
  version: string;
}): SaMarketPost {
  const verdict = classifySaAnswer(input.httpStatus, input.body);
  const trimmed = verdict.outcome === "ok" ? trimSaMarketBody(input.body) : null;
  return blockedOrPost(input.keyword, input.capturedAt, input.version, verdict.outcome, verdict.reason, trimmed?.data ?? null);
}

/** A post with no answer to carry (a wall seen on the tab, not in an answer). */
export function saWallPost(keyword: string, capturedAt: number, version: string, reason: string): SaMarketPost {
  return blockedOrPost(keyword, capturedAt, version, "blocked", reason, null);
}

function blockedOrPost(
  keyword: string,
  capturedAt: number,
  version: string,
  outcome: SaOutcome,
  reason: string | undefined,
  data: SaMarketData | null,
): SaMarketPost {
  return {
    dataset: SA_MARKET_DATASET,
    keyword,
    collected_at: gmt7Date(Math.floor(capturedAt / 1000)),
    captured_at: new Date(capturedAt).toISOString(),
    source_version: version,
    outcome,
    ...(reason ? { reason } : {}),
    data: outcome === "ok" ? data : null,
  };
}
