// Pure mapping: one Seller Centre /api/mydata JSON response → one ingest post.
//
// Field names come from the 2026-10-12 recon (~/shopee-corpus/seller-centre-internal,
// notes 01–02). A response that is not exactly one finished GMT+7 day maps to
// nothing. Unexpected or missing fields are DRIFT: the dataset is reported and
// stopped instead of guessing (D31.4). Item-level schemas were not observed (empty
// lists); those mappers are provisional until the second recon (D31.6) and check
// only that each item has an id.

import { type Dataset, type MydataDataset, SHOPEE_NO_VALUE } from "./config";
import { ENDPOINTS } from "./endpoints";
import { singleDay } from "../../core/time";
import { mapFlashSaleAnswer, mapPromotionDailyAnswer } from "./promotion-map";

export { ENDPOINTS };

export type OrderType = "placed" | "paid" | "confirmed";
export type Row = Record<string, unknown>;

export type { Drift } from "../../core/ingest/client";
import type { Drift } from "../../core/ingest/client";

export interface Captured {
  url: string;
  body: unknown;
  capturedAt: number;
}

export interface Mapped {
  dataset: Dataset;
  endpoint: string;
  date: string;
  orderType: OrderType | null;
  rows: Row[];
  drift: Drift | null;
  /** The post's period shape: one GMT+7 day (default), or a one-day snapshot (`period`). */
  granularity?: "day" | "period";
  /** A `period` post that spans several days starts here (`date` is its last day). */
  periodStart?: string;
  /**
   * Shopee answered (a recognised, valid answer) with an empty list for this period: nothing to
   * post, but not the same as "not read" (Connector 0.3.15). Only the affiliate period mappers set it.
   */
  answeredEmpty?: boolean;
  /** 0.3.38 (contract 4): false = the day was cut short (budget stop, a list not read to its end); absent = whole. */
  complete?: boolean;
  /** 0.3.38 (contract 7): Shopee cannot answer this day (e.g. `empty_past_30`); nothing is posted, the tick reports it. */
  unavailable?: string;
  /**
   * batch-1205 (T7-2): a soft drift of this post, `soft_drift:<dataset>:<field>,<field>` (names only).
   * Logged by the Connector; the rows are still posted and nothing is sent to the server.
   */
  notice?: string;
  /**
   * 0.3.54 (D706, Q270): a soft drift reported to the server (`/v1/ingest/status`, `soft_drift`): names only. The
   * dataset is not stopped; a post with no rows posts nothing and its days stay holes.
   */
  softDrift?: Drift;
  /** 0.3.54: how many answers of the read were soft (the report's `soft_drift` count; default 1). */
  softDriftCount?: number;
}

export const L1_SOURCES = [
  "psd_label_product_card",
  "psd_label_seller_live",
  "psd_label_seller_video",
  "psd_label_affiliate",
  "psd_label_shopee_ads",
] as const;

/** `result.<key>.total.source` must be the enum the key stands for. */
const SOURCE_KEYS: Record<string, (typeof L1_SOURCES)[number]> = {
  product_card: "psd_label_product_card",
  live: "psd_label_seller_live",
  video: "psd_label_seller_video",
  affiliate: "psd_label_affiliate",
  paid_ads: "psd_label_shopee_ads",
};

