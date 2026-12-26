// The hole list (0.3.29, F4.2, contract C2): the backend names, per daily dataset, the days of the
// last 30 (before today, GMT+7) with no accepted row. The Connector turns each into a per-day read:
// a reader job with those days (traffic, ads, item traffic, shop totals) or, for the two
// mydata item datasets, a reopened day of the per-day backfill (buildBackfillDayPlan). Yesterday's
// reads come first; hole days follow oldest first, a few a run, only while the budget has room.

import {
  AFFILIATE_DAYS_PER_TURN,
  CATCHUP_BACKFILL_DATASETS,
  CATCHUP_DAY_COST,
  CATCHUP_DAYS_PER_JOB,
  CATCHUP_TURN_CAP,
  CATCHUP_WINDOW_DAYS,
  DATASET_WINDOW_DAYS,
  DEFAULT_WINDOW_DAYS,
  ORDER_LINES_ONESHOT,
  ORDER_ONESHOT_MAX_DAYS,
  READER_PAGE_LOAD_COST_CATCHUP_TAB,
  type ReaderId,
} from "../config";
import { DAILY_REQUEST_BUDGET } from "../../../core/config";
import { gmt7Date, gmt7DateStart } from "../../../core/time";
import { settledThrough } from "../promotion-map";

const dayMinus = (day: string, n: number): string => gmt7Date(gmt7DateStart(day) - n * 86_400);

export interface ReadDays {
  asOf: string;
  datasets: Record<string, string[]>;
  /** 7b: day -> keyed refs of the orders completed with no payment read yet (never a raw order id). */
  unsettled?: Record<string, string[]>;
  /** 0.3.38 (contract 2.2): present only for `contract >= 2`; absent = behave as 0.3.37. */
  contract?: number;
  windows?: Record<string, number>;
  alreadyFresh?: string[];
  role?: "primary" | "standby" | "acting_primary";
  /** ms since epoch; set when `role` is "standby". */
  takeoverAt?: number;
  /** dataset -> day -> reason: informational, never read. */
  notAvailable?: Record<string, Record<string, string>>;
  /** 0.3.39 (D379): pages another computer of the shop read today: this one does not open them. */
  skipReaders?: string[];
  /** 0.3.42 (R2-4, D417): another computer holds the shop's reads today: no reader request here (fills still run). */
  skipReads?: boolean;
  /** 0.3.42 (R2-4, D417): requests the shop's other computers reported today (0..800), counted against the one budget. */
  othersUsed?: number;
}

/** The longest window a v2 answer may name (contract 2.2: 60 days). */
const WINDOW_MAX = 60;
const ROLES = new Set(["primary", "standby", "acting_primary"]);

const REF = /^[0-9a-f]{8,128}$/i;
const UNSETTLED_REFS_MAX = 300;

const DAY = /^\d{4}-\d{2}-\d{2}$/;

