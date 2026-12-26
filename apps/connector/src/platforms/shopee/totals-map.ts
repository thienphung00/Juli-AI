// Shop totals (Connector 0.3.11, P97 T1): Phân tích bán hàng › Tổng quan → `shop_overview`.
//
// Source (recon 2026-11-09, field names only): GET /api/mydata/v3/dashboard/key-metrics/ holds
// `place_*`, `paid_*`, `confirmed_*` gmv / orders / sales_per_order and
// `*_gmv_without_shopee_rebate`, plus `shop_pv`, `shop_uv`, `product_clicks`, each
// `{value, chain_ratio, points[{timestamp, value}]}`. GET /api/mydata/dashboard/order-performance/
// holds `cancelled_*` / `return_refund_*` (confirmed basis). One answer covers placed + paid +
// confirmed (D85.3), so one request posts all three order types.
//
// TODO(first capture, client shop B): (1) the `period` / `start_time` / `end_time` shape that makes `points`
// daily for a multi-day range (the reader sends period=past30days|past7days with the range's
// bounds); (2) whether `timestamp` is seconds or ms (both are read); (3) money unit (read as VND,
// like the other mydata answers). Until confirmed, an answer with no daily points maps to nothing
// (a soft no-post since 0.3.54), never to a guessed number.
//
// Policy as reader-map.ts: an unexpected extra field is ignored (never drift); a missing GMV
// metric for every order type is drift (dataset stopped, nothing posted). 0.3.54 (D706, Q270): GMV with no daily
// points is a SOFT no-post: no drift, no stop, nothing posted, the days stay holes; it is reported as one soft drift
// (names only: the asked range, its day count, the job kind, the answer's field names).

import { SHOPEE_NO_VALUE } from "./config";
import type { Drift, Mapped, OrderType, Row } from "./map";
import { classify, payloadOf, type ReaderJob, type ReaderResponse } from "./reader";
import { gmt7Date, gmt7DateStart } from "../../core/time";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function num(value: unknown): number | undefined {
  if (value === SHOPEE_NO_VALUE) return undefined;
  const n = typeof value === "string" && value.trim() !== "" ? Number(value) : value;
  return typeof n === "number" && Number.isFinite(n) && n >= 0 ? n : undefined;
}

/** `place` is what Seller Centre calls placed in field names; `placed` is accepted too. */
const PREFIXES: Record<OrderType, readonly string[]> = {
  placed: ["place", "placed"],
  paid: ["paid"],
  confirmed: ["confirmed"],
};
const ORDER_TYPES: readonly OrderType[] = ["confirmed", "placed", "paid"];

/**
 * A metric's daily series: GMT+7 day → value. 0.3.54 (verify H1): a ONE-DAY range (`single`) takes only the
 * headline `value` for that day: its points may be intra-day (hourly, like the captured flash-sale key-metrics
 * answer), and collapsing them onto the day would post the last hour. No headline (missing or "-") = no value; a
 * point is never used instead. Only a multi-day range reads its daily `points`.
 */
function series(metric: unknown, single?: string): Map<string, number> {
  const out = new Map<string, number>();
  if (!isRecord(metric)) return out;
  if (single !== undefined) {
    const v = num(metric.value);
    if (v !== undefined) out.set(single, v);
    return out;
  }
  const points = Array.isArray(metric.points) ? metric.points : [];
  for (const point of points) {
    if (!isRecord(point)) continue;
    const t = num(point.timestamp);
    const v = num(point.value);
    if (t === undefined || v === undefined) continue;
    out.set(gmt7Date(Math.floor(t > 1e12 ? t / 1000 : t)), v);
  }
  return out;
}

function pick(payload: Record<string, unknown>, keys: string[]): unknown {
  for (const key of keys) if (key in payload) return payload[key];
  return undefined;
}

export interface TotalsRange {
  start: string;
  end: string;
}

/** What one key-metrics answer is: day rows per order type, a soft no-post (GMV, no day points), or a real drift. */
type AnswerVerdict =
  | { kind: "rows"; rows: Map<OrderType, Row[]> }
  | { kind: "soft"; range: TotalsRange }
  | { kind: "drift"; range: TotalsRange; drift: Drift };

/** The job fields the totals mapper reads: its days and whether it is the catch-up (hole) job. */
export type TotalsJob = Pick<ReaderJob, "days" | "catchup">;

function rangeOf(answer: ReaderResponse, capturedAt: number): TotalsRange {
  const day = gmt7Date(Math.floor(capturedAt / 1000));
  return answer.period ?? { start: day, end: day };
}

/**
 * The cancelled / returned split (confirmed basis): each order-performance answer on its own range (0.3.54, verify-r2
 * M2: a per-day job has one answer per day, a one-day answer by its headline), merged by day.
 */