const RATIO_FIELDS = [
  "sales_ratio",
  "orders_ratio",
  "product_clicks_ratio",
  "content_views_ratio",
  "video_views_ratio",
  "live_views_ratio",
  "product_impressions_ratio",
];
const COMMON_METRICS = [
  "sales",
  "orders",
  "units",
  "buyers",
  "product_clicks",
  "unique_product_clicks",
  "sales_per_order",
  "ctr",
  "product_clicks_to_orders_rate",
];
const SOURCE_METRICS: Record<string, string[]> = {
  product_card: [...COMMON_METRICS, "product_impressions", "unique_product_impressions"],
  live: [...COMMON_METRICS, "live_views", "live_viewers"],
  video: [...COMMON_METRICS, "video_views", "video_viewers"],
  affiliate: [...COMMON_METRICS, "content_views", "content_viewers"],
  paid_ads: [
    "sales",
    "orders",
    "units",
    "product_impressions",
    "product_clicks",
    "ads_expense",
    "ads_roas",
    "live_views",
    "video_views",
    "ctr",
    "conversion",
  ],
};
const SOURCE_REQUIRED: Record<string, string[]> = {
  product_card: ["sales", "orders", "product_impressions", "product_clicks"],
  live: ["sales", "orders"],
  video: ["sales", "orders"],
  affiliate: ["sales", "orders"],
  paid_ads: ["sales", "orders", "ads_expense"],
};
/** Every metric name the gateway's source-row model accepts. */
const SOURCE_ROW_FIELDS = new Set([
  ...COMMON_METRICS,
  "product_impressions",
  "unique_product_impressions",
  "live_views",
  "live_viewers",
  "video_views",
  "video_viewers",
  "content_views",
  "content_viewers",
  "ads_expense",
  "ads_roas",
  "conversion",
]);
const RATE_FIELDS = new Set([
  "ctr",
  "product_clicks_to_orders_rate",
  "conversion",
  "bounce_rate",
  "atc_rate",
  "conversion_rate",
  // SKU / item buyers' conversion (placed -> paid / confirmed): earlier placements over today's
  // placed buyers, so it can pass 1 (R0-sku-perf-invalid-rows)
  "placed_to_paid_buyers_rate",
  "placed_to_confirmed_buyers_rate",
]);
const SHOP_TRAFFIC_FIELDS = [
  "page_views",
  "avg_page_views",
  "avg_stay_time",
  "bounce_rate",
  "visitors",
  "new_visitors",
  "existing_visitors",
  "new_followers",
];
/**
 * R0.C3 (D468): the real traffic names of the product performance answer and the canonical field each one
 * sets. The backend holds the same list (`schemas.ITEM_PERFORMANCE_ALIASES`, `contracts/parity/connector_item_aliases.json`);
 * test/parity-backend.test.ts compares them.
 */
export const ITEM_PERFORMANCE_ALIASES: Readonly<Record<string, string>> = {
  add_to_cart_buyers: "atc_uv",
  add_to_cart_units: "atc_units",
  product_card_clicks: "product_clicks",
  product_card_impressions: "product_impressions",
  uv_to_add_to_cart_rate: "atc_rate",
};
const ITEM_PERFORMANCE_FIELDS: Record<string, string> = {
  ...ITEM_PERFORMANCE_ALIASES,
  sales: "sales",
  gmv: "sales",
  orders: "orders",
  order: "orders",
  units: "units",
  unit_num: "units",
  buyers: "buyers",
  product_impressions: "product_impressions",
  impressions: "product_impressions",
  product_clicks: "product_clicks",
  clicks: "product_clicks",
  ctr: "ctr",
  uv: "uv",
  product_visitors: "uv",
  pv: "pv",
  atc_uv: "atc_uv",
  atc_unit_num: "atc_units",
  atc_rate: "atc_rate",
  conversion_rate: "conversion_rate",
  order_conversion_rate: "conversion_rate",
};
const ID_FIELDS = ["item_id", "itemid", "product_id", "id"];
const NAME_FIELDS = ["item_name", "name", "product_name"];
const EXTRA_KEY = /^[A-Za-z0-9_.-]{1,64}$/;
const MAX_EXTRA = 60;

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** A metric value as a number, or undefined for absent / "-" / non-numeric. */
export function toNumber(value: unknown): number | undefined {
  if (value === SHOPEE_NO_VALUE) return undefined; // Shopee's "no value" placeholder, not a number
  if (typeof value === "number") return Number.isFinite(value) ? value : undefined;
  if (typeof value === "string" && value.trim() !== "" && value.trim() !== "-") {
    const parsed = Number(value);
    return Number.isFinite(parsed) && parsed !== SHOPEE_NO_VALUE ? parsed : undefined;
  }
  return undefined;
}

/** `hh:mm:ss` (as the UI shows it) or a number of seconds → seconds. */
export function toSeconds(value: unknown): number | undefined {
  if (typeof value === "string" && /^\d{1,3}:\d{2}:\d{2}$/.test(value)) {
    const [h, m, s] = value.split(":").map(Number);
    return (h ?? 0) * 3600 + (m ?? 0) * 60 + (s ?? 0);
  }
  return toNumber(value);
}

