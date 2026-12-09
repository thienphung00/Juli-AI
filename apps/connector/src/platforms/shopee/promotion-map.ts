// Phân tích bán hàng › Khuyến mãi (Connector 0.3.29, F4.7): the per-programme performance list of
// one finished day -> `promotion_daily` (one row per promotion type and day, plus Shopee's "Tất cả"
// total, the file import's field names: services/ingest/schemas.py ShopeePromotionDailyRow) and a
// `promotions` snapshot of the programmes that had orders (terms only).
//
// Captured 2026-11-19: GET /api/mydata/marketing/new-discount/performance-list/
//   ?start_time=<day start>&end_time=<start+86400>&period=day&promotion_type=1&order_type=<placed|confirmed>
// -> {code: 0, result: [{promotion_id, promotion_name, promotion_type, status, create_time,
//    start_time, end_time, units, orders, buyers, sales, sales_per_buyer}]}; result is null on a day
//    with no promotion orders (an empty day: posted as zeros, not an error). promotion_type 1 asks
//    for every type in one answer (2 shop programmes, 3 combo, 4 add-on deal: unconfirmed).
// The backend keys a daily row by (date, promo_type), so programmes of one type are summed; a type
// the backend does not know (SHOPEE_PROMO_TYPES) only counts in the total.

import { type Mapped, type Row } from "./map";
import { ENDPOINTS } from "./endpoints";

/** Shopee's numeric promotion_type -> the file import's promotion type. */
export const PROMO_TYPE_LABELS: Record<number, string> = {
  2: "Chương Trình Khuyến Mãi",
  3: "Combo Khuyến Mãi",
  4: "Mua Kèm Deal Sốc",
};
export const PROMO_TYPE_ALL = "Tất cả";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function nonNeg(value: unknown): number | undefined {
  const n = typeof value === "number" ? value : typeof value === "string" && value.trim() !== "" ? Number(value) : NaN;
  return Number.isFinite(n) && n >= 0 ? n : undefined;
}

/** Seller Centre's wall clock (GMT+7), no zone suffix, from unix seconds / ms. */
function wallClock(value: unknown): string | undefined {
  const n = nonNeg(value);
  if (n === undefined || n <= 0) return undefined;
  const seconds = n > 1e12 ? Math.floor(n / 1000) : n;
  return new Date((seconds + 7 * 3600) * 1000).toISOString().slice(0, 19);
}

interface Totals {
  sales: number;
  orders: number;
  units: number;
  buyers: number;
}
const zero = (): Totals => ({ sales: 0, orders: 0, units: 0, buyers: 0 });

function rowOf(date: string, promoType: string, t: Totals): Row {
  const row: Row = { date, promo_type: promoType, sales: t.sales, orders: t.orders, units: t.units, buyers: t.buyers };
  if (t.buyers > 0) row.sales_per_buyer = Math.round((t.sales / t.buyers) * 100) / 100;
  return row;
}