function cancelledSeries(performances: ReaderResponse[], capturedAt: number) {
  const out = { orders: new Map<string, number>(), sales: new Map<string, number>(), returnedOrders: new Map<string, number>(), returnedSales: new Map<string, number>() };
  for (const performance of performances) {
    const perfPayload = payloadOf(performance.body);
    const perfRange = rangeOf(performance, capturedAt);
    const single = perfRange.start === perfRange.end ? perfRange.start : undefined;
    const into = (target: Map<string, number>, key: string) => {
      for (const [day, value] of series(isRecord(perfPayload) ? perfPayload[key] : undefined, single)) target.set(day, value);
    };
    into(out.orders, "cancelled_orders");
    into(out.sales, "cancelled_sales");
    into(out.returnedOrders, "return_refund_orders");
    into(out.returnedSales, "return_refund_sales");
  }
  return out;
}

function mapAnswer(metrics: ReaderResponse, cancelled: ReturnType<typeof cancelledSeries>, capturedAt: number): AnswerVerdict {
  const range = rangeOf(metrics, capturedAt);
  const single = range.start === range.end ? range.start : undefined;
  const payload = payloadOf(metrics.body);
  if (!isRecord(payload)) return { kind: "drift", range, drift: { unexpected: [], missing: ["key_metrics"] } };

  const traffic = {
    product_clicks: series(pick(payload, ["product_clicks", "item_clicks"]), single),
    visitors: series(pick(payload, ["shop_uv", "uv"]), single),
    pv: series(pick(payload, ["shop_pv", "pv"]), single),
  };

  const out = new Map<OrderType, Row[]>();
  let sawGmv = false;
  for (const orderType of ORDER_TYPES) {
    const keys = (suffix: string) => PREFIXES[orderType].map((p) => `${p}_${suffix}`);
    const gmv = series(pick(payload, keys("gmv")), single);
    const orders = series(pick(payload, keys("orders")), single);
    const perOrder = series(pick(payload, keys("sales_per_order")), single);
    const withoutRebate = series(pick(payload, keys("gmv_without_shopee_rebate")), single);
    if (pick(payload, keys("gmv")) !== undefined) sawGmv = true;
    // Only the days asked for (a finished-day range): a partial "today" point is never posted.
    const days = [...new Set([...gmv.keys(), ...orders.keys()])]
      .filter((d) => d >= range.start && d <= range.end)
      .sort();
    if (days.length === 0) continue;
    const rows: Row[] = [];
    for (const day of days) {
      const row: Row = { date: day };
      const sales = gmv.get(day);
      const count = orders.get(day);
      if (sales !== undefined) row.sales = sales;
      if (count !== undefined) row.orders = count;
      const aov = perOrder.get(day) ?? (sales !== undefined && count ? Math.round((sales / count) * 100) / 100 : undefined);
      if (aov !== undefined) row.sales_per_order = aov;
      const excl = withoutRebate.get(day);
      if (excl !== undefined) row.sales_excl_shopee_subsidy = excl;
      const clicks = traffic.product_clicks.get(day);
      const visitors = traffic.visitors.get(day);
      const pv = traffic.pv.get(day);
      if (clicks !== undefined) row.product_clicks = clicks;
      if (visitors !== undefined) row.visitors = visitors;
      if (pv !== undefined) row.extra = { shop_pv: pv };
      if (orderType === "confirmed") {
        const co = cancelled.orders.get(day);
        const cs = cancelled.sales.get(day);
        const ro = cancelled.returnedOrders.get(day);
        const rs = cancelled.returnedSales.get(day);
        if (co !== undefined) row.cancelled_orders = co;
        if (cs !== undefined) row.cancelled_sales = cs;
        if (ro !== undefined) row.returned_orders = ro;
        if (rs !== undefined) row.returned_sales = rs;
      }
      rows.push(row);
    }
    out.set(orderType, rows);
  }
  if (out.size > 0) return { kind: "rows", rows: out };
  // 0.3.54 (D706, Q270): GMV but no day points is a soft no-post (the days stay holes); no GMV metric at all is drift
  if (sawGmv) return { kind: "soft", range };
  return { kind: "drift", range, drift: { unexpected: [], missing: ["key_metrics.confirmed_gmv"] } };
}

function okAnswers(responses: ReaderResponse[], endpoint: ReaderResponse["endpoint"]): ReaderResponse[] {
  return responses.filter((r) => r.endpoint === endpoint && classify(r.status, r.body) === "ok");
}

function daySpan(range: TotalsRange): string[] {
  const out: string[] = [];
  for (let t = gmt7DateStart(range.start); t <= gmt7DateStart(range.end) && out.length < 400; t += 86_400) out.push(gmt7Date(t));
  return out;
}

/** The asked days a soft answer covered: the job's days inside its range (or every day of the range without job days). */
function softDaysOf(ranges: TotalsRange[], days: string[] | undefined): string[] {
  const inside = (day: string) => ranges.some((r) => day >= r.start && day <= r.end);
  const list = days && days.length > 0 ? days.filter(inside) : ranges.flatMap(daySpan);
  return [...new Set(list)].sort();
}