function extraValue(value: unknown): unknown {
  if (typeof value === "number") return Number.isFinite(value) ? value : undefined;
  if (typeof value === "boolean" || value === null) return value;
  if (typeof value === "string") return value.slice(0, 200);
  return undefined;
}

function addExtra(extra: Row, key: string, value: unknown): void {
  const kept = extraValue(value);
  if (kept === undefined || !EXTRA_KEY.test(key) || Object.keys(extra).length >= MAX_EXTRA) return;
  extra[key] = kept;
}

/**
 * The data part of a /api/mydata answer. Seller Centre's `{code, msg, result}` wrapper, and
 * (0.3.20) the same answer as `{error, data}`, `{data}` or `{result}`: `error` is read as the code
 * and `data` as the result. A non-zero code is an error answer (not data, not drift). No result
 * at all is drift, unless the dataset finds its rows elsewhere (item_by_source, see itemRowsIn).
 */
function unwrap(body: unknown): { result: unknown; drift: Drift | null } | null {
  if (!isObject(body)) return null;
  const code = "code" in body ? body.code : body.error;
  if (code !== undefined && code !== null && code !== 0 && code !== "0") return null; // an error answer is not data, and not drift
  if ("result" in body && body.result !== undefined && body.result !== null) return { result: body.result, drift: null };
  if ("data" in body && body.data !== undefined && body.data !== null) return { result: body.data, drift: null };
  if ("result" in body || "data" in body) return { result: body.result ?? body.data ?? null, drift: null };
  return { result: null, drift: { unexpected: [], missing: ["code", "result"] } };
}

const ROW_LIST_KEYS = new Set(["item", "items", "list", "item_list", "rows"]);

/**
 * The per-item rows of an item-list answer, found by their keys (an item id) rather than a fixed
 * path, a few levels deep; an empty list under a list-like key is a real empty answer. Undefined
 * when no row list exists anywhere (drift).
 */
export function itemRowsIn(root: unknown, depth = 4): unknown[] | undefined {
  if (Array.isArray(root)) return root.length === 0 || (isObject(root[0]) && itemIdOf(root[0]) !== undefined) ? root : undefined;
  let empty: unknown[] | undefined;
  const queue: { node: unknown; level: number }[] = [{ node: root, level: 0 }];
  while (queue.length > 0) {
    const { node, level } = queue.shift() as { node: unknown; level: number };
    if (!isObject(node)) continue;
    for (const [key, value] of Object.entries(node)) {
      if (!Array.isArray(value)) continue;
      if (value.length > 0 && value.every(isObject) && itemIdOf(value[0] as Record<string, unknown>) !== undefined) return value;
      if (value.length === 0 && ROW_LIST_KEYS.has(key) && empty === undefined) empty = value;
    }
    if (level < depth) for (const value of Object.values(node)) if (isObject(value)) queue.push({ node: value, level: level + 1 });
  }
  return empty;
}

function orderTypeOf(params: URLSearchParams): OrderType {
  const value = params.get("order_type");
  return value === "placed" || value === "paid" ? value : "confirmed";
}

function scaleDrift(_prefix: string, row: Row, _drift: Drift): void {
  // A rate outside 0..1 must not drop the day's sales. The counts stay; Juli derives the rate.
  for (const key of Object.keys(row)) {
    const value = row[key];
    if (RATE_FIELDS.has(key) && typeof value === "number" && (value < 0 || value > 1)) delete row[key];
  }
}

/** The count a rate is computed from, per L1 block (rate = numerator ÷ denominator). */
const RATE_PARTS: Record<string, [string, string]> = {
  ctr: ["product_clicks", ""],
  product_clicks_to_orders_rate: ["orders", "product_clicks"],
  conversion: ["orders", "product_clicks"],
};
const VIEWS_OF: Record<string, string> = {
  product_card: "product_impressions",
  live: "live_views",
  video: "video_views",
  affiliate: "content_views",
  paid_ads: "product_impressions",
};