/** One answer of the performance list (one day, one order type) -> its posts; [] when it is not data. */
export function mapPromotionDailyAnswer(body: unknown, date: string, params: URLSearchParams): Mapped[] {
  if (!isRecord(body)) return [];
  const code = "code" in body ? body.code : body.error;
  if (code !== undefined && code !== null && code !== 0 && code !== "0") return [];
  if (params.get("promotion_type") !== "1") return []; // a single-type answer is not the day's total
  const orderType = params.get("order_type") === "placed" ? "placed" : params.get("order_type") === "confirmed" ? "confirmed" : null;
  if (orderType === null) return [];
  const result = body.result;
  if (result !== null && result !== undefined && !Array.isArray(result)) return [];
  const programmes = (Array.isArray(result) ? result : []).filter(isRecord);
  const total = zero();
  const byType = new Map<string, Totals>();
  for (const programme of programmes) {
    const t: Totals = {
      sales: nonNeg(programme.sales) ?? 0,
      orders: nonNeg(programme.orders) ?? 0,
      units: nonNeg(programme.units) ?? 0,
      buyers: nonNeg(programme.buyers) ?? 0,
    };
    for (const key of Object.keys(total) as (keyof Totals)[]) total[key] += t[key];
    const label = PROMO_TYPE_LABELS[Number(programme.promotion_type)];
    if (label) {
      const own = byType.get(label) ?? zero();
      for (const key of Object.keys(own) as (keyof Totals)[]) own[key] += t[key];
      byType.set(label, own);
    }
  }
  const daily: Mapped = {
    dataset: "promotion_daily",
    endpoint: ENDPOINTS.promotion_daily,
    date,
    orderType,
    rows: [rowOf(date, PROMO_TYPE_ALL, total), ...[...byType.entries()].map(([label, t]) => rowOf(date, label, t))],
    drift: null,
  };
  const posts: Mapped[] = [daily];
  // batch 8 (0.3.40, A7): the same answer per programme, under Shopee's raw promotion_type id
  const perProgramme = programmeRows(programmes, date);
  if (perProgramme.length > 0) {
    posts.push({ dataset: "promotion_programme_daily", endpoint: ENDPOINTS.promotion_daily, date, orderType, rows: perProgramme, drift: null });
  }
  // the programme snapshot: once per day (the placed answer), known types only, terms without numbers
  if (orderType === "placed") {
    const seen = new Map<string, number>();
    const rows: Row[] = [];
    for (const programme of programmes) {
      const label = PROMO_TYPE_LABELS[Number(programme.promotion_type)];
      const name = typeof programme.promotion_name === "string" ? programme.promotion_name.trim().slice(0, 255) : "";
      const startsAt = wallClock(programme.start_time);
      if (!label || !name || !startsAt) continue;
      const base = `${label}|${name}|${startsAt}`;
      const ordinal = seen.get(base) ?? 0;
      seen.set(base, ordinal + 1);
      const row: Row = { program_name: name, promo_type: label, starts_at: startsAt, ordinal };
      const endsAt = wallClock(programme.end_time);
      if (endsAt) row.ends_at = endsAt;
      rows.push(row);
    }
    if (rows.length > 0) {
      posts.push({ dataset: "promotions", endpoint: ENDPOINTS.promotion_daily, date, periodStart: date, orderType: null, granularity: "period", rows, drift: null });
    }
  }
  return posts;
}

// -- per programme (batch 8, Connector 0.3.40, A7) ------------------------------------------------
//
// The performance list above already answers per programme; `promotion_programme_daily` posts each row
// with the answer's own field names (capture 2026-11-19, shapes only). `promotion_type` stays Shopee's
// raw id: 2 = shop programme and 3 = combo are confirmed, 4 (add-on deal?) is NOT, so no label is given.

/** Shopee's ids are digits; a number or a digit string is kept as a string (never a float). */
function idOf(value: unknown): string | undefined {
  if (typeof value === "number" && Number.isSafeInteger(value) && value >= 0) return String(value);
  if (typeof value === "string" && /^[0-9]{1,32}$/.test(value.trim())) return value.trim();
  return undefined;
}

function programmeRows(programmes: Record<string, unknown>[], date: string): Row[] {
  const rows: Row[] = [];
  const seen = new Set<string>();
  for (const programme of programmes) {
    const id = idOf(programme.promotion_id);
    const type = nonNeg(programme.promotion_type);
    if (id === undefined || type === undefined || !Number.isInteger(type) || seen.has(id)) continue;
    seen.add(id);
    const row: Row = { date, promotion_id: id, promotion_type: type };
    for (const key of ["sales", "orders", "units", "buyers"]) row[key] = nonNeg(programme[key]) ?? 0;
    const perBuyer = nonNeg(programme.sales_per_buyer);
    if (perBuyer !== undefined) row.sales_per_buyer = perBuyer;
    const name = typeof programme.promotion_name === "string" ? programme.promotion_name.trim().slice(0, 255) : "";
    if (name) row.promotion_name = name;
    for (const key of ["start_time", "end_time"]) {
      const at = nonNeg(programme[key]);
      if (at !== undefined && Number.isInteger(at)) row[key] = at;
    }
    rows.push(row);
  }
  return rows;
}