/** The answer of GET /v1/connector/shopee/read-days, checked: only real past days inside the window, oldest first. */
export function parseReadDays(raw: unknown, today: string): ReadDays | undefined {
  if (typeof raw !== "object" || raw === null) return undefined;
  const body = raw as {
    as_of?: unknown;
    datasets?: unknown;
    unsettled_orders?: unknown;
    contract?: unknown;
    windows?: unknown;
    already_fresh?: unknown;
    role?: unknown;
    takeover_at?: unknown;
    not_available?: unknown;
    skip_readers?: unknown;
    skip_reads?: unknown;
    others_used?: unknown;
    freshness?: unknown;
  };
  if (typeof body.datasets !== "object" || body.datasets === null) return undefined;
  // Missing or < 2 = an old backend: the 0.3.37 reading, 30 days, nothing of the v2 fields.
  const v2 = typeof body.contract === "number" && body.contract >= 2;
  const windows: Record<string, number> = {};
  if (v2 && typeof body.windows === "object" && body.windows !== null) {
    for (const [name, w] of Object.entries(body.windows as Record<string, unknown>)) {
      if (typeof w === "number" && Number.isInteger(w) && w >= 1 && w <= WINDOW_MAX) windows[name.slice(0, 48)] = w;
    }
  }
  // D617 (0.3.53): the one-shot days are older than any window by design; their own cap is 90 days
  const floorOf = (dataset: string): string =>
    dayMinus(today, dataset === ORDER_LINES_ONESHOT ? ORDER_ONESHOT_MAX_DAYS : v2 ? (windows[dataset] ?? DEFAULT_WINDOW_DAYS) : CATCHUP_WINDOW_DAYS);
  const floor = dayMinus(today, CATCHUP_WINDOW_DAYS);
  const datasets: Record<string, string[]> = {};
  for (const [name, entry] of Object.entries(body.datasets as Record<string, unknown>)) {
    const missing = (entry as { missing?: unknown } | null)?.missing;
    if (!Array.isArray(missing)) continue;
    const dsFloor = floorOf(name);
    const days = [...new Set(missing.filter((d): d is string => typeof d === "string" && DAY.test(d) && d < today && d >= dsFloor))].sort();
    if (days.length > 0) datasets[name.slice(0, 48)] = days;
  }
  // R0.N5: the backend's closed-day re-read list (freshness[dataset].reread_days): a day read before it settled is a
  // hole to read again, for every dataset it names (not only the three 0.3.42 knew); same window floor as a missing day
  if (v2 && typeof body.freshness === "object" && body.freshness !== null) {
    for (const [name, entry] of Object.entries(body.freshness as Record<string, unknown>).slice(0, 96)) {
      const list = (entry as { reread_days?: unknown } | null)?.reread_days;
      if (!Array.isArray(list)) continue;
      const dsFloor = floorOf(name);
      const extra = list.filter((d): d is string => typeof d === "string" && DAY.test(d) && d < today && d >= dsFloor);
      if (extra.length === 0) continue;
      const key = name.slice(0, 48);
      datasets[key] = [...new Set([...(datasets[key] ?? []), ...extra])].sort();
    }
  }
  const unsettled: Record<string, string[]> = {};
  let kept = 0;
  if (typeof body.unsettled_orders === "object" && body.unsettled_orders !== null) {
    for (const [day, refs] of Object.entries(body.unsettled_orders as Record<string, unknown>).sort(([a], [b]) => a.localeCompare(b))) {
      if (!DAY.test(day) || day >= today || day < floor || !Array.isArray(refs)) continue;
      const list = refs.filter((r): r is string => typeof r === "string" && REF.test(r)).slice(0, UNSETTLED_REFS_MAX - kept);
      kept += list.length;
      if (list.length > 0) unsettled[day] = list;
    }
  }
  const out: ReadDays = {
    asOf: typeof body.as_of === "string" && DAY.test(body.as_of) ? body.as_of : today,
    datasets,
    ...(Object.keys(unsettled).length > 0 ? { unsettled } : {}),
  };
  if (!v2) return out;
  out.contract = body.contract as number;
  if (Object.keys(windows).length > 0) out.windows = windows;
  out.alreadyFresh = Array.isArray(body.already_fresh) ? body.already_fresh.filter((d): d is string => typeof d === "string").map((d) => d.slice(0, 48)).slice(0, 64) : [];
  out.role = typeof body.role === "string" && ROLES.has(body.role) ? (body.role as ReadDays["role"]) : "primary";
  if (out.role === "standby" && typeof body.takeover_at === "string") {
    const at = Date.parse(body.takeover_at);
    if (Number.isFinite(at)) out.takeoverAt = at;
  }
  if (body.skip_reads === true) out.skipReads = true;
  if (typeof body.others_used === "number" && Number.isFinite(body.others_used)) {
    out.othersUsed = Math.max(0, Math.min(DAILY_REQUEST_BUDGET, Math.floor(body.others_used)));
  }
  if (out.skipReads && typeof body.takeover_at === "string" && out.takeoverAt === undefined) {
    const at = Date.parse(body.takeover_at);
    if (Number.isFinite(at)) out.takeoverAt = at;
  }
  if (Array.isArray(body.skip_readers)) {
    out.skipReaders = body.skip_readers.filter((r): r is string => typeof r === "string").map((r) => r.slice(0, 48)).slice(0, 64);
  }
  if (typeof body.not_available === "object" && body.not_available !== null) {
    const na: Record<string, Record<string, string>> = {};
    for (const [name, days] of Object.entries(body.not_available as Record<string, unknown>).slice(0, 64)) {
      if (typeof days !== "object" || days === null) continue;
      const clean = Object.fromEntries(
        Object.entries(days as Record<string, unknown>)
          .filter(([d, r]) => DAY.test(d) && typeof r === "string")
          .map(([d, r]) => [d, String(r).slice(0, 40)]),
      );
      if (Object.keys(clean).length > 0) na[name.slice(0, 48)] = clean;
    }
    if (Object.keys(na).length > 0) out.notAvailable = na;
  }
  return out;
}