/**
 * Shopee's rate can exceed 1 for real (e.g. 2 clicks on 1 video view = ctr 2). The gateway only
 * stores 0..1, and Juli derives the rate from the counts, so an out-of-range rate must not stop
 * the day. A value equal to the count ratio is `extra.<field>_above_one`. A value equal to that
 * ratio times 100 is a percentage and is stored as the fraction. Anything else is
 * `extra.<field>_raw` (live case: `result.video.ctr:not_a_fraction` on 6 Nov 2026).
 */
function keepRatesAboveOne(block: string, row: Row, extra: Row): void {
  for (const [field, [num, den]] of Object.entries(RATE_PARTS)) {
    const value = row[field];
    if (typeof value !== "number" || value <= 1) continue;
    const top = row[num];
    const bottom = row[den || VIEWS_OF[block] || ""];
    const ratio =
      typeof top === "number" && typeof bottom === "number" && bottom > 0 ? top / bottom : undefined;
    const close = (candidate: number) =>
      ratio !== undefined && Math.abs(value - candidate) <= Math.max(0.01, candidate * 0.02);
    if (ratio !== undefined && close(ratio)) {
      extra[`${field}_above_one`] = value;
    } else if (ratio !== undefined && close(ratio * 100)) {
      const fraction = Math.round((value / 100) * 10_000) / 10_000;
      if (fraction <= 1) {
        row[field] = fraction;
        continue;
      }
      extra[`${field}_raw`] = value;
    } else {
      extra[`${field}_raw`] = value;
    }
    delete row[field];
  }
}

function finish(drift: Drift): Drift | null {
  return drift.unexpected.length || drift.missing.length ? drift : null;
}

// -- datasets --------------------------------------------------------------------------

export function mapTrafficOverview(result: unknown, date: string): { rows: Row[]; drift: Drift | null } {
  const drift: Drift = { unexpected: [], missing: [] };
  if (!isObject(result)) return { rows: [], drift: { unexpected: [], missing: ["result"] } };
  const rows: Row[] = [];
  // A block Seller Centre added later is ignored. Stopping the whole day on it
  // dropped Doanh số theo nguồn while the known sources were still readable.
  for (const [key, enumValue] of Object.entries(SOURCE_KEYS)) {
    const block = result[key];
    if (!isObject(block) || !isObject(block.total)) {
      drift.missing.push(`result.${key}.total`);
      continue;
    }
    const total = block.total;
    const metrics = SOURCE_METRICS[key] ?? [];
    const known = new Set(["source", ...metrics, ...RATIO_FIELDS]);
    const row: Row = { date, source: enumValue };
    const extra: Row = {};
    if (total.source !== enumValue) drift.unexpected.push(`result.${key}.source=${String(total.source)}`);
    for (const [field, value] of Object.entries(total)) {
      if (field.endsWith("_pct_diff")) {
        if (!known.has(field.slice(0, -"_pct_diff".length))) drift.unexpected.push(`result.${key}.${field}`);
        continue; // comparison vs the previous period: derivable, not stored
      }
      if (!known.has(field)) {
        // A new metric stays in extra so the known totals still post.
        const number = toNumber(value);
        if (number !== undefined) addExtra(extra, field, number);
        continue;
      }
      if (field === "source") continue;
      if (RATIO_FIELDS.includes(field)) {
        addExtra(extra, field, toNumber(value));
        continue;
      }
      const number = toNumber(value);
      if (number !== undefined) row[field] = number;
    }
    for (const field of SOURCE_REQUIRED[key] ?? []) {
      if (!(field in total)) drift.missing.push(`result.${key}.${field}`);
    }
    keepRatesAboveOne(key, row, extra);
    if (Object.keys(extra).length) row.extra = extra;
    scaleDrift(`result.${key}.`, row, drift);
    rows.push(row);
    // F4.1: one row per level-2 sub-source (C1): `source` = this block's L1 label, `sub_source` =
    // Shopee's raw code. An unknown code is kept (the backend logs the drift), never dropped.
    if (Array.isArray(block.breakdown)) {
      for (const [index, entry] of block.breakdown.entries()) {
        if (!isObject(entry) || typeof entry.source !== "string" || !entry.source) {
          drift.unexpected.push(`result.${key}.breakdown[${index}].source`);
          continue;
        }
        const sub: Row = { date, source: enumValue, sub_source: entry.source };
        const subExtra: Row = {};
        for (const [field, value] of Object.entries(entry)) {
          if (field === "source" || field.endsWith("_pct_diff")) continue;
          if (RATIO_FIELDS.includes(field)) {
            addExtra(subExtra, field, toNumber(value));
            continue;
          }
          const number = toNumber(value);
          if (number === undefined) continue; // -1000000 (not available) and non-numbers: omitted
          if (SOURCE_ROW_FIELDS.has(field)) sub[field] = number;
          else addExtra(subExtra, field, number);
        }
        keepRatesAboveOne(key, sub, subExtra);
        if (Object.keys(subExtra).length) sub.extra = subExtra;
        scaleDrift(`result.${key}.breakdown[${index}].`, sub, drift);
        rows.push(sub);
      }
    }
  }
  return { rows, drift: finish(drift) };
}