/**
 * 0.3.54 (D706 (5)): the days of this shop-totals read whose key-metrics answer had GMV but no day points (soft
 * no-post). The scheduler counts them against SHOP_TOTALS_SOFT_DRIFT_TRIES_PER_DAY.
 */
export function softTotalsDays(responses: ReaderResponse[], days: string[] | undefined, capturedAt: number): string[] {
  const cancelled = cancelledSeries([], capturedAt);
  const soft = okAnswers(responses, "shop_key_metrics")
    .map((answer) => mapAnswer(answer, cancelled, capturedAt))
    .flatMap((verdict) => (verdict.kind === "soft" ? [verdict.range] : []));
  return soft.length > 0 ? softDaysOf(soft, days) : [];
}

const NAME = /^[A-Za-z0-9_.-]{1,60}$/;

/** Field names only (never a value): the answer's top-level keys and its key_metrics keys. */
function fieldNames(answers: ReaderResponse[]): string[] {
  const top = new Set<string>();
  const metrics = new Set<string>();
  for (const answer of answers) {
    if (isRecord(answer.body)) for (const key of Object.keys(answer.body)) if (NAME.test(key)) top.add(key);
    const payload = payloadOf(answer.body);
    if (isRecord(payload)) for (const key of Object.keys(payload)) if (NAME.test(key)) metrics.add(key);
  }
  return [...[...top].sort().map((k) => `top:${k}`), ...[...metrics].sort().map((k) => `km:${k}`)];
}

/**
 * The soft-drift detail sent to /v1/ingest/status (names only): `missing` = the absent part, `unexpected` leads with
 * the requested range, its day count and the job kind, then the answer's field names (DriftReport takes at most 100).
 */
function softDetail(answers: ReaderResponse[], ranges: TotalsRange[], job: TotalsJob | undefined): Drift {
  const start = ranges.map((r) => r.start).sort()[0] as string;
  const end = ranges.map((r) => r.end).sort().at(-1) as string;
  const context = [`range:${start}..${end}`, `days:${softDaysOf(ranges, job?.days).length}`, `kind:${job?.catchup ? "catchup" : "scheduled"}`];
  return { unexpected: [...context, ...fieldNames(answers)].slice(0, 100), missing: ["key_metrics.points"] };
}

/** The posts of one shop-totals read: one `shop_overview` post per order type that has days. */
export function mapShopTotals(responses: ReaderResponse[], capturedAt: number, job?: ReaderJob): Mapped[] {
  const answers = okAnswers(responses, "shop_key_metrics");
  if (answers.length === 0) return [];
  // 0.3.54 (D706 (4)): the catch-up job asks one day per key-metrics request: each answer is mapped on its own range
  const cancelled = cancelledSeries(okAnswers(responses, "shop_order_performance"), capturedAt);
  const merged = new Map<OrderType, Map<string, Row>>();
  const softAnswers: ReaderResponse[] = [];
  const softRanges: TotalsRange[] = [];
  for (const answer of answers) {
    const verdict = mapAnswer(answer, cancelled, capturedAt);
    // a shape change stops the dataset: nothing of this read is posted
    if (verdict.kind === "drift") return [empty(verdict.range, verdict.drift)];
    if (verdict.kind === "soft") {
      softAnswers.push(answer);
      softRanges.push(verdict.range);
      continue;
    }
    for (const [orderType, rows] of verdict.rows) {
      const byDay = merged.get(orderType) ?? new Map<string, Row>();
      for (const row of rows) byDay.set(row.date as string, row);
      merged.set(orderType, byDay);
    }
  }

  const posts: Mapped[] = [];
  for (const orderType of ORDER_TYPES) {
    const byDay = merged.get(orderType);
    if (!byDay || byDay.size === 0) continue;
    const days = [...byDay.keys()].sort();
    posts.push({
      dataset: "shop_overview",
      endpoint: "dashboard/key-metrics",
      date: days[days.length - 1] as string,
      periodStart: days[0] as string,
      orderType,
      granularity: "day",
      rows: days.map((day) => byDay.get(day) as Row),
      drift: null,
    });
  }
  if (softAnswers.length === 0) return posts;
  const soft = { softDrift: softDetail(softAnswers, softRanges, job), softDriftCount: softAnswers.length };
  // the soft part rides the first post (the run outcome stays that post's), or stands alone with no rows
  if (posts.length > 0) return [{ ...(posts[0] as Mapped), ...soft }, ...posts.slice(1)];
  const start = softRanges.map((r) => r.start).sort()[0] as string;
  const end = softRanges.map((r) => r.end).sort().at(-1) as string;
  return [{ ...empty({ start, end }, null), ...soft }];
}

function empty(range: TotalsRange, drift: Drift | null): Mapped {
  return {
    dataset: "shop_overview",
    endpoint: "dashboard/key-metrics",
    date: range.end,
    periodStart: range.start,
    orderType: "confirmed",
    granularity: "day",
    rows: [],
    drift,
  };
}