/** The reader that can read a dataset's hole days (a job with `days`). */
export const HOLE_READER: Record<string, ReaderId> = {
  traffic_overview: "traffic",
  shop_traffic: "traffic",
  ads_campaign_daily: "ads",
  item_traffic_sources: "item_traffic",
  shop_overview: "shop_totals",
  // F4.5 (t1a): the per-product ads read takes days (a 1-day window each, at most 60 requests a job)
  ads_campaign_period: "ads_products",
};

/** Datasets a hole of which is closed by reopening a day of the per-day backfill. */
export const isBackfillHole = (dataset: string): boolean => CATCHUP_BACKFILL_DATASETS.includes(dataset);

/**
 * `days` (yesterday and the usual catch-up, newest first) followed by this reader's hole days, oldest
 * first, as many as `room` requests allow (at most CATCHUP_DAYS_PER_JOB). `itemCount` prices item traffic.
 */
export function withHoleDays(
  reader: ReaderId,
  days: readonly string[],
  holes: Record<string, string[]> | undefined,
  room: number,
  itemCount: number,
): string[] {
  const mine = [...new Set(Object.entries(holes ?? {}).filter(([dataset]) => HOLE_READER[dataset] === reader).flatMap(([, list]) => list))].sort();
  const fresh = mine.filter((day) => !days.includes(day));
  const cost = reader === "item_traffic" ? Math.max(1, itemCount) : (CATCHUP_DAY_COST[reader] ?? 3);
  const allowed = Math.min(CATCHUP_DAYS_PER_JOB[reader] ?? 5, Math.floor(Math.max(0, room) / cost));
  return [...days, ...fresh.slice(0, allowed)];
}

/** 0.3.31: yesterday / catch-up days first; hole days (older backfill) separately for scheduling after today's readers. */
export function splitHoleDays(
  reader: ReaderId,
  days: readonly string[],
  holes: Record<string, string[]> | undefined,
  room: number,
  itemCount: number,
): { today: string[]; backfill: string[] } {
  const merged = withHoleDays(reader, days, holes, room, itemCount);
  const today = [...days];
  return { today, backfill: merged.filter((day) => !today.includes(day)) };
}

/** Hole days per dataset still open after `read` (days accepted this run). */
export function daysLeft(holes: Record<string, string[]>, read: Record<string, string[]> | undefined): Record<string, number> {
  return Object.fromEntries(Object.entries(holes).map(([dataset, list]) => [dataset, list.filter((d) => !(read?.[dataset] ?? []).includes(d)).length]));
}

/** `catchup:<dataset>=<n> days left` entries, the run report's progress (datasets with none left are dropped). */
export function catchupSummary(left: Record<string, number>): string {
  return Object.entries(left)
    .filter(([, n]) => n > 0)
    .map(([dataset, n]) => `catchup:${dataset}=${n} days left`)
    .join(",");
}


// -- 0.3.38 (contract 3, 8): the v2 catch-up plan -------------------------------------------------

/** Which reader reads a dataset's hole days with `contract >= 2` (contract 3.3). item_lists is used only once it is a planned reader. */
export const HOLE_READER_V2: Record<string, ReaderId> = {
  ...HOLE_READER,
  product_overview: "traffic",
  promotion_daily: "traffic",
  flash_sale: "traffic",
  // 0.3.41 (batch 9 G2): the voucher list, read with each traffic day, is re-read for a day read before it settled
  voucher_daily: "traffic",
  item_performance: "item_lists",
  item_by_source: "item_lists",
  // R0.N4 / N3: SKU-day rows ride on the item_performance answers (no extra request); keyword days need the Shop+ detail page
  sku_performance: "item_lists",
  ads_keyword_daily: "ads_keywords",
  affiliate_shop_period: "affiliate_dashboard",
  affiliate_product_period: "affiliate_products",
  affiliate_content_period: "affiliate_content",
  affiliate_partner_period: "affiliate_kols",
  affiliate_commission_period: "affiliate_commissions",
};

const AFFILIATE_PAGE_READERS: ReadonlySet<ReaderId> = new Set<ReaderId>([
  "affiliate_dashboard",
  "affiliate_products",
  "affiliate_content",
  "affiliate_kols",
  "affiliate_commissions",
]);