function itemIdOf(item: Record<string, unknown>): string | undefined {
  for (const field of ID_FIELDS) {
    const value = item[field];
    if (typeof value === "number" && Number.isInteger(value) && value >= 0) return String(value);
    if (typeof value === "string" && /^\d{1,32}$/.test(value)) return value;
  }
  return undefined;
}

function itemNameOf(item: Record<string, unknown>): string | undefined {
  for (const field of NAME_FIELDS) {
    const value = item[field];
    if (typeof value === "string" && value.trim()) return value.trim().slice(0, 255);
  }
  return undefined;
}

function mapItems(
  items: unknown,
  path: string,
  toRow: (item: Record<string, unknown>, id: string, name: string | undefined) => Row,
): { rows: Row[]; drift: Drift | null } {
  const drift: Drift = { unexpected: [], missing: [] };
  if (items === null || items === undefined) return { rows: [], drift: null };
  if (!Array.isArray(items)) return { rows: [], drift: { unexpected: [`${path}:not_a_list`], missing: [] } };
  const rows: Row[] = [];
  items.forEach((item, index) => {
    if (!isObject(item)) return;
    const id = itemIdOf(item);
    if (id === undefined) {
      if (!drift.missing.includes(`${path}[].item_id`)) drift.missing.push(`${path}[].item_id`);
      return;
    }
    const row = toRow(item, id, itemNameOf(item));
    scaleDrift(`${path}[${index}].`, row, drift);
    rows.push(row);
  });
  return { rows, drift: finish(drift) };
}

export function mapItemBySource(
  result: unknown,
  date: string,
  l1Source: string | null,
): { rows: Row[]; drift: Drift | null } {
  if (!l1Source || !(L1_SOURCES as readonly string[]).includes(l1Source)) {
    return { rows: [], drift: l1Source ? { unexpected: [`l1_source=${l1Source}`], missing: [] } : null };
  }
  // 0.3.20: the rows are found by their keys, whatever the envelope (`result.item` as recorded).
  const items = isObject(result) && Array.isArray(result.item) ? result.item : itemRowsIn(result);
  if (items === undefined) return { rows: [], drift: { unexpected: [], missing: ["result.item"] } };
  return mapItems(items, "result.item", (item, id, name) => {
    const row: Row = { date, item_id: id, source: l1Source };
    if (name) row.item_name = name;
    const extra: Row = {};
    for (const [field, value] of Object.entries(item)) {
      if (ID_FIELDS.includes(field) || NAME_FIELDS.includes(field) || field.endsWith("_pct_diff")) continue;
      const number = toNumber(value);
      if (SOURCE_ROW_FIELDS.has(field)) {
        if (number !== undefined) row[field] = number;
      } else {
        addExtra(extra, field, value);
      }
    }
    if (Object.keys(extra).length) row.extra = extra;
    return row;
  });
}