// -- Flash Sale (Connector 0.3.30, F6.4) ----------------------------------------------------------
//
// Captured 2026-11-19: GET /api/mydata/marketing/flash-sale/key-metrics/
//   ?start_time=<day start>&end_time=<start+86400>&period=day&order_type=<placed|confirmed|paid>
// -> {code: 0, result: {sales, orders, buyers, sales_per_buyer, product_impression, product_clicks,
//    reminder_clicks, conversion_rate}}, each {value, chain_ratio, points[24]}: only `value` is kept.
// A day with no flash sale answers {code: 40001, msg: "err:no campaign, ..."}: an EMPTY day (a zero
// row), never an error or drift. The row is a promotion_daily row, promo_type "Flash Sale"; the
// metrics the file import has no column for stay in `extra`.

export const PROMO_TYPE_FLASH = "Flash Sale";

/** Seller Centre's answer for a day with no flash sale (code 40001, "no campaign"). */
export function isNoCampaign(body: unknown): boolean {
  return isRecord(body) && Number(body.code) === 40001 && /no campaign/i.test(String(body.msg ?? body.message ?? ""));
}

function metricValue(result: Record<string, unknown>, key: string): number | undefined {
  const metric = result[key];
  return nonNeg(isRecord(metric) ? metric.value : metric);
}

/** One answer of the flash sale key metrics (one day, one order type) -> its post; [] when it is not data. */
export function mapFlashSaleAnswer(body: unknown, date: string, params: URLSearchParams): Mapped[] {
  if (!isRecord(body)) return [];
  const orderType = params.get("order_type") === "placed" ? "placed" : params.get("order_type") === "confirmed" ? "confirmed" : null;
  if (orderType === null) return [];
  const empty = isNoCampaign(body);
  if (!empty) {
    const code = "code" in body ? body.code : body.error;
    if (code !== undefined && code !== null && code !== 0 && code !== "0") return [];
  }
  const result = empty ? {} : body.result;
  if (!isRecord(result)) return [];
  const row: Row = { date, promo_type: PROMO_TYPE_FLASH };
  for (const key of ["sales", "orders", "buyers"]) row[key] = metricValue(result, key) ?? 0;
  const perBuyer = metricValue(result, "sales_per_buyer");
  if (perBuyer !== undefined) row.sales_per_buyer = perBuyer;
  else if ((row.buyers as number) > 0) row.sales_per_buyer = Math.round(((row.sales as number) / (row.buyers as number)) * 100) / 100;
  const extra: Row = {};
  for (const key of ["product_impression", "product_clicks", "reminder_clicks", "conversion_rate"]) {
    const value = metricValue(result, key);
    if (value !== undefined) extra[key] = value;
  }
  if (Object.keys(extra).length > 0) row.extra = extra;
  return [{ dataset: "promotion_daily", endpoint: ENDPOINTS.flash_sale, date, orderType, rows: [row], drift: null }];
}

// -- Flash Sale per slot (batch 8, Connector 0.3.40, A7) ------------------------------------------
//
// Captured 2026-11-19 (shapes only): GET /api/mydata/v2/marketing/flash-sale/overview/
//   ?page_size=10&page_offset=1&sort_by=end_day.desc&order_type=placed
// -> {code: 0, result: {total, items: [{flash_sale_id, start_day, end_day, sales, orders, units, buyers,
//    sales_per_buyer, product_impression, product_clicks, reminder_clicks, conversion_rate}]}}
// One row per slot (flash_sale_id), posted on the slot's start day (`flash_sale_slot_daily`, placed
// orders: the only order type captured). The capture does not show start_day's type: unix seconds /
// ms and a "YYYY-MM-DD" / "YYYYMMDD" string are read; anything else leaves the slot out (no guess).

export const FLASH_SALE_SLOT_PARAMS = { page_size: "10", page_offset: "1", sort_by: "end_day.desc", order_type: "placed" } as const;

function slotDay(value: unknown): string | undefined {
  if (typeof value === "string") {
    const text = value.trim();
    const iso = /^(\d{4})-(\d{2})-(\d{2})$/.exec(text) ?? /^(\d{4})(\d{2})(\d{2})$/.exec(text);
    if (iso) return `${iso[1]}-${iso[2]}-${iso[3]}`;
    if (!/^\d{10,13}$/.test(text)) return undefined;
  }
  const clock = wallClock(value);
  return clock ? clock.slice(0, 10) : undefined;
}