/** Requests one catch-up day costs per reader (contract 8: the last measured cost, else this default; ads raised to 7). */
export const CATCHUP_DAY_COST_V2: Partial<Record<ReaderId, number>> = {
  traffic: 10,
  ads: 7,
  shop_totals: 1,
  ads_products: 6,
  ads_keywords: 5,
  item_lists: 10,
  affiliate_dashboard: 3,
  affiliate_products: 4,
  affiliate_content: 3,
  affiliate_kols: 4,
  affiliate_commissions: 4,
};

/** The last VN day Shopee can still be asked for `day` of a dataset with window `window`: `day + window`; it expires the day after. */
export function expiryOf(day: string, window: number): string {
  return gmt7Date(gmt7DateStart(day) + (window + 1) * 86_400);
}

/** The window of a dataset: the answer's `windows`, else the default. */
export function windowOf(dataset: string, windows: Record<string, number> | undefined): number {
  return windows?.[dataset] ?? DATASET_WINDOW_DAYS[dataset] ?? DEFAULT_WINDOW_DAYS;
}

/** Batch 7 A2: a hole expiring within this many days is urgent (the backend's freshness alert uses 7 too). */
export const CATCHUP_URGENT_DAYS = 7;

/**
 * Batch 7 A2: whether the v2 catch-up lane plans a dataset's holes: its hole reader is one of the
 * readers catch-up may plan (active, not held or stopped) and the dataset itself is not held or
 * stopped. A backfill dataset it does not plan reopens its days in the per-day backfill instead, so
 * no hole is left with nobody reading it.
 */
export function catchupPlans(dataset: string, readers: readonly ReaderId[], skip: ReadonlySet<string>): boolean {
  const reader = HOLE_READER_V2[dataset];
  return reader !== undefined && readers.includes(reader) && !skip.has(dataset);
}

/**
 * The hole days a traffic catch-up job read, per dataset (posted keys are "<dataset>:<day>:<order type>").
 * 0.3.41 (batch 9 G2): a voucher day counts when either order type's voucher list posted.
 */
export function trafficDaysRead(days: readonly string[], posted: Record<string, string>): Record<string, string[]> {
  const ok = days.filter((day) => posted[`traffic_overview:${day}:confirmed`] === "posted");
  const vouchers = days.filter((day) => posted[`voucher_daily:${day}:confirmed`] === "posted" || posted[`voucher_daily:${day}:placed`] === "posted");
  return { traffic_overview: ok, shop_traffic: ok, voucher_daily: vouchers };
}

/**
 * R0.N5: the datasets whose day is read again once Shopee has settled it (the backend's SETTLING_DATASETS).
 * They are cheap per day and drive the headline numbers, so catch-up serves their holes before any other dataset's
 * when the budget is limited (live evidence on 0.3.42: item_lists holes, 60 requests a turn, starved shop_totals).
 */
export const SETTLING_DATASETS: ReadonlySet<string> = new Set(["shop_overview", "ads_campaign_daily", "voucher_daily"]);

export interface CatchupJob {
  reader: ReaderId;
  days: string[];
}

/**
 * The catch-up turns (contract 8, fairness): readers sorted by the expiry of their oldest missing
 * day; each turn gives each reader one job with as many of its oldest days as fit CATCHUP_TURN_CAP
 * (at least 1 day; the affiliate pages at most AFFILIATE_DAYS_PER_TURN); turns repeat while the lane
 * has room and holes remain. `room` is what the catch-up lane may still spend; a job is charged one
 * page load plus its days. `skip` days (already read today, yesterday read by the fresh lane) are left out.
 */