export function mapItemPerformance(
  result: unknown,
  date: string,
  orderType: OrderType,
): { rows: Row[]; drift: Drift | null } {
  if (!isObject(result)) return { rows: [], drift: { unexpected: [], missing: ["result"] } };
  const prefixes = [`${orderType}_`, "placed_", "paid_", "confirmed_"];
  return mapItems(result.items, "result.items", (item, id, name) => {
    const row: Row = { date, item_id: id };
    if (name) row.item_name = name;
    const extra: Row = {};
    for (const [field, value] of Object.entries(item)) {
      if (ID_FIELDS.includes(field) || NAME_FIELDS.includes(field) || field.endsWith("_pct_diff")) continue;
      // `confirmed_sales` (order_by=confirmed_sales.desc) → `sales` for the chosen order type.
      const own = field.startsWith(`${orderType}_`) ? field.slice(orderType.length + 1) : field;
      const otherOrderType = own === field && prefixes.some((p) => field.startsWith(p));
      const target = otherOrderType ? undefined : ITEM_PERFORMANCE_FIELDS[own];
      const number = toNumber(value);
      if (target !== undefined && number !== undefined) {
        row[target] = number;
      } else {
        addExtra(extra, field, value);
      }
    }
    if (Object.keys(extra).length) row.extra = extra;
    return row;
  });
}

/** The SKU fields kept as columns of a `sku_performance` row (the backend's `ShopeeSkuPerformanceRow`). */
const SKU_FIELDS = [
  "add_to_cart_units",
  "add_to_cart_buyers",
  "placed_sales",
  "placed_units",
  "placed_buyers",
  "paid_sales",
  "paid_units",
  "paid_buyers",
  "confirmed_sales",
  "confirmed_units",
  "confirmed_buyers",
  "paid_sales_per_buyers",
  "placed_to_paid_buyers_rate",
  "placed_to_confirmed_buyers_rate",
] as const;
const SKU_ROW_KEYS = new Set<string>(["id", "name", "status", ...SKU_FIELDS]);

/**
 * R0.N2 (D468): the `models[]` of each item of a product performance answer, one row per (item, model,
 * day), or null when no item has a variation. Shopee gives no orders count and no traffic below item level,
 * so the row has none; a value it did not send is left out (null on the server), never 0.
 */
export function mapSkuPerformance(result: unknown, date: string): Mapped | null {
  if (!isObject(result) || !Array.isArray(result.items)) return null;
  const rows: Row[] = [];
  // The backend refuses a whole post for one repeated (date, item, model); keep the first, like the
  // sibling mappers (`seen` sets in reader-map.ts), silently.
  const seen = new Set<string>();
  for (const item of result.items) {
    if (!isObject(item) || !Array.isArray(item.models)) continue;
    const itemId = itemIdOf(item);
    if (itemId === undefined) continue;
    for (const model of item.models) {
      if (!isObject(model)) continue;
      const modelId = itemIdOf({ id: model.id });
      if (modelId === undefined) continue;
      const key = `${itemId}:${modelId}`;
      if (seen.has(key)) continue;
      seen.add(key);
      const row: Row = { date, item_id: itemId, model_id: modelId };
      const name = itemNameOf(model);
      if (name) row.model_name = name;
      if (typeof model.status === "string" && model.status.trim() !== "") row.status = model.status.trim().slice(0, 32);
      const extra: Row = {};
      for (const [field, value] of Object.entries(model)) {
        if (field === "status" || field === "name" || field === "id" || field.endsWith("_pct_diff")) continue;
        const number = toNumber(value);
        if ((SKU_FIELDS as readonly string[]).includes(field)) {
          // R0-sku-perf-invalid-rows: the backend takes counts and amounts >= 0 only and refuses the whole
          // post for one bad row; a negative value is dropped (unknown, never 0), the rest of the row stays
          if (number !== undefined && number >= 0) row[field] = number;
        } else if (!SKU_ROW_KEYS.has(field)) {
          addExtra(extra, field, number ?? value);
        }
      }
      if (Object.keys(extra).length) row.extra = extra;
      // a rate outside 0..1 is dropped (the counts stay), as for every sibling mapper
      scaleDrift("", row, { unexpected: [], missing: [] });
      rows.push(row);
    }
  }
  if (rows.length === 0) return null;
  return { dataset: "sku_performance", endpoint: ENDPOINTS.item_performance, date, orderType: null, rows, drift: null };
}