/** The flash sale overview list (one page) -> one post per slot start day; [] when it is not data. */
export function mapFlashSaleSlots(body: unknown): Mapped[] {
  if (!isRecord(body)) return [];
  const code = "code" in body ? body.code : body.error;
  if (code !== undefined && code !== null && code !== 0 && code !== "0") return [];
  const result = body.result;
  if (!isRecord(result) || !Array.isArray(result.items)) return [];
  const byDay = new Map<string, Row[]>();
  const seen = new Set<string>();
  for (const item of result.items.filter(isRecord)) {
    const id = idOf(item.flash_sale_id);
    const day = slotDay(item.start_day);
    if (id === undefined || day === undefined) continue;
    if (seen.has(id)) continue;
    seen.add(id);
    const row: Row = { date: day, flash_sale_id: id };
    for (const key of ["sales", "orders", "units", "buyers"]) row[key] = nonNeg(item[key]) ?? 0;
    for (const key of ["sales_per_buyer", "product_impression", "product_clicks", "reminder_clicks", "conversion_rate"]) {
      const value = nonNeg(item[key]);
      if (value !== undefined) row[key] = value;
    }
    const end = slotDay(item.end_day);
    if (end) row.end_day = end;
    byDay.set(day, [...(byDay.get(day) ?? []), row]);
  }
  const posts: Mapped[] = [...byDay.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([date, rows]) => ({ dataset: "flash_sale_slot_daily", endpoint: FLASH_SALE_SLOTS_PATH, date, orderType: "placed", rows, drift: null }));
  return posts;
}

export const FLASH_SALE_SLOTS_PATH = "/api/mydata/v2/marketing/flash-sale/overview/";

// -- Flash Sale per product, Voucher per voucher (batch 8, Connector 0.3.40, A7) ------------------
//
// Captured 2026-12-09 (shapes only, sc-voucher-flashsale-2026-12-09):
//   GET /api/mydata/v3/marketing/flash-sale-details/product-ranking/?promotion_id=<flash_sale_id>&order_type=placed
//   -> {code: 0, result: [{sequence, item_id, item_name, sku, parent_sku, image, status, campaign_stock,
//      discount_price, orders, units, sales, reminder_clicks, product_impression, product_clicks, deleted,
//      models: [{model_id, model_name, sku, parent_sku, campaign_stock, discount_price, orders, units, sales}]}]}
//   GET /api/mydata/marketing/voucher/performance/?start_time=<day start>&end_time=<start+86400>&period=day&order_type=<..>
//   -> {code: 0, result: [{promotion_id, voucher_name, voucher_code, creator_type, voucher_type, reward_type,
//      funding_type, status, create_time, start_time, end_time, buyers, sales, sales_per_buyer, claims, orders,
//      usage_rate, cost, units, shopee_contribution, seller_contribution, rovi, new_followers, viewers,
//      follower_contribution, claim_rate}]}; end = start + 86399 is refused (code 10006).
// -1000000 in a number column is Seller Centre's "not available": sent as null, never as a number.

export const FLASH_SALE_RANKING_PATH = "/api/mydata/v3/marketing/flash-sale-details/product-ranking/";
export const VOUCHER_PERFORMANCE_PATH = "/api/mydata/marketing/voucher/performance/";
/** Seller Centre's "not available" number (voucher contributions). */
export const SC_NOT_AVAILABLE = -1_000_000;
/** Overview pages read at most per job (10 slots a page, newest end day first). */
export const FLASH_SALE_SLOT_PAGES_MAX = 15;
/** Product rankings read at most per job (oldest unread first after the live / just-ended ones). */
export const FLASH_SALE_RANKINGS_PER_JOB = 10;
/** batch 8 (G8): the most one Flash Sale pass spends (overview pages + rankings); one pass per run. */
export const FLASH_PASS_COST = FLASH_SALE_SLOT_PAGES_MAX + FLASH_SALE_RANKINGS_PER_JOB;
/** Slot ids whose ranking was read settled, kept per install. */
export const FLASH_SALE_READ_KEPT = 300;

const DAY_S = 86_400;

function gmt7DayOf(ms: number): string {
  return new Date(ms + 7 * 3_600_000).toISOString().slice(0, 10);
}

function dayBefore(day: string): string {
  return new Date(Date.parse(`${day}T00:00:00Z`) - DAY_S * 1000).toISOString().slice(0, 10);
}