export function planCatchupTurns(args: {
  holes: Record<string, string[]>;
  windows?: Record<string, number>;
  /** The readers that may be planned (a hole of any other reader is left for the backfill path / K2). */
  readers: readonly ReaderId[];
  room: number;
  skip?: (dataset: string, day: string) => boolean;
  /** Requests per day measured last time, per reader. */
  measured?: Partial<Record<ReaderId, number>>;
  /** item_traffic is priced by the viewed items it will read. */
  itemCount?: number;
  notAvailable?: Record<string, Record<string, string>>;
  /**
   * Batch 7 A2: days expiring on or before this day (YYYY-MM-DD) are planned first, over every
   * reader, before any other day: a reader with many days about to be lost is not held back to
   * one job a turn by readers whose oldest day still has weeks left.
   */
  urgentBy?: string;
}): CatchupJob[] {
  // reader -> day -> earliest expiry over the datasets that hole holds
  const perReader = new Map<ReaderId, Map<string, string>>();
  const settling = new Map<ReaderId, Set<string>>();
  for (const [dataset, days] of Object.entries(args.holes)) {
    const reader = HOLE_READER_V2[dataset];
    if (!reader || !args.readers.includes(reader)) continue;
    const w = windowOf(dataset, args.windows);
    for (const day of days) {
      if (args.skip?.(dataset, day) || args.notAvailable?.[dataset]?.[day]) continue;
      const expiry = expiryOf(day, w);
      if (SETTLING_DATASETS.has(dataset)) settling.set(reader, (settling.get(reader) ?? new Set<string>()).add(day));
      const days = perReader.get(reader) ?? new Map<string, string>();
      const have = days.get(day);
      if (have === undefined || expiry < have) days.set(day, expiry);
      perReader.set(reader, days);
    }
  }
  const sorted = new Map<ReaderId, [string, string][]>();
  for (const [reader, days] of perReader) sorted.set(reader, [...days.entries()].sort((a, b) => a[1].localeCompare(b[1]) || a[0].localeCompare(b[0])));
  const urgentBy = args.urgentBy;
  type Phase = (expiry: string, reader: ReaderId, day: string) => boolean;
  // R0.N5: the settling datasets' days first (oldest first within), then the 0.3.42 order unchanged
  const settlingPhase: Phase = (_expiry, reader, day) => settling.get(reader)?.has(day) === true;
  // only when the budget cannot serve every hole: with room for all of them the 0.3.42 order is unchanged
  const costFor = (reader: ReaderId): number =>
    reader === "item_traffic" ? Math.max(1, args.itemCount ?? 1) : Math.max(1, args.measured?.[reader] ?? CATCHUP_DAY_COST_V2[reader] ?? (CATCHUP_DAY_COST[reader] ?? 3));
  let demand = 0;
  for (const [reader, days] of perReader) demand += READER_PAGE_LOAD_COST_CATCHUP_TAB + days.size * costFor(reader);
  const limited = settling.size > 0 && demand > args.room;
  const phases: Phase[] = [...(limited ? [settlingPhase] : []), ...(urgentBy === undefined ? [() => true] : [(expiry: string) => expiry <= urgentBy, (expiry: string) => expiry > urgentBy])];
  const taken = new Map<ReaderId, Set<string>>();
  const costOf = (reader: ReaderId): number =>
    reader === "item_traffic" ? Math.max(1, args.itemCount ?? 1) : Math.max(1, args.measured?.[reader] ?? CATCHUP_DAY_COST_V2[reader] ?? (CATCHUP_DAY_COST[reader] ?? 3));
  const jobs: CatchupJob[] = [];
  let room = args.room;
  for (const inPhase of phases) {
    const queues = new Map<ReaderId, string[]>();
    for (const [reader, days] of sorted) {
      queues.set(reader, days.filter(([d, e]) => !taken.get(reader)?.has(d) && inPhase(e, reader, d)).map(([d]) => d));
    }
    for (;;) {
      const order = [...queues.entries()].filter(([, q]) => q.length > 0).sort((a, b) => (perReader.get(a[0])?.get(a[1][0] as string) ?? "").localeCompare(perReader.get(b[0])?.get(b[1][0] as string) ?? ""));
      if (order.length === 0) break;
      let planned = false;
      for (const [reader, queue] of order) {
        const cost = costOf(reader);
        const cap = AFFILIATE_PAGE_READERS.has(reader) ? AFFILIATE_DAYS_PER_TURN : Number.MAX_SAFE_INTEGER;
        const fit = Math.max(1, Math.min(cap, Math.floor(CATCHUP_TURN_CAP / cost)));
        // the first day is always taken (min 1); the job also pays its page load
        const take = Math.min(fit, queue.length);
        const charge = READER_PAGE_LOAD_COST_CATCHUP_TAB + take * cost;
        if (charge > room) {
          const afford = Math.floor((room - READER_PAGE_LOAD_COST_CATCHUP_TAB) / cost);
          if (afford < 1) continue;
          const days = queue.splice(0, afford);
          room -= READER_PAGE_LOAD_COST_CATCHUP_TAB + days.length * cost;
          jobs.push({ reader, days });
          taken.set(reader, new Set([...(taken.get(reader) ?? []), ...days]));
          planned = true;
          continue;
        }
        const days = queue.splice(0, take);
        room -= charge;
        jobs.push({ reader, days });
        taken.set(reader, new Set([...(taken.get(reader) ?? []), ...days]));
        planned = true;
      }
      if (!planned) break;
    }
  }
  return jobs;
}