export function mapShopTraffic(result: unknown, date: string): { rows: Row[]; drift: Drift | null } {
  const drift: Drift = { unexpected: [], missing: [] };
  if (!isObject(result) || !isObject(result.data)) {
    return { rows: [], drift: { unexpected: [], missing: ["result.data"] } };
  }
  if (result.data_ready === false) return { rows: [], drift: null };
  const known = new Set(SHOP_TRAFFIC_FIELDS);
  const rows: Row[] = [];
  for (const device of Object.keys(result.data)) {
    if (device !== "all" && device !== "pc" && device !== "app") drift.unexpected.push(`result.data.${device}`);
  }
  for (const device of ["all", "pc", "app"] as const) {
    const block = result.data[device];
    if (!isObject(block)) {
      drift.missing.push(`result.data.${device}`);
      continue;
    }
    const row: Row = { date, device };
    for (const [field, value] of Object.entries(block)) {
      if (field.endsWith("_pct_diff")) {
        if (!known.has(field.slice(0, -"_pct_diff".length))) drift.unexpected.push(`result.data.${device}.${field}`);
        continue;
      }
      if (!known.has(field)) {
        drift.unexpected.push(`result.data.${device}.${field}`);
        continue;
      }
      const number = field === "avg_stay_time" ? toSeconds(value) : toNumber(value);
      if (number !== undefined) row[field] = number;
    }
    for (const field of ["visitors", "page_views"]) {
      if (!(field in block)) drift.missing.push(`result.data.${device}.${field}`);
    }
    scaleDrift(`result.data.${device}.`, row, drift);
    rows.push(row);
  }
  return { rows, drift: finish(drift) };
}

/** The dataset a Seller Centre URL feeds, or null. */
export function datasetOf(url: URL): MydataDataset | null {
  for (const [dataset, path] of Object.entries(ENDPOINTS) as [MydataDataset, string][]) {
    if (url.pathname === path) return dataset;
  }
  return null;
}

/** One captured response → one ingest post (or null when it is not a finished day). */
export function mapCaptured(captured: Captured): Mapped | null {
  return mapCapturedAll(captured)[0] ?? null;
}

/** Like {@link mapCaptured}, but an answer that holds several order types (product_overview) gives one post each. */
export function mapCapturedAll(captured: Captured): Mapped[] {
  return mapCapturedAllInner(captured);
}

function mapCapturedAllInner(captured: Captured): Mapped[] {
  let url: URL;
  try {
    url = new URL(captured.url, "https://banhang.shopee.vn");
  } catch {
    return [];
  }
  if (url.origin !== "https://banhang.shopee.vn") return [];
  const dataset = datasetOf(url);
  if (dataset === null) return [];
  const date = singleDay(url.searchParams, captured.capturedAt);
  if (date === null) return [];
  if (dataset === "product_overview") return mapProductOverviewAnswer(captured.body, date);
  if (dataset === "promotion_daily") return mapPromotionDailyAnswer(captured.body, date, url.searchParams);
  if (dataset === "flash_sale") return mapFlashSaleAnswer(captured.body, date, url.searchParams);
  const unwrapped = unwrap(captured.body);
  if (unwrapped === null) return [];
  const orderType = dataset === "shop_traffic" ? null : orderTypeOf(url.searchParams);
  const base = { dataset, endpoint: ENDPOINTS[dataset], date, orderType };
  // An item list found by its row keys outside any known wrapper is data, not drift (0.3.20).
  if (unwrapped.drift && !(dataset === "item_by_source" && itemRowsIn(captured.body) !== undefined)) {
    return [{ ...base, rows: [], drift: unwrapped.drift }];
  }
  const result = unwrapped.drift ? captured.body : unwrapped.result;
  let mapped: { rows: Row[]; drift: Drift | null };
  switch (dataset) {
    case "traffic_overview":
      mapped = mapTrafficOverview(result, date);
      break;
    case "item_by_source":
      mapped = mapItemBySource(result, date, url.searchParams.get("l1_source"));
      break;
    case "item_performance": {
      mapped = mapItemPerformance(result, date, orderType ?? "confirmed");
      // R0.N2: the models[] of the same answer are the SKU-day rows (no second request).
      const skus = mapped.drift ? null : mapSkuPerformance(result, date);
      return skus ? [{ ...base, ...mapped }, skus] : [{ ...base, ...mapped }];
    }
    case "shop_traffic":
      mapped = mapShopTraffic(result, date);
      break;
  }
  return [{ ...base, ...mapped }];
}