/**
 * A4 (the backend's read_days.settled_through): the last day a read at `capturedAt` reads settled,
 * i.e. its day closed (GMT+7) at least 24 h before the read.
 */
export function settledThrough(capturedAt: number): string {
  return dayBefore(gmt7DayOf(capturedAt - DAY_S * 1000));
}

/** The voucher list query of one finished day (end = start + 86400 exactly). */
export function voucherPerformanceParams(dayStart: number, orderType: "placed" | "confirmed"): Record<string, string> {
  return { start_time: String(dayStart), end_time: String(dayStart + DAY_S), period: "day", order_type: orderType };
}

function numberOrNull(value: unknown): number | null | undefined {
  if (value === null || value === undefined || value === "") return undefined;
  const n = typeof value === "number" ? value : typeof value === "string" ? Number(value) : Number.NaN;
  if (!Number.isFinite(n)) return undefined;
  if (n === SC_NOT_AVAILABLE) return null;
  return n >= 0 ? n : undefined;
}

function codeOf(value: unknown): string | undefined {
  if (typeof value === "number" && Number.isFinite(value)) return String(value);
  if (typeof value === "string" && value.trim() !== "") return value.trim().slice(0, 32);
  return undefined;
}

function text(value: unknown, max: number): string | undefined {
  return typeof value === "string" && value.trim() !== "" ? value.trim().slice(0, max) : undefined;
}

const VOUCHER_NUMBERS = [
  "buyers",
  "sales",
  "sales_per_buyer",
  "claims",
  "orders",
  "usage_rate",
  "cost",
  "units",
  "shopee_contribution",
  "seller_contribution",
  "rovi",
  "new_followers",
  "viewers",
  "follower_contribution",
  "claim_rate",
] as const;

/** One voucher list answer (one finished day, one order type) -> its `voucher_daily` post; [] when not data or empty. */
export function mapVoucherPerformance(body: unknown, date: string, params: URLSearchParams): Mapped[] {
  if (!isRecord(body)) return [];
  const code = "code" in body ? body.code : body.error;
  if (code !== undefined && code !== null && code !== 0 && code !== "0") return [];
  const orderType = params.get("order_type") === "placed" ? "placed" : params.get("order_type") === "confirmed" ? "confirmed" : null;
  if (orderType === null || params.get("period") !== "day") return [];
  if (Number(params.get("end_time")) - Number(params.get("start_time")) !== DAY_S) return [];
  const list = Array.isArray(body.result) ? body.result.filter(isRecord) : [];
  const rows: Row[] = [];
  const seen = new Set<string>();
  for (const voucher of list) {
    const id = idOf(voucher.promotion_id);
    if (id === undefined || seen.has(id)) continue;
    seen.add(id);
    const row: Row = { date, promotion_id: id };
    const name = text(voucher.voucher_name, 255);
    if (name) row.voucher_name = name;
    const voucherCode = text(voucher.voucher_code, 64);
    if (voucherCode) row.voucher_code = voucherCode;
    for (const key of ["creator_type", "voucher_type", "reward_type", "funding_type", "status"]) {
      const value = codeOf(voucher[key]);
      if (value !== undefined) row[key] = value;
    }
    for (const key of ["create_time", "start_time", "end_time"]) {
      const at = nonNeg(voucher[key]);
      if (at !== undefined && Number.isInteger(at)) row[key] = at;
    }
    for (const key of VOUCHER_NUMBERS) {
      const value = numberOrNull(voucher[key]);
      if (value !== undefined) row[key] = value;
    }
    rows.push(row);
  }
  if (rows.length === 0) return [];
  return [{ dataset: "voucher_daily", endpoint: VOUCHER_PERFORMANCE_PATH, date, orderType, rows, drift: null }];
}

/** A slot of the overview list: its id and days. */
export interface FlashSlot {
  id: string;
  start: string;
  end?: string;
}

/** The slots of one overview page answer (in page order); [] when it is not data. */
export function flashSlotsOf(body: unknown): FlashSlot[] {
  if (!isRecord(body) || !isRecord(body.result) || !Array.isArray(body.result.items)) return [];
  const code = body.code;
  if (code !== undefined && code !== null && code !== 0 && code !== "0") return [];
  const out: FlashSlot[] = [];
  for (const item of body.result.items.filter(isRecord)) {
    const id = idOf(item.flash_sale_id);
    const start = slotDay(item.start_day);
    if (id === undefined || start === undefined) continue;
    const end = slotDay(item.end_day);
    out.push(end ? { id, start, end } : { id, start });
  }
  return out;
}