// -- R0.N5: the closed-day re-read, kept locally too -------------------------------------------------

/** Every dataset a hole day can be read for (the catch-up lane's table): the daily datasets of the re-read. */
export const DAILY_DATASETS: readonly string[] = Object.keys(HOLE_READER_V2);

/** dataset -> days posted before they settled (A4: captured less than 24 h after the day closed, GMT+7). */
export type EarlyReads = Record<string, string[]>;
const EARLY_KEPT = 120;

/**
 * A day read before it settled is read again once it has: record the days a job posted (`posted` by dataset) at `nowMs`.
 * A day at or before settledThrough(nowMs) is a settled read and leaves the ledger; a later day enters it.
 */
export function noteEarlyReads(ledger: EarlyReads | undefined, posted: Record<string, readonly string[]>, nowMs: number): EarlyReads {
  const settled = settledThrough(nowMs);
  const out: EarlyReads = { ...(ledger ?? {}) };
  for (const [dataset, days] of Object.entries(posted)) {
    if (!DAILY_DATASETS.includes(dataset)) continue;
    const early = days.filter((d) => d > settled);
    const keep = (out[dataset] ?? []).filter((d) => !days.includes(d));
    const next = [...new Set([...keep, ...early])].sort().slice(-EARLY_KEPT);
    if (next.length > 0) out[dataset] = next;
    else delete out[dataset];
  }
  return out;
}

/** The ledger's days that have settled by now: holes to read again (before today, inside the dataset window). */
export function earlyReadHoles(ledger: EarlyReads | undefined, nowMs: number, today: string, windows?: Record<string, number>): Record<string, string[]> {
  const settled = settledThrough(nowMs);
  const out: Record<string, string[]> = {};
  for (const [dataset, days] of Object.entries(ledger ?? {})) {
    const floor = dayMinus(today, windows?.[dataset] ?? DEFAULT_WINDOW_DAYS);
    const due = days.filter((d) => d <= settled && d < today && d >= floor);
    if (due.length > 0) out[dataset] = due;
  }
  return out;
}

/** Fold the ledger's due days into the backend's hole lists (a day the backend names already is kept once). */
export function mergeEarlyHoles(datasets: Record<string, string[]>, due: Record<string, string[]>): Record<string, string[]> {
  const out = { ...datasets };
  for (const [dataset, days] of Object.entries(due)) out[dataset] = [...new Set([...(out[dataset] ?? []), ...days])].sort();
  return out;
}


// -- R0-shope-overview (0.3.44): one shop-totals job over every missing day, first in the run -----------------

/** The most days one shop-totals job reads (the 30-day dataset window; 1 request a day). */
export const SHOP_TOTALS_JOB_MAX_DAYS = 30;

/**
 * The days of the run's one shop_totals job (v2): the days the fresh lane planned plus every day the server still
 * lists for shop_overview (missing or a settled re-read), less the days Shopee will not give (`notAvailable`) and
 * those read today. Oldest first (closest to expiry), as many as `room` affords: a page load plus 1 request a day.
 */
export function shopTotalsDays(args: {
  planned?: readonly string[];
  holes?: readonly string[];
  notAvailable?: Record<string, string>;
  readToday?: readonly string[];
  room: number;
  perDay?: number;
}): string[] {
  const all = new Set<string>(args.planned ?? []);
  for (const day of args.holes ?? []) {
    if (args.notAvailable?.[day] || (args.readToday ?? []).includes(day)) continue;
    all.add(day);
  }
  const perDay = Math.max(1, args.perDay ?? CATCHUP_DAY_COST_V2.shop_totals ?? 1);
  const fit = Math.floor((args.room - READER_PAGE_LOAD_COST_CATCHUP_TAB) / perDay);
  if (fit < 1) return [];
  return [...all].sort().slice(0, Math.min(fit, SHOP_TOTALS_JOB_MAX_DAYS));
}

/** Shop-totals job(s) first, the rest in their order (a spent budget then never leaves the shop totals unread). */
export function totalsFirst<T extends { id: string }>(jobs: readonly T[]): T[] {
  return [...jobs.filter((j) => j.id === "shop_totals"), ...jobs.filter((j) => j.id !== "shop_totals")];
}