// -- product_overview (F4.8) ---------------------------------------------------------------

/** Order-independent metrics → the file import's field names (scripts/shopee_exports PRODUCT_OVERVIEW). */
const PRODUCT_OVERVIEW_COMMON: Record<string, string> = {
  uv: "product_visitors",
  pv: "product_page_views",
  iv: "products_visited",
  bounce_visitors: "bounced_visitors",
  bounce_rate: "bounce_rate",
  search_clicks: "search_clicks",
  like_unit_num: "likes",
  atc_uv: "atc_visitors",
  atc_unit_num: "atc_units",
  atc_rate: "atc_rate",
};
/** Per order type: Shopee's `<type>_x` metric → the file field (placed: Đơn đã đặt, confirmed: Đơn đã xác nhận). */
const PRODUCT_OVERVIEW_BY_ORDER: Record<string, (type: string) => string> = {
  buyers: (t) => `${t}_buyers`,
  unit_num: (t) => `${t}_unit_num`,
  items: (t) => `${t}_items`,
  gmv: (t) => `${t}_gmv`,
  rate: (t) => `uv_to_${t}_buyers_rate`,
};
const PRODUCT_OVERVIEW_ORDER_FIELDS: Record<string, string> = {
  buyers: "buyers",
  unit_num: "units",
  items: "products_sold",
  gmv: "sales",
  rate: "conversion_rate",
};
const PRODUCT_OVERVIEW_RATES = new Set(["bounce_rate", "atc_rate", "conversion_rate"]);

/** The value of one `{value, ratio}` metric, or undefined (absent, sentinel, not a number). */
function flatValue(body: Record<string, unknown>, key: string): number | undefined {
  const metric = body[key];
  return isObject(metric) ? toNumber(metric.value) : undefined;
}

/**
 * Sản phẩm › Tổng quan for one finished day (flat `{metric: {value, ratio}}`, no wrapper) → one post
 * per order type (placed, confirmed), the order-independent fields repeated, exactly the file
 * import's fields (C5). `ratio` (vs the previous period) is not stored; -1000000 is omitted.
 */
export function mapProductOverviewAnswer(body: unknown, date: string): Mapped[] {
  const base = { dataset: "product_overview" as const, endpoint: ENDPOINTS.product_overview, date };
  if (!isObject(body)) return [];
  const code = "code" in body ? body.code : body.error;
  if (code !== undefined && code !== null && code !== 0 && code !== "0") return []; // an error answer is not data
  const known = Object.keys(PRODUCT_OVERVIEW_COMMON).filter((k) => isObject(body[k]));
  if (known.length === 0) {
    return (["placed", "confirmed"] as const).map((orderType) => ({
      ...base,
      orderType,
      rows: [],
      drift: { unexpected: [], missing: ["uv"] },
    }));
  }
  const posts: Mapped[] = [];
  for (const orderType of ["placed", "confirmed"] as const) {
    const row: Row = { date };
    const common: Record<string, number> = {};
    for (const [key, field] of Object.entries(PRODUCT_OVERVIEW_COMMON)) {
      const value = flatValue(body, key);
      if (value !== undefined) common[field] = value;
    }
    Object.assign(row, common);
    for (const [part, name] of Object.entries(PRODUCT_OVERVIEW_BY_ORDER)) {
      const value = flatValue(body, name(orderType));
      if (value !== undefined) row[PRODUCT_OVERVIEW_ORDER_FIELDS[part]!] = value;
    }
    const placedToConfirmed = flatValue(body, "placed_buyers_to_confirmed_buyers_rate");
    if (orderType === "confirmed" && placedToConfirmed !== undefined) row.extra = { placed_to_confirmed_rate: placedToConfirmed };
    // A rate outside 0..1 must not drop the day (as for the other datasets): the counts stay.
    for (const key of Object.keys(row)) {
      const value = row[key];
      if (PRODUCT_OVERVIEW_RATES.has(key) && typeof value === "number" && (value < 0 || value > 1)) delete row[key];
    }
    posts.push({ ...base, orderType, rows: [row], drift: null });
  }
  return posts;
}