/**
 * The slots whose product ranking this job reads: every slot not yet read settled, live and
 * just-ended ones first (the A4 closed-day rule: a slot is read again until a read lands at least
 * 24 h after its end day closed), at most `cap`.
 */
export function slotsToRank(slots: FlashSlot[], settled: ReadonlySet<string>, cap = FLASH_SALE_RANKINGS_PER_JOB): FlashSlot[] {
  const seen = new Set<string>();
  return slots.filter((slot) => !settled.has(slot.id) && !seen.has(slot.id) && seen.add(slot.id)).slice(0, cap);
}

/** One product-ranking answer -> its `flash_sale_product_daily` post (the slot's start day); [] when not data. */
export function mapFlashSaleProducts(body: unknown, slot: FlashSlot): Mapped[] {
  if (!isRecord(body)) return [];
  const code = "code" in body ? body.code : body.error;
  if (code !== undefined && code !== null && code !== 0 && code !== "0") return [];
  if (!Array.isArray(body.result)) return [];
  const rows: Row[] = [];
  const seen = new Set<string>();
  const base = (entry: Record<string, unknown>, row: Row) => {
    for (const key of ["sku", "parent_sku"]) {
      const value = text(entry[key], 100);
      if (value) row[key] = value;
    }
    for (const key of ["campaign_stock", "discount_price", "orders", "units", "sales"]) {
      const value = nonNeg(entry[key]);
      if (value !== undefined) row[key] = value;
    }
  };
  for (const product of body.result.filter(isRecord)) {
    const itemId = idOf(product.item_id);
    if (itemId === undefined || seen.has(itemId)) continue;
    seen.add(itemId);
    const row: Row = { date: slot.start, flash_sale_id: slot.id, item_id: itemId };
    if (slot.end) row.end_day = slot.end;
    const sequence = nonNeg(product.sequence);
    if (sequence !== undefined && Number.isInteger(sequence)) row.sequence = sequence;
    const name = text(product.item_name, 255);
    if (name) row.item_name = name;
    const status = codeOf(product.status);
    if (status !== undefined) row.status = status;
    if (typeof product.deleted === "boolean") row.deleted = product.deleted;
    base(product, row);
    for (const key of ["reminder_clicks", "product_impression", "product_clicks"]) {
      const value = nonNeg(product[key]);
      if (value !== undefined) row[key] = value;
    }
    rows.push(row);
    const models = Array.isArray(product.models) ? product.models.filter(isRecord) : [];
    const modelSeen = new Set<string>();
    for (const model of models) {
      const modelId = idOf(model.model_id);
      if (modelId === undefined || modelSeen.has(modelId)) continue;
      modelSeen.add(modelId);
      const modelRow: Row = { date: slot.start, flash_sale_id: slot.id, item_id: itemId, model_id: modelId };
      if (slot.end) modelRow.end_day = slot.end;
      const modelName = text(model.model_name, 255);
      if (modelName) modelRow.model_name = modelName;
      base(model, modelRow);
      rows.push(modelRow);
    }
  }
  return [{ dataset: "flash_sale_product_daily", endpoint: FLASH_SALE_RANKING_PATH, date: slot.start, orderType: "placed", rows, drift: null }];
}

/** The slot ids whose ranking answer in `responses` was read settled (A4): kept, never read again. */
export function settledRankings(responses: readonly { endpoint: string; status: number; body: unknown; capturedAt: number; flashSlot?: FlashSlot }[]): string[] {
  return responses
    .filter((r) => r.endpoint === "flash_sale_ranking" && r.flashSlot && r.status === 200 && isRecord(r.body) && (r.body.code === 0 || r.body.code === "0") && Array.isArray(r.body.result))
    .filter((r) => {
      const slot = r.flashSlot as FlashSlot;
      return (slot.end ?? slot.start) <= settledThrough(r.capturedAt);
    })
    .map((r) => (r.flashSlot as FlashSlot).id);
}
