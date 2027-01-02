// The tab-opening schedule (ADR-120 d.14): once a day the Connector opens the Seller Centre
// report pages itself, ONE background tab at a time, lets the page hook read each page's own
// endpoints, closes the tab, and moves on after a gap. Read-only, the seller's own session.
// It never clicks anything. A login wall or CAPTCHA on one page, while a page of the other Seller
// Centre section read fine in this run, blocks that page only (0.3.22, "blocked:login"); a second
// one in the same section blocks the section's other pages; anything else stops the whole run.
//
// An MV3 service worker can be stopped at any time, so the run is a state machine kept in
// chrome.storage.local and advanced by events (alarm, tab ready, page result, tab closed).
// Chrome is injected (SchedulerDeps) so the whole thing is unit-tested with fakes.

import { DAILY_REQUEST_BUDGET } from "../../../core/config";
import {
  AFFILIATE_READER_IDS,
  FRESH_LANE_AFFILIATE_CAP,
  FRESH_LANE_CAPS,
  EVENING_PASS_JITTER_MINUTES,
  EVENING_PASS_MINUTE_GMT7,
  MAIN_PASS_JITTER_MINUTES,
  MAIN_PASS_MINUTE_GMT7,
  SECOND_PASS_RESERVE,
  STOCK_LANE_DEFAULT_REQUESTS,
  STOCK_LANE_MAX_REQUESTS,
  ADS_CATCHUP_DAYS,
  ADS_HISTORY_DAY_COST,
  ADS_HISTORY_DAYS,
  ADS_HISTORY_DAYS_PER_RUN,
  ADS_JOB_TIMEOUT_MS,
  AFFILIATE_HISTORY_WINDOWS,
  AFFILIATE_WINDOW_DAYS,
  ADS_DETAIL_MAX_CAMPAIGNS,
  ADS_SHOP_KEYWORD_MAX_CAMPAIGNS,
  ADS_PRODUCTS_MAX_CAMPAIGNS,
  type Dataset,
  HELD_DATASETS,
  ORDER_INCOME_FIRST_RUN_DAYS,
  ORDER_INCOME_MAX_PER_DAY,
  ORDER_INCOME_MAX_FAILED_DAYS,
  ORDER_INCOME_QUEUE_DAYS,
  ORDER_INCOME_QUEUE_MAX,
  ORDER_CATCHUP_FIRST_DAYS,
  ORDER_BACKFILL_DAY_COST,
  ORDER_CATCHUP_MAX_DAYS,
  ORDER_CATCHUP_OVERLAP_DAYS,
  ORDER_INCOME_UNSETTLED,
  ORDER_LINES_COMPLETION,
  UNSETTLED_MAX_PER_RUN,
  ORDER_LINES_BACKFILL,
  ORDER_LINES_ONESHOT,
  ORDER_ONESHOT_MAX_DAYS,
  ORDERS_JOB_TIMEOUT_MS,
  READER_KICK_DELAY_MINUTES,
  READER_KICK_RETRY_MINUTES,
  READER_BEAT_GAP_MS,
  READER_STALL_MS,
  READER_PROGRESS_TICK_MS,
  READER_REREAD_DELAY_MINUTES,
  READER_FAIL_ATTEMPTS_PER_DAY,
  OPEN_RETRY_DELAYS_MS,
  AFFILIATE_EMPTY_SETTLED_DAYS,
  READER_REREAD_MAX_PER_DAY,
  STOCK_MAX_ATTEMPTS_PER_DAY,
  STOCK_READ_HOUR_GMT7,
  STOCK_READ_MINUTE,
  TRAFFIC_OVERVIEW_CATCHUP_DAYS,
  READER_BLOCK_CAPTCHA_MS,
  READER_BLOCK_LOGIN_MS,
  READER_BLOCK_TRAFFIC_MS,
  trafficCheckUrl,
  READER_BLOCK_RATE_MS,
  READER_PAGE_LOAD_COST,
  SHOP_TOTALS_BACKFILL_DAYS,
  SHOP_TOTALS_REFRESH_DAYS,
  SHOP_TOTALS_SOFT_DRIFT_TRIES_PER_DAY,
  READER_CAPTURE_JOB_TIMEOUT_MS,
  READER_DATASETS,
  READER_IDS,
  READER_RELOAD_ONCE,
  PASSWORD_MODAL_WAIT_MS,
  READER_JOB_TIMEOUT_MS,
  READER_LOAD_GRACE_MS,
  READER_PAGE_GAP_JITTER_MS,
  READER_PAGE_GAP_MS,
  READER_WATCHDOG_ALARM_MINUTES,
  type ReaderDataset,
  type ReaderId,
  STANDBY_TAKEOVER_MINUTE_GMT7,
  readerActive,
  schedulerActive,
  TRAFFIC_CATCHUP_DAYS,
  TRAFFIC_JOB_TIMEOUT_MS,
  TRAFFIC_MAX_ITEMS,
  CONTENT_READY_MINUTE_GMT7,
  BUYER_VOUCHER_MAX_PER_RUN,
} from "../config";
import { buyerVoucherOrders, completedOrders, incomeReadIds, isBuyerOnlyAnswer, PAGE_FIX_MAX_FAILS, skuLessOrders, unsettledOrders, zeroRowsStep } from "../orders-map";
import { viewedItemIds } from "../product-period-map";
import { activeItemIds, adsDayAnswer, completedTrafficDays, ongoingAdsCampaigns } from "../reader-map";
import { softTotalsDays } from "../totals-map";
import type { CaptureOutcome } from "./connector";
import { CATCHUP_URGENT_DAYS, catchupPlans, catchupSummary, daysLeft, earlyReadHoles, HOLE_READER_V2, mergeEarlyHoles, noteEarlyReads, isBackfillHole, parseReadDays, planCatchupTurns, shopTotalsDays, splitHoleDays, totalsFirst, trafficDaysRead, type ReadDays, withHoleDays } from "./catchup";
import type { ReadDaysQuery, TickV2 } from "../../../core/ingest/client";
import { READER_PAGES, readerPageUrl, readerSection } from "../endpoints";
import { answerCode, blockedPath, BUYER_NOT_SHOWN, classify, INCOME_NOT_SHOWN, type ReaderJob, type ReaderResponse, shopPlusCampaigns } from "../reader";
import { FLASH_PASS_COST, FLASH_SALE_READ_KEPT, settledRankings } from "../promotion-map";
import { gmt7Date, gmt7DateStart, lastFinishedDays } from "../../../core/time";
import { failuresToday, liftOnSession, noteNoResponse, noteResponse, stoppedToday, takeReport } from "../../../core/session-stop";
import {
  type IncomeQueued,
  type PlannedJob,
  type ReaderBlockReason,
  type ReaderRun,
  type ReaderSchedule,
  type AdsHistory,
  addRequests,
  refundRequests,
  holeRereadHold,
  spenderRequestsLeft,
  backfillRequestsLeft,
  type Lane,
  loadState,
  noteOthersUsed,
  readerRequestsLeft,
  requestsLeft,
  saveState,
  type TickRecord,
  type Storage,
  stoppedFor,
  type State,
} from "./state";

export const READER_RUN_ALARM = "juli-reader-run";
export const READER_WATCHDOG_ALARM = "juli-reader-watch";
/** 0.3.19: a one-off start (after pairing, a service-worker start, or a retry after a busy tick). */
export const READER_KICK_ALARM = "juli-reader-kick";
/** 0.3.38: retry kicks armed after an expired (3 h) run, per VN day. */
export const EXPIRED_RETRY_KICKS_PER_DAY = 2;
/** 0.3.19: the fixed daily 06:30 GMT+7 stock read (the product list only). */
export const STOCK_ALARM = "juli-stock-run";
const TICK_LOG_KEPT = 20;
/** 0.3.22: walls in a row in one section that block its remaining pages for the run. */
export const SECTION_WALLS_BLOCK = 2;
/** 0.3.58: the Seller Centre section of the Phân tích bán hàng pages (readerSection), which asks for the password per tab. */
const DATACENTER_SECTION = "datacenter";
const TRAFFIC_OVERVIEW_DONE_KEPT = 14;

/** 06:30 GMT+7 of a GMT+7 day, in ms. */
export function stockDueAt(day: string): number {
  return (gmt7DateStart(day) + STOCK_READ_HOUR_GMT7 * 3600 + STOCK_READ_MINUTE * 60) * 1000;
}

/** The next 06:30 GMT+7 strictly after `nowMs` (the stock alarm's `when`). */
export function nextStockAt(nowMs: number): number {
  const today = stockDueAt(gmt7Date(Math.floor(nowMs / 1000)));
  return today > nowMs ? today : today + 86_400_000;
}

/** The GMT+7 day `n` days before `day`. */
export function dayMinus(day: string, n: number): string {
  return gmt7Date(gmt7DateStart(day) - n * 86_400);
}

/** The GMT+7 day `n` days after `day`. */
export function dayPlus(day: string, n: number): string {
  return gmt7Date(gmt7DateStart(day) + n * 86_400);
}

/** 0.3.38 (contract 9): when the main pass of a GMT+7 day may start: 06:35 plus 0-25 minutes of jitter, ms. */
export function mainStartAt(day: string, random: number): number {
  const jitter = Math.min(MAIN_PASS_JITTER_MINUTES, Math.floor(random * (MAIN_PASS_JITTER_MINUTES + 1)));
  return (gmt7DateStart(day) + (MAIN_PASS_MINUTE_GMT7 + jitter) * 60) * 1000;
}

/** 0.3.42 (R2-2): when the day's evening pass may start (20:35 GMT+7 plus 0-25 minutes of jitter), ms. */
export function eveningStartAt(day: string, random: number): number {
  const jitter = Math.min(EVENING_PASS_JITTER_MINUTES, Math.floor(random * (EVENING_PASS_JITTER_MINUTES + 1)));
  return (gmt7DateStart(day) + (EVENING_PASS_MINUTE_GMT7 + jitter) * 60) * 1000;
}

/**
 * 0.3.42 (R2-2, D417 b): which planned jobs a pass of a v2 day reads. The main pass reads today's fresh pages only;
 * the second pass the pages the main pass did not finish, then catch-up; the evening pass catch-up, then history.
 */
export function passJobs(
  pass: "main" | "second" | "evening",
  fresh: readonly PlannedJob[],
  catchup: readonly PlannedJob[],
  history: readonly PlannedJob[],
): PlannedJob[] {
  const catchupLane = catchup.map((job) => ({ ...job, lane: "catchup" as Lane }));
  if (pass === "main") return [...fresh];
  if (pass === "second") return [...fresh.map((job) => ({ ...job, lane: "second" as Lane })), ...catchupLane];
  return [...catchupLane, ...history.map((job) => ({ ...job, lane: "history" as Lane }))];
}

/** D618 (0.3.53): an earlier day's evening pass was armed and never ran (Chrome closed after 20:35 GMT+7). One record, so never stacked. */
export function missedEvening(sched: { evening?: { day: string; done?: boolean } }, today: string): boolean {
  return !!sched.evening && sched.evening.day < today && !sched.evening.done;
}

/** The next main-pass start strictly after `nowMs` (the daily alarm's `when`). */
export function nextMainAt(nowMs: number, random: number): number {
  const today = gmt7Date(Math.floor(nowMs / 1000));
  const at = mainStartAt(today, random);
  return at > nowMs ? at : mainStartAt(dayPlus(today, 1), random);
}

/** 09:30 GMT+7 of a GMT+7 day, ms: the standby's daily takeover (contract 2.4). */
export function takeoverTimeOf(day: string): number {
  return (gmt7DateStart(day) + STANDBY_TAKEOVER_MINUTE_GMT7 * 60) * 1000;
}

/** An outcome after which the reader needs no second try today. */
export function finalOutcome(outcome: string | undefined): boolean {
  if (outcome === undefined) return false;
  const head = outcome.split("|")[0] ?? "";
  return head.startsWith("done") || head === "blocked:no_permission" || OUTCOME_EMPTY.has(head);
}

/**
 * 0.3.39 (D379): an affiliate period read whose days (yesterday when the job names none) are all within the
 * last AFFILIATE_EMPTY_SETTLED_DAYS finished days: an "empty" answer there may only mean Shopee has not filled it yet.
 */
export function affiliateDaysRecent(days: readonly string[] | undefined, nowMs: number): boolean {
  const recent = lastFinishedDays(nowMs, AFFILIATE_EMPTY_SETTLED_DAYS);
  return (days && days.length > 0 ? days : recent.slice(0, 1)).every((day) => recent.includes(day));
}

/**
 * 0.3.39 (D379): readers whose page loads still count against their fresh cap: order_income opens one page per
 * order, so its cap is a cap on pages (100 requests = 10 order pages); every other cap is for the page's own calls.
 */
const PAGE_LOAD_IN_CAP: ReadonlySet<string> = new Set(["order_income"]);

/** The lane cap, in requests, a reader's fresh job may use over the day (contract 8). */
export function freshCap(id: ReaderId): number | undefined {
  if ((AFFILIATE_READER_IDS as readonly string[]).includes(id)) return FRESH_LANE_AFFILIATE_CAP;
  return FRESH_LANE_CAPS[id];
}

/** The day's budget room of a lane for one job: its cap minus what it spent, never more than `dayLeft`. */
export function jobBudgetOf(args: {
  dayLeft: number;
  lane: Lane;
  id: ReaderId;
  spent: (id: string) => number;
  secondHold: boolean;
  stockCost?: number;
}): number {
  const { dayLeft, lane, id, spent } = args;
  if (lane === "stock") {
    const cap = Math.min(STOCK_LANE_MAX_REQUESTS, Math.max(STOCK_LANE_DEFAULT_REQUESTS, args.stockCost ?? 0));
    return Math.max(0, Math.min(cap - spent("stock"), dayLeft));
  }
  if (lane === "fresh") {
    const cap = freshCap(id);
    if (cap === undefined) return dayLeft;
    const used = (AFFILIATE_READER_IDS as readonly string[]).includes(id) ? AFFILIATE_READER_IDS.reduce((sum, a) => sum + spent(a), 0) : spent(id);
    return Math.max(0, Math.min(cap - used, dayLeft));
  }
  // catch-up / history keep the second pass's hold back until that pass starts
  const hold = args.secondHold && lane !== "second" ? SECOND_PASS_RESERVE : 0;
  return Math.max(0, dayLeft - hold);
}

/**
 * Verify F3 (0.3.53): what the widened orders job (D624, the catch-up lane) may spend. It was planned on the
 * backfill's room (`holeRoom`: the day's budget minus the 250 kept for today's readers), ORDER_BACKFILL_DAY_COST a day
 * back to its `sinceDay`: it never spends more than that, nor more than the backfill's room left now, so today's
 * other fresh readers keep their caps out of the reserve. Undefined for any other job.
 */
export function widenedOrdersCap(job: Pick<PlannedJob, "id" | "orderBackfill" | "sinceDay" | "lane">, today: string, backfillLeft: number): number | undefined {
  if (job.id !== "orders" || !job.orderBackfill || !job.sinceDay || job.lane !== "catchup") return undefined;
  const days = Math.max(1, Math.round((gmt7DateStart(today) - gmt7DateStart(job.sinceDay)) / 86_400));
  return Math.max(0, Math.min(days * ORDER_BACKFILL_DAY_COST, backfillLeft));
}

/**
 * Verify F3: the grant of the widened orders job in a run. Never more than its lane grants (`room`) or its planned cap;
 * the fresh readers still to come in this run keep their caps (`laterFresh`, what their caps have left today) out of
 * what the day has left; and never less than the usual orders job would have been granted (`freshGrant`: yesterday's
 * orders are read first, newest first).
 */
export function widenedOrdersGrant(args: { room: number; cap: number; dayLeft: number; laterFresh: number; freshGrant: number }): number {
  const widened = Math.min(args.cap, Math.max(0, args.dayLeft - args.laterFresh));
  return Math.min(args.room, Math.max(args.freshGrant, widened));
}

/**
 * R2-1 (D687): what the fresh readers still to come in a run may spend today: each reader's cap minus its spend; the
 * affiliate readers share ONE cap (FRESH_LANE_AFFILIATE_CAP, as `jobBudgetOf` charges them), counted once however
 * many of them are planned.
 */
export function laterFreshRoom(later: readonly PlannedJob[], spent: (id: string) => number): number {
  const fresh = later.filter((job) => (job.lane ?? "fresh") === "fresh" && !job.historyDays && !job.history);
  const isAffiliate = (id: string) => (AFFILIATE_READER_IDS as readonly string[]).includes(id);
  const own = fresh.filter((job) => !isAffiliate(job.id)).reduce((sum, job) => sum + Math.max(0, (freshCap(job.id) ?? 0) - spent(job.id)), 0);
  const affiliate = fresh.some((job) => isAffiliate(job.id))
    ? Math.max(0, FRESH_LANE_AFFILIATE_CAP - AFFILIATE_READER_IDS.reduce((sum, id) => sum + spent(id), 0))
    : 0;
  return own + affiliate;
}

/** The day the orders job reads back to: the first run 14 days; later the last complete read minus 3, at most 30. */
export function ordersSinceDay(today: string, coveredDay: string | undefined): string {
  if (!coveredDay) return dayMinus(today, ORDER_CATCHUP_FIRST_DAYS);
  const since = dayMinus(coveredDay, ORDER_CATCHUP_OVERLAP_DAYS);
  const floor = dayMinus(today, ORDER_CATCHUP_MAX_DAYS);
  return since < floor ? floor : since;
}

/**
 * batch-1124-a S1 (owner decision #48): the day the orders job reads back to for the server's
 * order_lines_backfill days, or undefined (no such day, or none within what the backfill's part of
 * the budget affords this run: `room` / ORDER_BACKFILL_DAY_COST days back from today, at most
 * ORDER_CATCHUP_MAX_DAYS). Only days older than the usual `sinceDay` extend the read.
 */
export function orderBackfillSinceDay(today: string, sinceDay: string, holes: Record<string, string[]> | undefined, room: number): string | undefined {
  const days = [...new Set([...(holes?.[ORDER_LINES_BACKFILL] ?? []), ...(holes?.[ORDER_INCOME_UNSETTLED] ?? []), ...(holes?.[ORDER_LINES_COMPLETION] ?? [])])].sort();
  const depth = Math.min(ORDER_CATCHUP_MAX_DAYS, Math.floor(Math.max(0, room) / ORDER_BACKFILL_DAY_COST));
  if (depth <= 0) return undefined;
  // D617 (0.3.53): a server-named one-shot day is read once past the 30-day depth (up to 90 days), whenever there is room
  const oneshotFloor = dayMinus(today, ORDER_ONESHOT_MAX_DAYS);
  const oneshot = (holes?.[ORDER_LINES_ONESHOT] ?? []).filter((day) => day >= oneshotFloor && day < sinceDay && day < today).sort()[0];
  const floor = dayMinus(today, depth);
  const handed = days.find((day) => day >= floor && day < sinceDay && day < today);
  if (oneshot !== undefined && (handed === undefined || oneshot < handed)) return oneshot;
  return handed;
}

/** D624 / D617 (0.3.53): the day widens the orders read (an order_lines_backfill or one-shot day, not only a list depth). */
function widensOrders(day: string | undefined, holes: Record<string, string[]> | undefined, v2: boolean | undefined): boolean {
  if (day === undefined) return false;
  if (!v2) return true;
  return (holes?.[ORDER_LINES_BACKFILL] ?? []).includes(day) || (holes?.[ORDER_LINES_ONESHOT] ?? []).includes(day);
}

/**
 * D624 (0.3.53): the orders page is due for the server's handout today (an order_lines_backfill or one-shot day it can
 * afford), even when Juli already holds yesterday's orders (`already_fresh`), which until 0.3.53 skipped the page.
 */
function ordersHandoutDue(
  today: string,
  args: { ordersDay?: string; ordersAgain?: boolean; ordersCoveredDay?: string; holes?: Record<string, string[]>; holeRoom?: number; v2?: boolean },
): boolean {
  // verify F4: a handout day is planned at most once a VN day (a same-day "Đồng bộ" reads the usual window only)
  if (args.ordersDay === today) return false;
  const day = orderBackfillSinceDay(today, ordersSinceDay(today, args.ordersCoveredDay), args.holes, args.holeRoom ?? 0);
  return widensOrders(day, args.holes, args.v2);
}

/** What the scheduler tells Juli about a tick (0.3.19): metadata only, never a body. */
export interface TickReport {
  kind: "run" | "skip";
  trigger: string;
  result: string;
  day: string;
  at: string;
  outcomes?: Record<string, string>;
  /** 0.3.38 (contract 6.3): set only when the day's read-days answer had `contract >= 2`. */
  v2?: TickV2;
}
/** 0.3.29 (F4.6): the affiliate pages that read a period (an empty answer after the programme showed data is an error). */
const AFFILIATE_PERIOD_READERS: ReadonlySet<ReaderId> = new Set<ReaderId>(["affiliate_kols", "affiliate_products", "affiliate_commissions", "affiliate_content"]);
/** A run older than this is a crash leftover and is dropped. */
const RUN_MAX_AGE_MS = 3 * 3_600_000;
const ADS_DONE_KEPT = 14;
const TRAFFIC_DONE_KEPT = 14;

export interface SchedulerTabs {
  /** Open `url` in a background (inactive) tab; the tab id, or undefined when it could not open. */
  open(url: string): Promise<number | undefined>;
  close(tabId: number): Promise<void>;
  send(tabId: number, message: unknown): Promise<unknown>;
  /** 0.3.39 (D379): show the tab (the page's second load after "needs_template"); absent = never shown. */
  focus?(tabId: number): Promise<void>;
  /** Whether the tab still exists and its URL (undefined when the host is not visible to us). */
  inspect(tabId: number): Promise<{ open: boolean; url?: string; discarded?: boolean }>;
}

export interface SchedulerAlarms {
  create(name: string, info: { when?: number; delayInMinutes?: number; periodInMinutes?: number }): Promise<void>;
  clear(name: string): Promise<unknown>;
  /** batch 8 (0.3.40): whether the alarm exists (chrome.alarms.get); absent = never checked. */
  get?(name: string): Promise<unknown>;
}

/** What Ops sees of a stop: which reader, which page, what happened and when (never a body). */
export interface BlockEvent {
  reader: string;
  page: string;
  /** 0.3.26: "no_permission" blocks one page (never the run), so it is not a ReaderBlockReason. */
  status: ReaderBlockReason | "no_permission";
  code?: string;
  at: string;
}

export interface SchedulerDeps {
  storage: Storage;
  tabs: SchedulerTabs;
  alarms: SchedulerAlarms;
  /** Posts a finished job's responses (the Connector). */
  sink: {
    postReader(job: ReaderJob, responses: ReaderResponse[]): Promise<Record<string, string>>;
    /** A stop that halts every reader (CAPTCHA, login wall, 429 / 403): told to Juli so Ops can see it. */
    reportBlock?(event: BlockEvent): Promise<void>;
    /** 0.3.19: a finished run, or a tick that skipped (each distinct result once a day), told to Juli. */
    reportTick?(report: TickReport): Promise<void>;
    /** 0.3.29 (F4.2, contract C2): the backend's hole list (undefined when it could not be read). */
    readDays?(query?: ReadDaysQuery): Promise<ReadDays | undefined>;
    /** 7b: hashes an order number with the shop's key (to match the orders Juli lists as unpaid). */
    orderRefHasher?(): Promise<((orderNumber: string) => Promise<string>) | undefined>;
    /** 0.3.29 (F4.2): reopen these days of the per-day backfill (the mydata item datasets). */
    queueBackfillHoles?(datasets: Record<string, string[]>): Promise<void>;
  };
  /** The 30-day backfill has a day in flight: do not start a run on top of it. */
  backfillBusy: () => Promise<boolean>;
  /** 0.3.28 (F5.4): a fill / revert job's tab is open: no reader page opens until it is gone. */
  fillTabOpen?: () => Promise<boolean>;
  origin: string;
  version: string;
  now: () => number;
  random?: () => number;
  /** Best effort: call `fn` after `ms` (the watchdog alarm is the guarantee). */
  later?: (ms: number, fn: () => void) => void;
  /** The readers a run may open, in order (default READER_IDS). */
  readers?: readonly ReaderId[];
  /** The 06:30 stock run (default on; off in tests of the daily run alone). */
  stockRun?: boolean;
}

/** The pages to open today, in order: products, vouchers, ads (one tab, several days), health. */
/**
 * batch-1220-w3 ETL-G2 (verifier finding 6): datasets a reader may post or not on a day (a day with
 * no ads time graph posts no ads_hourly). They never decide whether the reader is fresh, so adding
 * one to a reader adds no request.
 */
const FRESHNESS_OPTIONAL: ReadonlySet<string> = new Set(["ads_hourly"]);
const freshnessDatasets = (id: ReaderId): readonly string[] => READER_DATASETS[id].filter((d) => !FRESHNESS_OPTIONAL.has(d));

export function planJobs(args: {
  shopId: string | undefined;
  nowMs: number;
  stopped: ReadonlySet<Dataset>;
  adsDone: readonly string[];
  trafficDone?: readonly string[];
  /** The GMT+7 day the list's campaign settings were last posted (Connector 0.3.11). */
  adsSettingsDay?: string;
  /** Shop totals (0.3.11): the day they last posted; whether the 30-day backfill is done for this shop. */
  totalsDay?: string;
  totalsBackfilled?: boolean;
  /** The day the 30-day product table was last read and posted (0.3.12). */
  productPeriodDay?: string;
  ordersDay?: string;
  /** The day the per-order income was last read. */
  incomeDay?: string;
  /** The shop whose affiliate history is posted already (0.3.17). */
  affiliateHistoryShop?: string;
  /** Shop traffic days already posted by the traffic reader (0.3.19). */
  trafficOverviewDone?: readonly string[];
  /** Orders: the day of the last complete by-date read (0.3.19). */
  ordersCoveredDay?: string;
  /** The product list was read (with stock) today after 06:30 and its ids are known: not again today. */
  productsFresh?: boolean;
  /** Older ads days of the once-per-shop history to read in this run (0.3.19), newest first. */
  adsHistoryDays?: readonly string[];
  held?: ReadonlySet<ReaderDataset>;
  readers?: readonly ReaderId[];
  /** 0.3.29 (F4.2): the hole list (dataset -> missing days), the requests the backfill's part of the budget still has, and the product count. */
  holes?: Record<string, string[]>;
  holeRoom?: number;
  itemCount?: number;
  /**
   * 0.3.38 (contract 3.1): the read-days answer had `contract >= 2`. The fresh lane then reads yesterday
   * only (the catch-up plan comes from the answer alone, see planCatchupTurns), a reader whose datasets
   * Juli holds for yesterday already (`alreadyFresh`) is skipped, and yesterday's days read today
   * (`readToday`) are not asked again.
   */
  v2?: boolean;
  alreadyFresh?: ReadonlySet<string>;
  readToday?: Record<string, string[]>;
  /** The product list's ids are known locally: the product read may be skipped when Juli holds it. */
  haveItemIds?: boolean;
  /** R0-shope-overview (0.3.44): a manual rerun reads the order list (and the incomes) again, whatever was read today. */
  ordersAgain?: boolean;
}): PlannedJob[] {
  const todayDay = gmt7Date(Math.floor(args.nowMs / 1000));
  const yday = lastFinishedDays(args.nowMs, 1)[0] as string;
  const holesIn = args.v2 ? undefined : args.holes;
  const finishedDays = (count: number): string[] => (args.v2 ? [yday] : lastFinishedDays(args.nowMs, count));
  const readTodayFor = (id: ReaderId): boolean =>
    args.v2 === true && freshnessDatasets(id).every((d) => (args.readToday?.[d] ?? []).includes(yday));
  const held = args.held ?? HELD_DATASETS;
  const todayJobs: PlannedJob[] = [];
  const backfillJobs: PlannedJob[] = [];
  const room = args.holeRoom ?? 0;
  for (const id of args.readers ?? READER_IDS) {
    if (!readerActive(id, args.shopId)) continue;
    // A page is only worth opening while at least one of its datasets can be posted.
    const postable = READER_DATASETS[id].some((dataset) => !held.has(dataset as ReaderDataset) && !args.stopped.has(dataset));
    if (!postable) continue;
    if (args.v2 && args.alreadyFresh && args.alreadyFresh.size > 0 && freshnessDatasets(id).every((d) => args.alreadyFresh?.has(d))) {
      // item_traffic reads the ids the product list read: keep that read while no id is known
      // D624 (0.3.53): yesterday's orders held is no reason to skip the server's older order days handed out for a read
      if (!(id === "products" && !args.haveItemIds) && !(id === "orders" && ordersHandoutDue(todayDay, args))) continue;
    }
    if (id === "products") {
      if (!args.productsFresh) todayJobs.push({ id });
    } else if (id === "traffic") {
      const catchUp = finishedDays(1 + TRAFFIC_OVERVIEW_CATCHUP_DAYS).filter((day) => !(args.trafficOverviewDone ?? []).includes(day) && !(readTodayFor(id) && day === yday));
      const split = splitHoleDays(id, catchUp, holesIn, room, 0);
      if (split.today.length > 0) todayJobs.push({ id, days: split.today });
      if (split.backfill.length > 0) backfillJobs.push({ id, days: split.backfill });
    } else if (id === "ads") {
      const catchUp = finishedDays(1 + ADS_CATCHUP_DAYS).filter((day) => !args.adsDone.includes(day) && !(readTodayFor(id) && day === yday));
      const split = splitHoleDays(id, catchUp, holesIn, room, 0);
      const settingsDue = args.adsSettingsDay !== undefined && args.adsSettingsDay !== todayDay;
      const historyDays = (args.adsHistoryDays ?? []).filter((day) => !catchUp.includes(day) && !split.backfill.includes(day));
      if (split.today.length > 0 || settingsDue) {
        todayJobs.push({ id, ...(split.today.length > 0 ? { days: split.today } : {}) });
      }
      if (split.backfill.length > 0) backfillJobs.push({ id, days: split.backfill });
      if (historyDays.length > 0) backfillJobs.push({ id, historyDays: [...historyDays] });
    } else if (id === "item_traffic") {
      const catchUp = finishedDays(1 + TRAFFIC_CATCHUP_DAYS).filter((day) => !(args.trafficDone ?? []).includes(day) && !(readTodayFor(id) && day === yday));
      const split = splitHoleDays(id, catchUp, holesIn, room, args.itemCount ?? 0);
      if (split.today.length > 0) todayJobs.push({ id, days: split.today });
      if (split.backfill.length > 0) backfillJobs.push({ id, days: split.backfill });
    } else if (id === "shop_totals") {
      if (args.totalsDay !== todayDay) {
        const count = args.totalsBackfilled ? SHOP_TOTALS_REFRESH_DAYS : SHOP_TOTALS_BACKFILL_DAYS;
        const split = splitHoleDays(id, finishedDays(count), holesIn, room, 0);
        if (split.today.length > 0) todayJobs.push({ id, days: split.today });
        if (split.backfill.length > 0) backfillJobs.push({ id, days: split.backfill });
      } else {
        const holeDays = splitHoleDays(id, [], holesIn, room, 0).backfill;
        if (holeDays.length > 0) backfillJobs.push({ id, days: holeDays });
      }
    } else if (id === "ads_products") {
      // 0.3.52 (D651, ETL-B9): the fresh job reads yesterday, one 1-day request per group campaign (the page's
      // own window is multi-day: never a per-day fact); hole days go to a backfill job, yesterday never twice
      const fresh = readTodayFor(id) ? [] : [yday];
      const split = splitHoleDays(id, [], holesIn, room, 0);
      todayJobs.push({ id, ...(fresh.length > 0 ? { days: fresh } : {}) });
      const backfill = split.backfill.filter((day) => !fresh.includes(day));
      if (backfill.length > 0) backfillJobs.push({ id, days: backfill });
    } else if (id === "ads_keywords") {
      // R0.N4: ads_keywords reads yesterday (no days = the reader's default) plus the backend's hole days
      const split = splitHoleDays(id, [], holesIn, room, 0);
      todayJobs.push({ id });
      if (split.backfill.length > 0) backfillJobs.push({ id, days: split.backfill });
    } else if (id === "product_period") {
      // The 30-day product table, once a day (one page open; at most PRODUCT_PERIOD_MAX_PAGES requests).
      if (args.productPeriodDay !== todayDay) todayJobs.push({ id });
    } else if (id === "orders") {
      if (args.ordersDay !== todayDay || args.ordersAgain) {
        const sinceDay = ordersSinceDay(todayDay, args.ordersCoveredDay);
        // verify F4: the handout widens the first orders read of the VN day only; a same-day re-read ("Đồng bộ", the
        // seller's manual run) reads the usual window, so a day the server has not cleared is not planned twice a day
        const backfill = args.ordersDay === todayDay ? undefined : orderBackfillSinceDay(todayDay, sinceDay, args.holes, room);
        // 0.3.38 (contract 5.2): the unsettled day list only reads the order list back far enough to find the named
        // refs; only an order_lines_backfill day may widen the "completed since" filter.
        const widens = widensOrders(backfill, args.holes, args.v2);
        // D624 (0.3.53): the widened read is planned on the backfill's room (`holeRoom`), so it runs on the catch-up
        // lane: under the orders fresh cap (40 requests) it stopped after about 10 days of orders
        todayJobs.push({ id, sinceDay: backfill ?? sinceDay, ...(widens ? { orderBackfill: true, lane: "catchup" as Lane } : {}) });
      }
    } else if (id === "order_income") {
      if (args.incomeDay !== todayDay || args.ordersAgain) todayJobs.push({ id });
    } else if (id === "returns") {
      // batch-1204 T2 (#319): the returns list by date range, the orders' window
      todayJobs.push({ id, sinceDay: ordersSinceDay(todayDay, args.ordersCoveredDay) });
    } else if (id === "affiliate_content") {
      // 0.3.32: yesterday's content is there from 13:30 GMT+7; earlier, its own read-back run reads it
      if (gmt7Minute(args.nowMs) >= CONTENT_READY_MINUTE_GMT7) todayJobs.push({ id });
    } else if (id === "affiliate") {
      // 0.3.58 (GAP-affiliate-fresh-read-folded-into-history): the 30-day window is read on every main pass;
      // the once-per-shop history is its own backfill job (history lane: evening pass). Before, the fresh read
      // rode inside the history job, which since 0.3.42 only the evening pass runs, so no fresh read happened.
      todayJobs.push({ id });
      if (args.shopId && args.affiliateHistoryShop !== args.shopId) backfillJobs.push({ id, history: affiliateHistoryWindows(args.nowMs) });
    } else {
      todayJobs.push({ id });
    }
  }
  return [...todayJobs, ...backfillJobs];
}

/**
 * The once-per-shop affiliate history (0.3.17): AFFILIATE_HISTORY_WINDOWS windows of 30 days
 * right before the regular 30-day window, newest first, each ≤ 31 days (Juli's period cap).
 */
export function affiliateHistoryWindows(nowMs: number): { start: string; end: string }[] {
  const recent = lastFinishedDays(nowMs, AFFILIATE_WINDOW_DAYS + AFFILIATE_WINDOW_DAYS * AFFILIATE_HISTORY_WINDOWS);
  const older = [...recent].sort().reverse().slice(AFFILIATE_WINDOW_DAYS);
  const windows: { start: string; end: string }[] = [];
  for (let i = 0; i < older.length; i += AFFILIATE_WINDOW_DAYS) {
    const chunk = older.slice(i, i + AFFILIATE_WINDOW_DAYS);
    windows.push({ start: chunk[chunk.length - 1] as string, end: chunk[0] as string });
  }
  return windows;
}

/**
 * An ads day is read when its campaigns were posted, or Shopee answered with no campaign of its own
 * (an empty list, or only shop-level entries). A day that came back with just the ROAS-target row
 * stays in the plan (F3, 0.3.11).
 */
export function adsDayRead(outcome: CaptureOutcome | undefined, responses: ReaderResponse[], day: string): boolean {
  if (outcome !== "posted" && outcome !== "ignored") return false;
  const answer = adsDayAnswer(responses, day);
  if (!answer.complete) return false;
  return outcome === "posted" || answer.withId === 0;
}

/** The ids of a fresh product-list read; the previous ids are kept when the read found none. */
/** The hook's detail as an outcome note: a short endpoint / http-status reason, nothing else. */
function outcomeNote(detail: unknown): string {
  return typeof detail === "string" ? detail.replace(/\s+/g, " ").trim().slice(0, 80) : "";
}

/**
 * 0.3.52 (D650, ETL-B10): the items of a traffic read: every active product of the last product list (status
 * normal, not unlisted: `activeItemIds`), the ones with views in the last product table first; a viewed product
 * that is not active is skipped. With no product list known yet, the viewed products. At most TRAFFIC_MAX_ITEMS.
 * (Until 0.3.48 only the viewed products were read, so an active product with no views in 30 days had no row.)
 */
export function trafficItemIds(active: readonly string[], viewed: readonly string[]): string[] {
  if (active.length === 0) return viewed.slice(0, TRAFFIC_MAX_ITEMS);
  const listed = new Set(active);
  const first = viewed.filter((id) => listed.has(id));
  const seen = new Set(first);
  return [...first, ...active.filter((id) => !seen.has(id))].slice(0, TRAFFIC_MAX_ITEMS);
}

/**
 * The group campaigns an ads_products job reads: the list's mpd campaigns, in list order, at most
 * ADS_PRODUCTS_MAX_CAMPAIGNS (D651 keeps 10, well above the group campaigns a shop runs; GMV Max per product is
 * read by the ads job).
 */
export function adsProductsCampaigns<T extends { kind?: string }>(campaigns: readonly T[]): T[] {
  return campaigns.filter((c) => c.kind === "mpd").slice(0, ADS_PRODUCTS_MAX_CAMPAIGNS);
}

function ids(responses: ReaderResponse[], previous: string[] | undefined): string[] | undefined {
  const fresh = activeItemIds(responses);
  return fresh.length > 0 ? fresh : previous;
}

/** 0.3.38 (contract 7): the (dataset, day, reason) entries of a job's post outcomes that say "unavailable:<reason>". */
export function unavailableDays(posted: Record<string, string>): { dataset: string; day: string; reason: string }[] {
  const out: { dataset: string; day: string; reason: string }[] = [];
  for (const [key, outcome] of Object.entries(posted)) {
    const m = /^([a-z_]+):(\d{4}-\d{2}-\d{2})/.exec(key);
    if (m && String(outcome).startsWith("unavailable:")) out.push({ dataset: m[1] as string, day: m[2] as string, reason: String(outcome).slice("unavailable:".length).replace(/[^A-Za-z0-9_:.-]/g, "_").slice(0, 40) });
  }
  return out;
}

/**
 * 0.3.39 (D379, FU-refused-code): the hole days of a job Shopee refused outright: every answer of the day came back
 * (HTTP 2xx) with the same Shopee error code, none was usable, and it is no login / rate / permission stop. Each of the
 * job's hole datasets gets `refused:<code>` for that day (the backend's not_available: the day is not asked again).
 */
export function refusedDays(job: Pick<PlannedJob, "id" | "days">, responses: readonly ReaderResponse[]): { dataset: string; day: string; reason: string }[] {
  const datasets = Object.entries(HOLE_READER_V2).filter(([, reader]) => reader === job.id).map(([dataset]) => dataset);
  const out: { dataset: string; day: string; reason: string }[] = [];
  for (const day of job.days ?? []) {
    const answers = responses.filter((r) => r.day === day);
    if (answers.length === 0 || answers.some((r) => r.status < 200 || r.status >= 300 || classify(r.status, r.body) !== "error")) continue;
    const codes = new Set(answers.map((r) => answerCode(r.body)));
    const code = [...codes][0] ?? "";
    if (codes.size !== 1 || code === "" || code === "10000") continue;
    for (const dataset of datasets) out.push({ dataset, day, reason: `refused:${code}` });
  }
  return out;
}

/** Reader notes that already name the step a 0-row orders run stopped at (0.3.26). */
const ZERO_ROW_NOTES: ReadonlySet<string> = new Set(["no_ids_from_page", "no_order_key"]);

/**
 * "error:<job>:0_rows:<step>[|<note>]" (0.3.26): WHY a run mapped 0 rows, metadata only. The step is
 * the dataset's own outcome when it was not plain "ignored" (drift, rejected, ...), else the
 * reader's step note, else what the answers show (zeroRowsStep); the reader's note is kept.
 */
function zeroRows(job: "orders" | "order_income", outcome: string | undefined, note: string, responses: ReaderResponse[]): string {
  const step =
    outcome && outcome !== "ignored"
      ? outcome
      : ZERO_ROW_NOTES.has(note)
        ? note
        : note && !responses.some((r) => r.endpoint.startsWith("order"))
          ? note
          : zeroRowsStep(job, responses);
  return `error:${job}:0_rows:${step}${note && note !== step ? `|${note}` : ""}`.slice(0, 120);
}

/**
 * A finished job's outcome string (0.3.20: truthful). The orders reader that read the list page
 * but produced no order line is an error ("orders:0_rows:<step>", 0.3.26 says which step), never
 * "read and sent"; a list page with no orders (or none since the job's day) was read and had
 * nothing to send: "done:order_lines=empty" (0.3.26; "no_orders" stays the income page's "no
 * completed order to read"). An income read that posted nothing is "order_income:0_rows:<step>".
 */
/** 0.3.54 (D706 (5)): today's soft tries of one dataset/day (0 on another day). */
export function softTriesOf(tries: ReaderSchedule["softTries"], today: string, dataset: string, day: string): number {
  return tries?.day === today ? (tries.counts[`${dataset}:${day}`] ?? 0) : 0;
}

/** 0.3.54 (D706 (5)): one more soft try for each of `days`; a new GMT+7 day starts the counts again (kept small). */
export function softTriesAfter(tries: ReaderSchedule["softTries"], today: string, dataset: string, days: string[]): NonNullable<ReaderSchedule["softTries"]> {
  const counts: Record<string, number> = tries?.day === today ? { ...tries.counts } : {};
  for (const day of new Set(days)) counts[`${dataset}:${day}`] = (counts[`${dataset}:${day}`] ?? 0) + 1;
  return { day: today, counts: Object.fromEntries(Object.entries(counts).slice(-120)) };
}

export function jobOutcome(id: ReaderId, posted: Record<string, string>, summary: string, note: string, responses: ReaderResponse[] = []): string {
  if (id === "orders") {
    const lines = posted.order_lines;
    // 0.3.34 (C-H2): "empty" = every line read was placed before the job's read window
    if (note === "no_orders" || note === "no_new_orders" || lines === "empty") return "done:order_lines=empty";
    if (lines !== "posted" && lines !== "queued") return zeroRows("orders", lines, note, responses);
  }
  if (id === "order_income") {
    const income = posted.order_income;
    // 0.3.32: an order page read only for its lines (not completed: no income asked) is done when they landed
    const linesOnly = !responses.some((r) => r.endpoint === "order_income_components") && (posted.order_lines === "posted" || posted.order_lines === "queued");
    // batch-1220-w3 ETL-G2 gap 8: an in-transit page without its buyer block is read and done
    if (note === BUYER_NOT_SHOWN && income === undefined) return `done|${note}`;
    // gap 8: a completed page whose income is not final stays an error, even when its buyer block posted
    if (note.startsWith(INCOME_NOT_SHOWN) && (income === "posted" || income === "queued")) return zeroRows("order_income", undefined, note, responses);
    if (income !== "posted" && income !== "queued" && !linesOnly) return zeroRows("order_income", income, note, responses);
  }
  return `${summary ? `done:${summary}` : "done"}${note ? `|${note}` : ""}${refusalReasons(posted)}`;
}

/** 0.3.34 (C-H1): "|rejected:<code>" once per reason a post of the job was refused for. */
function refusalReasons(posted: Record<string, string>): string {
  const reasons = [...new Set(Object.values(posted).filter((v) => String(v).startsWith("rejected:")))];
  return reasons.map((r) => `|${r}`).join("");
}

/** Outcomes that count as one failed reader run today (0.3.31); reread and skip reasons do not. */
const READER_FAIL_SKIP = new Set([
  "waiting_budget",
  // 0.3.56 (D733): a stop on a lane / job cap (the day still has room)
  "waiting_lane",
  // 0.3.39 (D379): the tab did not open (Chrome, not the page), and the page has no data yet
  "open_failed",
  "waiting_data",
  "no_orders",
  "no_items",
  "no_campaigns",
  "no_group_campaigns",
]);

/** 0.3.55: the job ended without any answer from the page (timeout, closed, sent elsewhere, no data page, or its request had no HTTP response). */
export function noAnswerOutcome(outcome: string): boolean {
  return /^(timeout|closed|redirected|needs_data_page|needs_template|open_failed)(:|\||$)/.test(outcome) || noResponseOutcome(outcome);
}
/** 0.3.55: the job's request got NO HTTP response (the reader's `error:<endpoint>:http_0`). */
export function noResponseOutcome(outcome: string): boolean {
  return /^error:[a-z_]+:http_0$/.test(outcome);
}

/** 0.3.55 (F4): the job ended on a silence (timeout, tab closed, tab never opened), not on a wall: no answer, so no HTTP response either. */
export function silentOutcome(outcome: string): boolean {
  return /^(timeout|closed|open_failed)(:|\||$)/.test(outcome) && !outcome.includes("blocked:");
}

export function readerFailureOutcome(outcome: string): boolean {
  if (outcome.startsWith("done")) return false;
  if (READER_FAIL_SKIP.has(outcome)) return false;
  // 0.3.39 (D379): "waiting_data:<reader>" waits for Shopee, it is not a failed read
  if (outcome.startsWith("waiting_data:")) return false;
  if (outcome.startsWith("blocked:")) return false;
  return true;
}

/** Tick results that mean "nothing started" for a reason worth telling Juli (once a day each). */
const SKIP_RESULTS: ReadonlySet<string> = new Set([
  "off",
  "consent_required",
  "blocked",
  "backfill_busy",
  "fill_busy",
  "nothing_to_do",
]);

/** 0.3.28 (F5.4): how long a run waits before it looks again whether the fill tab is gone. */
export const FILL_TAB_WAIT_MS = 60_000;

/** How long each stop pauses every reader. */
function blockMs(reason: ReaderBlockReason): number {
  if (reason === "captcha") return READER_BLOCK_CAPTCHA_MS;
  if (reason === "rate_limit") return READER_BLOCK_RATE_MS;
  if (reason === "traffic_check") return READER_BLOCK_TRAFFIC_MS;
  return READER_BLOCK_LOGIN_MS;
}

/** A stop no button, heartbeat or data call lifts before its `until` (Shopee asked us to stop). */
const firm = (reason: ReaderBlockReason | undefined) => reason === "rate_limit" || reason === "traffic_check";

/** A read-back's pages start this soon (minutes; Chrome rounds alarms up to its own minimum). */
const READBACK_KICK_MINUTES = 0.1;

export class ReaderScheduler {
  private lock: Promise<unknown> = Promise.resolve();
  /** R0-sync-outcome-visible: set when this tick sent its run report (a manual sync that ran needs no skip report). */
  private runReported = false;

  constructor(private readonly deps: SchedulerDeps) {}

  private exclusive<T>(work: () => Promise<T>): Promise<T> {
    const next = this.lock.then(work, work);
    this.lock = next.catch(() => undefined);
    return next;
  }

  private iso(): string {
    return new Date(this.deps.now()).toISOString();
  }

  private async load(): Promise<{ state: State; sched: ReaderSchedule }> {
    const state = await loadState(this.deps.storage);
    return { state, sched: state.readers ?? { adsDone: [], trafficDone: [] } };
  }

  private save(sched: ReaderSchedule): Promise<void> {
    return saveState(this.deps.storage, { readers: sched });
  }

  private gap(): number {
    const random = this.deps.random ?? Math.random;
    return READER_PAGE_GAP_MS + Math.floor(random() * READER_PAGE_GAP_JITTER_MS);
  }

  private readerFailPatch(
    sched: ReaderSchedule,
    day: string,
    id: ReaderId | undefined,
    outcome: string,
  ): Partial<ReaderSchedule> {
    if (!id || !readerFailureOutcome(outcome)) return {};
    const counts = sched.readerFails?.day === day ? { ...sched.readerFails.counts } : {};
    counts[id] = (counts[id] ?? 0) + 1;
    return { readerFails: { day, counts } };
  }

  private readerFailAfter(sched: ReaderSchedule, day: string, id: ReaderId | undefined, outcome: string): ReaderSchedule {
    return { ...sched, ...this.readerFailPatch(sched, day, id, outcome) };
  }

  /** Tab ids the scheduler holds open (the Connector must not use them for the daily sync). */
  async activeTabIds(): Promise<number[]> {
    const { sched } = await this.load();
    const tabId = sched.run?.current?.tabId;
    return tabId === undefined ? [] : [tabId];
  }

  /** A run is in progress (the Seller Centre pace budget is taken). */
  async isBusy(): Promise<boolean> {
    const { sched } = await this.load();
    return !!sched.run && this.deps.now() - sched.run.startedAt < RUN_MAX_AGE_MS;
  }

  /** The alarm / watchdog / "Đồng bộ" entry point: start today's run, or advance the one running.
   * ``manual`` (the seller pressed "Đồng bộ"): after today's run, read again only the days that
   * are still missing (ads, item traffic) instead of answering ``done_today``. */
  tick(options: { manual?: boolean; trigger?: string } = {}): Promise<string> {
    return this.exclusive(async () => {
      let { sched } = await this.load();
      const now = this.deps.now();
      const running = sched.run;
      if (running) {
        if (now - running.startedAt >= RUN_MAX_AGE_MS) return this.finishRun(sched, running, undefined, "expired");
        // R0-shope-overview (0.3.44): "Đồng bộ" while a run is going is kept and runs after it (it was dropped before)
        if (options.manual) {
          const pending = { day: gmt7Date(Math.floor(now / 1000)), at: this.iso() };
          sched = { ...sched, manualPending: pending };
          await this.save(sched);
          await this.reportManual("manual", "run_running", "queued", pending.day);
        }
        return this.advance(sched, running);
      }
      // From rest: what woke the scheduler is recorded with how the tick ended (0.3.19).
      const trigger =
        options.trigger === "kick" ? (sched.kick?.reason ?? "kick") : (options.trigger ?? (options.manual ? "manual" : "alarm"));
      const kickReason = options.trigger === "kick" ? sched.kick?.reason : undefined;
      if (options.trigger === "kick" && sched.kick) await this.save({ ...sched, kick: undefined });
      // R0-shope-overview (0.3.44): a manual sync that met a busy backfill / fill tab / run was kept: it runs now, once
      // (through the same start(): the budget check, the block and the pacing apply unchanged)
      const today = gmt7Date(Math.floor(now / 1000));
      const queued = sched.manualPending?.day === today;
      const manual = options.manual === true || queued;
      this.runReported = false;
      const result = await this.start({ ...options, ...(manual ? { manual: true } : {}), ...(kickReason ? { kickReason } : {}) });
      // the manual sync did not get to start its run (a backfill or fill tab is busy, or a read-back / stock run took
      // the turn): keep it, the busy kick or the end of that run starts it. Otherwise it is consumed.
      const deferred = result === "backfill_busy" || result === "fill_busy" || result.startsWith("readback:") || result.startsWith("stock:");
      if (manual && deferred) await this.setManualPending(today, true);
      else if (queued) await this.setManualPending(today, false);
      // R0-sync-outcome-visible: a manual sync that read nothing (queued, or ended before a run) tells Juli why, every
      // time; a run it started reports itself when it ends
      const started = (await this.load()).sched.run?.startedAt === now;
      const told = manual && (deferred || (!started && !this.runReported));
      if (told) await this.reportManual(trigger, result, deferred ? "queued" : "not_run", today);
      await this.record(trigger, result, told);
      return result;
    });
  }

  /** R0-shope-overview (0.3.44): keep (on) or drop (off) the seller's queued manual sync for `day`. Persisted with the schedule. */
  private async setManualPending(day: string, on: boolean): Promise<void> {
    const { sched } = await this.load();
    if (on) {
      if (sched.manualPending?.day === day) return;
      await this.save({ ...sched, manualPending: { day, at: this.iso() } });
    } else if (sched.manualPending) {
      const { manualPending: _gone, ...rest } = sched;
      await this.save(rest);
    }
  }

  /** The day's queued manual sync, once the run that was in the way has ended: a kick a minute later (same pacing as any kick). */
  private async kickManualPending(day: string): Promise<void> {
    const { sched } = await this.load();
    if (sched.manualPending?.day === day) await this.setKick("manual_queued", READER_KICK_DELAY_MINUTES);
  }

  /** The stock run is due: the product list has not been read since today's 06:30 GMT+7. */
  private stockDue(sched: ReaderSchedule, shopId: string | undefined, now: number, today: string): boolean {
    if (this.deps.stockRun === false || !readerActive("products", shopId)) return false;
    // 0.3.38 (contract 2.4): the stock run belongs to the primary; a standby leaves it to the other computer
    if (sched.role?.role === "standby") return false;
    if (this.deps.readers && !this.deps.readers.includes("products")) return false;
    const dueAt = stockDueAt(today);
    if (now < dueAt || (sched.productsAt ?? 0) >= dueAt) return false;
    return !(sched.stock?.day === today && sched.stock.attempts >= STOCK_MAX_ATTEMPTS_PER_DAY);
  }

  /**
   * 0.3.56 (t2 round 3/4): today's start ended before the lease / role step (blocked, session_dead; not fill_busy, a
   * 5-min retry). The
   * market lane reads this as "today's readers are known" and decides from the stored role instead of waiting.
   */
  private async noteOutcomeDay(day: string): Promise<void> {
    const { sched } = await this.load();
    if (sched.lastOutcomeDay !== day) await this.save({ ...sched, lastOutcomeDay: day });
  }

  /** A start from rest: the stock run when due, else today's run; or why nothing started. */
  private async start(options: { manual?: boolean; kickReason?: string }): Promise<string> {
    let { state, sched } = await this.load();
    const now = this.deps.now();
    const shopId = state.token?.shop_id;
    if (!state.token) return "unpaired";
    if (!schedulerActive(shopId)) return "off";
    if (state.consentBlocked) return "consent_required";
    const today = gmt7Date(Math.floor(now / 1000));
    if (sched.blocked && sched.blocked.until > now) {
      await this.noteOutcomeDay(today);
      return "blocked";
    }
    // 0.3.28 (F5.4): never two Shopee automations at once: a fill tab is open, try again soon
    if (await this.deps.fillTabOpen?.()) {
      await this.setKick(sched.readback ? "readback" : "fill_busy", READER_KICK_RETRY_MINUTES);
      return "fill_busy";
    }
    // 0.3.55: the readers' second no-response today stopped them for the VN day (a data call lifts it): no tab opens
    if (await stoppedToday(this.deps.storage, "readers", today)) {
      await this.reportDead("readers");
      await this.noteOutcomeDay(today);
      return "session_dead";
    }
    // 0.3.27 (contract C): a read-back's pages first, in a run of their own (the day's run is untouched)
    // 0.3.32: a read-back armed for later (Phân tích Nội dung after 13:30) waits for its minute
    const due = sched.readback?.notBefore === undefined || now >= sched.readback.notBefore;
    const asked = due ? (sched.readback?.pages ?? []).filter((id) => readerActive(id, shopId)) : [];
    if (asked.length > 0) {
      if (await this.deps.backfillBusy()) {
        await this.setKick("readback", READER_KICK_RETRY_MINUTES);
        return "backfill_busy";
      }
      const run: ReaderRun = { day: today, startedAt: now, jobs: asked.map((id) => ({ id })), index: 0, outcomes: {}, trigger: "readback" };
      const next: ReaderSchedule = { ...sched, blocked: undefined, run, readback: undefined };
      await this.save(next);
      await this.deps.alarms.create(READER_WATCHDOG_ALARM, {
        delayInMinutes: READER_WATCHDOG_ALARM_MINUTES,
        periodInMinutes: READER_WATCHDOG_ALARM_MINUTES,
      });
      return `readback:${await this.startNext(next, run)}`;
    }
    if (sched.readback && due) await this.save({ ...sched, readback: undefined });
    if (this.stockDue(sched, shopId, now, today) && !(await stoppedToday(this.deps.storage, "stock", today))) {
      // 0.3.42 (R2-4, D417): the stock run is a read too: only the computer that holds the shop's reads today
      const lease = await this.leaseSkips(sched, state, today, now);
      sched = lease.sched;
      if (lease.skip) return "skip_reads";
    }
    if (this.stockDue(sched, shopId, now, today) && !(await stoppedToday(this.deps.storage, "stock", today))) {
      if (await this.deps.backfillBusy()) {
        await this.setKick("retry", READER_KICK_RETRY_MINUTES);
        return "backfill_busy";
      }
      const attempts = (sched.stock?.day === today ? sched.stock.attempts : 0) + 1;
      const run: ReaderRun = { day: today, kind: "stock", startedAt: now, jobs: [{ id: "products" }], index: 0, outcomes: {} };
      const next = { ...sched, blocked: undefined, run, stock: { day: today, attempts, at: this.iso() } };
      await this.save(next);
      await this.deps.alarms.create(READER_WATCHDOG_ALARM, {
        delayInMinutes: READER_WATCHDOG_ALARM_MINUTES,
        periodInMinutes: READER_WATCHDOG_ALARM_MINUTES,
      });
      return `stock:${await this.startNext(next, run)}`;
    }
    const rerun = sched.lastRunDay === today;
    // 0.3.25: pages blocked by a login / password wall earlier today, to read again (once per block clear).
    const reread = sched.reread?.day === today ? sched.reread : undefined;
    // 0.3.38 (contract 9): the second pass (13:35 GMT+7) of a day whose main pass ran against a v2 backend
    const secondDue = sched.second?.day === today && !sched.second.done && now >= sched.second.at && !options.manual && !reread;
    // 0.3.42 (R2-2): the evening pass (20:35 GMT+7 + jitter) of a day whose second pass ran
    const eveningToday =
      sched.evening?.day === today && !sched.evening.done && now >= sched.evening.at && !options.manual && !reread && !secondDue;
    // D618 (0.3.53): an earlier day's evening pass that Chrome missed runs once, after today's main pass (never before it)
    const eveningMissed = !eveningToday && missedEvening(sched, today) && rerun && !options.manual && !reread && !secondDue;
    const eveningDue = eveningToday || eveningMissed;
    if (rerun && !options.manual && !reread && !secondDue && !eveningDue) return "done_today";
    // 0.3.38 (contract 9): no main pass before 06:35 GMT+7 (+ jitter); a computer off at that time runs at its next wake
    let mainAt = sched.mainAt?.day === today ? sched.mainAt : undefined;
    if (!mainAt) {
      mainAt = { day: today, at: mainStartAt(today, (this.deps.random ?? Math.random)()) };
      await this.save({ ...sched, mainAt });
    }
    if (now < mainAt.at && !options.manual && !reread && !secondDue && !eveningDue) {
      await this.setKick("main_window", Math.max(READER_KICK_DELAY_MINUTES, Math.ceil((mainAt.at - now) / 60_000)));
      return "too_early";
    }
    // 0.3.38: today's budget is spent already (an earlier run said so): nothing to open until tomorrow
    if (sched.lastRun?.day === today && readerRequestsLeft(state, today) <= READER_PAGE_LOAD_COST && !reread) return "budget_spent_today";
    if (await this.deps.backfillBusy()) {
      // Before 0.3.19 this waited for tomorrow's alarm: now it tries again in a few minutes.
      await this.setKick(reread ? "reread" : "retry", READER_KICK_RETRY_MINUTES);
      return "backfill_busy";
    }
    const pass: NonNullable<ReaderRun["pass"]> = reread ? "reread" : secondDue ? "second" : eveningDue ? "evening" : options.manual ? "manual" : "main";
    // 0.3.29 (F4.2): the backend's hole list, at the start of every daily run and of the re-read after a block cleared
    const fetched = await this.fetchHoles(sched, today, state, pass);
    const holes = fetched.holes;
    const answer = fetched.answer;
    const v2 = (answer?.contract ?? 0) >= 2;
    // 0.3.55: the hole-day re-read's reserve is released when there is nothing to re-read (no answer, an old backend, no hole)
    if (!answer || !v2 || (holes?.datasets.shop_overview ?? []).length === 0) await this.releaseHoleReserve(today);
    if (v2 && answer) {
      // 0.3.42 (R2-4, D417): another computer reads the shop today: no pass here, not even a manual one (fills run)
      const lease = await this.noteLease(sched, today, answer, now);
      sched = lease.sched;
      if (lease.skip) return "skip_reads";
      state = (await this.load()).state;
    }
    if (v2 && answer?.role) {
      const role = { day: today, role: answer.role, ...(answer.takeoverAt ? { takeoverAt: answer.takeoverAt } : {}) };
      // standby (contract 2.4): no main pass; the backend asks again at `takeover_at`, one kick then
      if (answer.role === "standby" && !options.manual && !reread) {
        const at = answer.takeoverAt ?? takeoverTimeOf(today);
        await this.save({ ...sched, role, contractDay: today });
        if (at > now) await this.setKick("takeover", Math.max(READER_KICK_DELAY_MINUTES, Math.ceil((at - now) / 60_000)));
        return "standby_idle";
      }
      sched.role = role;
    }
    const productsFresh = (sched.productsAt ?? 0) >= stockDueAt(today) && (sched.itemIds?.length ?? 0) > 0;
    // 0.3.39 (D379): a page another computer reads today is not opened for its hole days either
    const skipReaders = new Set(v2 ? (answer?.skipReaders ?? []) : []);
    const catchupFirst = (v2 && holes ? this.catchupJobs(sched, state, holes, answer as ReadDays, shopId, today, pass) : []).filter(
      (job) => !skipReaders.has(job.id),
    );
    const adsHistory = this.adsHistoryPlan(sched, shopId as string);
    // contract 8: history only gets what catch-up leaves, when no reader has a hole
    const adsHistoryDays = v2 && catchupFirst.length > 0 ? [] : this.adsHistoryToday(adsHistory, sched, backfillRequestsLeft(state, today));
    const failCounts = sched.readerFails?.day === today ? sched.readerFails.counts : {};
    const planned = planJobs({
      ordersAgain: options.manual === true,
      shopId,
      nowMs: now,
      stopped: stoppedFor(state, this.deps.version),
      adsDone: sched.adsPosted ?? [],
      trafficDone: sched.trafficDone,
      adsSettingsDay: sched.adsSettingsDay,
      totalsDay: sched.totalsDay,
      totalsBackfilled: sched.totalsBackfilledShop === shopId,
      productPeriodDay: sched.productPeriodDay,
      ordersDay: sched.ordersDay,
      incomeDay: sched.incomeDay,
      affiliateHistoryShop: sched.affiliateHistoryShop,
      trafficOverviewDone: sched.trafficOverviewDone,
      ordersCoveredDay: sched.ordersCoveredDay,
      productsFresh,
      adsHistoryDays,
      holes: holes?.datasets,
      holeRoom: backfillRequestsLeft(state, today),
      itemCount: sched.itemIds?.length ?? 0,
      ...(v2
        ? {
            v2: true,
            alreadyFresh: new Set(answer?.alreadyFresh ?? []),
            readToday: sched.readToday?.day === today ? sched.readToday.datasets : {},
            haveItemIds: (sched.itemIds?.length ?? 0) > 0,
          }
        : {}),
      ...(this.deps.readers ? { readers: this.deps.readers } : {}),
    })
      .filter((job) => (failCounts[job.id] ?? 0) < READER_FAIL_ATTEMPTS_PER_DAY)
      // 0.3.39 (D379): one computer per page and day: a page the server says another computer read is not opened
      .filter((job) => !skipReaders.has(job.id))
      .map((job) => (job.historyDays || job.history ? { ...job, lane: "history" as Lane } : job));
    // A same-day re-run opens pages that still have missing days. A manual
    // "Đồng bộ" also reopens a page whose last outcome did not post (KOL
    // needs_data_page), otherwise that page waits until tomorrow.
    const retry = new Set(
      Object.entries(sched.lastRun?.outcomes ?? {})
        .filter(([, outcome]) => !String(outcome).startsWith("done"))
        .map(([id]) => id),
    );
    // 0.3.38: a main pass that ended without a final outcome for some reader is continued: finished readers are not read again
    const lastToday = sched.lastRun?.day === today ? sched.lastRun.outcomes : undefined;
    const resume = !rerun && lastToday !== undefined && pass === "main";
    let jobs: PlannedJob[];
    let totalsWaiting = false;
    const historyJobs = planned.filter((job) => job.historyDays || job.history);
    if (secondDue) {
      // the second pass: the content page (fresh) + readers that did not finish in the main pass, then catch-up
      const again = planned.filter((job) => !job.historyDays && !job.history && !finalOutcome(lastToday?.[job.id]));
      jobs = passJobs("second", again, catchupFirst, historyJobs);
    } else if (eveningDue) {
      // 0.3.42 (R2-2): the evening pass: catch-up, then history (contract 8: history only when no reader has a hole)
      jobs = passJobs("evening", [], catchupFirst, historyJobs);
    } else if (rerun) {
      // a manual rerun keeps the order list and incomes (R0-shope-overview C4): no dataset is dropped
      // 0.3.55: the pages a wall blocked are read again with their HOLE DAYS (the catch-up job), not only yesterday's fresh page
      jobs = reread && !options.manual
        ? [...planned.filter((job) => reread.pages.includes(job.id)), ...catchupFirst.filter((job) => reread.pages.includes(job.id))]
        : planned.filter(
            (job) =>
              (job.days?.length ?? 0) > 0 ||
              (options.manual === true && (retry.has(job.id) || job.id === "orders" || job.id === "order_income")),
          );
      if (options.manual && catchupFirst.length > 0) jobs = [...jobs, ...catchupFirst];
    } else {
      const fresh = resume ? planned.filter((job) => !finalOutcome(lastToday?.[job.id])) : planned;
      const now1 = fresh.filter((job) => !job.historyDays && !job.history);
      // 0.3.42 (R2-2, D417 b): against a v2 backend the main pass reads today's fresh pages only; catch-up and history
      // move to the second and evening passes. An old backend (no second pass) keeps the one pass.
      jobs = v2 ? passJobs("main", now1, catchupFirst, historyJobs) : [...now1, ...catchupFirst, ...fresh.filter((job) => job.historyDays || job.history)];
    }
    // R0-shope-overview (0.3.44, C1-C3): ONE shop_totals job over every day the server lists for shop_overview (missing
    // or a settled re-read) plus what the fresh lane planned, first in the run: it costs 1 request a day, so a spent
    // budget cannot leave shop totals unread while item pages ahead of it were read.
    if (v2 && (pass !== "reread" || reread?.pages.includes("shop_totals")) && answer) {
      const { readers: catchupReaders } = this.catchupReaders(state, shopId);
      const hasTotalsJob = jobs.some((job) => job.id === "shop_totals");
      const holeDays = holes?.datasets.shop_overview ?? [];
      if (catchupReaders.includes("shop_totals") && !skipReaders.has("shop_totals") && (failCounts.shop_totals ?? 0) < READER_FAIL_ATTEMPTS_PER_DAY && (hasTotalsJob || holeDays.length > 0)) {
        // 0.3.44 (verifier): the planned fresh job (yesterday) is kept exactly as 0.3.43 had it, charged to its own fresh
        // cap; only the EXTRA missing / re-read days ride a catch-up job, under the room and the second-pass hold.
        // 0.3.54 (D706 (5)): a day that soft-drifted SHOP_TOTALS_SOFT_DRIFT_TRIES_PER_DAY times today is not asked again today
        const capped = (day: string) => softTriesOf(sched.softTries, today, "shop_overview", day) >= SHOP_TOTALS_SOFT_DRIFT_TRIES_PER_DAY;
        const keep = jobs
          .filter((job) => job.id === "shop_totals" && job.lane !== "catchup" && job.lane !== "history")
          .map((job) => (job.days ? { ...job, days: job.days.filter((day) => !capped(day)) } : job))
          .filter((job) => !job.days || job.days.length > 0);
        const keptDays = new Set(keep.flatMap((job) => job.days ?? []));
        // a manual pass reads on the "second" lane (jobRoom), which the second pass's hold never touches
        const hold = pass !== "second" && pass !== "manual" && !(sched.second?.day === today && sched.second.done) ? SECOND_PASS_RESERVE : 0;
        const wanted = [...new Set([...holeDays, ...jobs.filter((job) => job.id === "shop_totals" && (job.lane === "catchup" || job.lane === "history")).flatMap((job) => job.days ?? [])])].filter((day) => !keptDays.has(day) && !capped(day));
        const extra = shopTotalsDays({
          planned: [],
          holes: wanted,
          ...(answer.notAvailable?.shop_overview ? { notAvailable: answer.notAvailable.shop_overview } : {}),
          readToday: sched.readToday?.day === today ? (sched.readToday.datasets.shop_overview ?? []) : [],
          room: Math.max(0, readerRequestsLeft(state, today) - hold),
          ...(sched.dayCost?.shop_totals ? { perDay: sched.dayCost.shop_totals } : {}),
        });
        const rest = jobs.filter((job) => job.id !== "shop_totals");
        jobs = totalsFirst([...keep, ...(extra.length > 0 ? [{ id: "shop_totals" as ReaderId, days: extra, lane: "catchup" as Lane }] : []), ...rest]);
        // days that were wanted but got no room: the shop totals wait for budget (never a silent drop)
        const offered = new Set([...extra, ...keptDays]);
        if (!jobs.some((job) => job.id === "shop_totals") && wanted.some((day) => !offered.has(day) && !(answer.notAvailable?.shop_overview?.[day]) && !(sched.readToday?.day === today && (sched.readToday.datasets.shop_overview ?? []).includes(day)))) {
          totalsWaiting = true;
        }
      }
    }
    const passDone = (): Partial<ReaderSchedule> => ({
      ...(secondDue ? { second: { ...(sched.second as NonNullable<ReaderSchedule["second"]>), done: true } } : {}),
      ...(eveningDue ? { evening: { ...(sched.evening as NonNullable<ReaderSchedule["evening"]>), done: true } } : {}),
    });
    if (rerun && jobs.length === 0) {
      if (reread) await this.save({ ...sched, reread: undefined });
      if (secondDue || eveningDue) await this.save({ ...sched, ...passDone() });
      if (secondDue) await this.armEveningPass(today);
      if (eveningMissed) await this.rekickSecondPass(today);
      return "done_today";
    }
    if (jobs.length === 0) {
      await this.save({ ...sched, lastRunDay: today, reread: undefined, ...passDone() });
      // 0.3.42 (R2-2): a main pass with no fresh page still hands the day's catch-up to the second pass
      if (v2 && pass === "main") await this.armPassAt(today, "second");
      if (secondDue) await this.armEveningPass(today);
      return "nothing_to_do";
    }
    const rereadCount = reread
      ? { day: today, n: (sched.rereadCount?.day === today ? sched.rereadCount.n : 0) + 1 }
      : sched.rereadCount;
    // 0.3.29 (F4.3): the data call that armed the re-read proved its section alive: the first page of the re-read is
    // never a "logged out" stop for lack of proof (a login redirect there is this page only).
    const run: ReaderRun = {
      day: today,
      startedAt: now,
      jobs,
      index: 0,
      outcomes: totalsWaiting ? { shop_totals: "waiting_budget" } : {},
      pass,
      ...(v2 ? { v2: true } : {}),
      ...(resume || secondDue || eveningDue ? { resume: true } : {}),
      ...(reread
        ? { trigger: "reread", ...(reread.section ? { live: [reread.section] } : {}) }
        : secondDue
          ? { trigger: "second_pass" }
          : eveningDue
            ? { trigger: "evening_pass" }
            : {}),
    };
    // #278 (contract 5): an order queued only because it was named leaves the queue once a daily answer stops naming it
    const named = new Set(Object.values(holes?.unsettled ?? {}).flat());
    const incomeQueue = v2 && !reread && sched.incomeQueue ? sched.incomeQueue.filter((o) => !o.ref || named.has(o.ref)) : sched.incomeQueue;
    // The re-read is consumed here: if the dialog comes back it is a new block, never a loop.
    const started: ReaderSchedule = {
      ...sched,
      adsHistory,
      blocked: undefined,
      run,
      reread: undefined,
      ...(holes ? { holes } : {}),
      ...(rereadCount ? { rereadCount } : {}),
      ...(incomeQueue ? { incomeQueue } : {}),
      ...(v2 ? { contractDay: today } : {}),
    };
    await this.save(started);
    await this.deps.alarms.create(READER_WATCHDOG_ALARM, {
      delayInMinutes: READER_WATCHDOG_ALARM_MINUTES,
      periodInMinutes: READER_WATCHDOG_ALARM_MINUTES,
    });
    return this.startNext(started, run);
  }

  /**
   * 0.3.38 (contract 8): the catch-up jobs of a v2 answer: the answer's missing days (never yesterday, which the
   * fresh lane reads; never a day read today), earliest expiry first, round robin over the readers.
   */
  private catchupJobs(sched: ReaderSchedule, state: State, holes: NonNullable<ReaderSchedule["holes"]>, answer: ReadDays, shopId: string | undefined, today: string, pass: string): PlannedJob[] {
    if (pass === "reread") return [];
    const yday = dayMinus(today, 1);
    const { readers } = this.catchupReaders(state, shopId);
    const readToday = sched.readToday?.day === today ? sched.readToday.datasets : {};
    const hold = pass !== "second" && !(sched.second?.day === today && sched.second.done) ? SECOND_PASS_RESERVE : 0;
    const itemViewed = trafficItemIds(sched.itemIds ?? [], sched.viewedItems?.ids ?? []).length;
    const jobs = planCatchupTurns({
      holes: holes.datasets,
      ...(answer.windows ? { windows: answer.windows } : {}),
      readers,
      // G8: the run's one Flash Sale pass is paid before the catch-up days
      room: Math.max(0, readerRequestsLeft(state, today) - hold - (readers.includes("traffic") ? FLASH_PASS_COST : 0)),
      skip: (dataset, day) => day === yday || (readToday[dataset] ?? []).includes(day),
      ...(sched.dayCost ? { measured: sched.dayCost } : {}),
      itemCount: Math.min(TRAFFIC_MAX_ITEMS, itemViewed),
      ...(answer.notAvailable ? { notAvailable: answer.notAvailable } : {}),
      urgentBy: dayMinus(today, -CATCHUP_URGENT_DAYS),
    });
    return jobs.map((job) => ({ id: job.reader, days: job.days, lane: "catchup" as Lane }));
  }

  /** The readers the v2 catch-up lane may plan (active for the shop, a dataset not held or stopped), and the held or stopped datasets. */
  private catchupReaders(state: State, shopId: string | undefined): { readers: ReaderId[]; skip: Set<string> } {
    const stopped = stoppedFor(state, this.deps.version);
    const skip = new Set<string>([...HELD_DATASETS, ...stopped]);
    const readers = (this.deps.readers ?? READER_IDS).filter((id) => readerActive(id, shopId) && READER_DATASETS[id].some((d) => !skip.has(d)));
    return { readers, skip };
  }

  /**
   * 0.3.29 (F4.2): today's hole list from the backend (kept for the day when a later read fails). The
   * mydata item datasets reopen their days in the per-day backfill; the rest are planned as reader days.
   */
  private async fetchHoles(
    sched: ReaderSchedule,
    today: string,
    state: State,
    pass: NonNullable<ReaderRun["pass"]>,
  ): Promise<{ holes?: ReaderSchedule["holes"]; answer?: ReadDays }> {
    let answer: ReadDays | undefined;
    const query: ReadDaysQuery = {
      pass: pass === "stock" ? "main" : pass,
      budgetLeft: readerRequestsLeft(state, today),
      // R0-stale-blocked-sections: a re-read starts because the wall cleared, so it is "pressed" too
      blocked: this.blockedSections(sched, today, pass === "manual" || pass === "reread"),
    };
    try {
      answer = await this.deps.sink.readDays?.(query);
    } catch {
      answer = undefined;
    }
    const parsed = answer
      ? parseReadDays(
          {
            as_of: answer.asOf,
            datasets: Object.fromEntries(Object.entries(answer.datasets).map(([k, v]) => [k, { missing: v }])),
            ...(answer.unsettled ? { unsettled_orders: answer.unsettled } : {}),
            ...(answer.contract !== undefined
              ? {
                  contract: answer.contract,
                  ...(answer.windows ? { windows: answer.windows } : {}),
                  already_fresh: answer.alreadyFresh ?? [],
                  role: answer.role ?? "primary",
                  ...(answer.takeoverAt ? { takeover_at: new Date(answer.takeoverAt).toISOString() } : {}),
                  ...(answer.notAvailable ? { not_available: answer.notAvailable } : {}),
                  ...(answer.skipReaders ? { skip_readers: answer.skipReaders } : {}),
                  ...(answer.skipReads ? { skip_reads: true } : {}),
                  ...(answer.othersUsed !== undefined ? { others_used: answer.othersUsed } : {}),
                }
              : {}),
          },
          today,
        )
      : undefined;
    if (!parsed) return { holes: sched.holes?.day === today ? sched.holes : undefined };
    // R0.N5: days this computer read before they settled (A4), now settled: holes too, whatever the backend lists
    if (parsed.contract !== undefined) parsed.datasets = mergeEarlyHoles(parsed.datasets, earlyReadHoles(sched.earlyReads, this.deps.now(), today, parsed.windows));
    // contract 3.1: a day accepted complete earlier today is never asked for again, even while the server still lists it
    if (parsed.contract !== undefined && sched.readToday?.day === today) {
      for (const [dataset, days] of Object.entries(parsed.datasets)) {
        const left = days.filter((d) => !(sched.readToday?.datasets[dataset] ?? []).includes(d));
        if (left.length > 0) parsed.datasets[dataset] = left;
        else delete parsed.datasets[dataset];
      }
    }
    const holes = { day: today, datasets: parsed.datasets, ...(parsed.unsettled ? { unsettled: parsed.unsettled } : {}) };
    const v2 = parsed.contract !== undefined;
    // v2: a dataset the catch-up lane plans is read by its reader; the rest still reopens a day of the per-day
    // backfill (batch 7 A2: the same reader set catch-up uses, so an inactive / stopped reader's holes are not orphaned)
    const { readers, skip } = this.catchupReaders(state, state.token?.shop_id);
    const reopen = Object.fromEntries(
      Object.entries(parsed.datasets).filter(([dataset]) => isBackfillHole(dataset) && !(v2 && catchupPlans(dataset, readers, skip))),
    );
    if (Object.keys(reopen).length > 0) await this.deps.sink.queueBackfillHoles?.(reopen).catch(() => undefined);
    return { holes, answer: parsed };
  }

  /**
   * Sections blocked now on this computer (contract 2.1): a cool-down in force, or a wall today's run left.
   * `pressed` (a manual press or its queued rerun, 0.3.44; the re-read after a block cleared): the wall may be gone, so the walls
   * today's earlier run left are not sent; one still there is found again by the run and reported then.
   */
  private blockedSections(sched: ReaderSchedule, today: string, pressed = false): string[] {
    if (sched.blocked && sched.blocked.until > this.deps.now()) return ["seller_centre", "datacenter"];
    const out = new Set<string>();
    if (!pressed && sched.lastRun?.day === today) {
      for (const [id, outcome] of Object.entries(sched.lastRun.outcomes)) {
        if (/^blocked[:_](login|captcha|password_recheck)/.test(String(outcome)) && id in READER_PAGES) {
          out.add(readerSection(id as ReaderId) === "datacenter" ? "datacenter" : "seller_centre");
        }
      }
    }
    return [...out];
  }

  /** The shop's ads history: kept while it is this shop's, else a new 90-day plan (newest first). */
  private adsHistoryPlan(sched: ReaderSchedule, shopId: string): AdsHistory {
    if (sched.adsHistory?.shopId === shopId) return sched.adsHistory;
    return {
      shopId,
      createdAt: this.iso(),
      days: lastFinishedDays(this.deps.now(), ADS_HISTORY_DAYS),
      done: [],
      status: "running",
    };
  }

  /** History days for today's run: not read yet, newest first, as many as the backfill's budget part allows. */
  private adsHistoryToday(history: AdsHistory, sched: ReaderSchedule, backfillLeft: number): string[] {
    if (history.status === "done") return [];
    // The last few days belong to the regular ads read (ADS_CATCHUP_DAYS); they count once posted.
    const regular = lastFinishedDays(this.deps.now(), 1 + ADS_CATCHUP_DAYS);
    const read = new Set([...history.done, ...(sched.adsPosted ?? []), ...regular]);
    const room = Math.min(ADS_HISTORY_DAYS_PER_RUN, Math.floor(backfillLeft / ADS_HISTORY_DAY_COST));
    return history.days.filter((day) => !read.has(day)).slice(0, Math.max(0, room));
  }

  /**
   * After an ads job: history days read are done; the first one Shopee refused ends the history (the
   * earliest readable day is the oldest one read). Every planned day read = done.
   */
  private adsHistoryAfter(
    history: AdsHistory | undefined,
    job: PlannedJob,
    posted: Record<string, string>,
    responses: ReaderResponse[],
    adsPosted: readonly string[],
  ): AdsHistory | undefined {
    if (!history || history.status === "done") return history;
    const done = new Set(history.done);
    for (const day of history.days) if (adsPosted.includes(day)) done.add(day);
    let limit = history.limit;
    for (const day of job.historyDays ?? []) {
      if (adsDayRead(posted[`ads_campaign_daily:${day}`] as CaptureOutcome | undefined, responses, day)) {
        done.add(day);
        continue;
      }
      const refused = responses.find(
        (r) => r.day === day && r.endpoint === "ads_homepage" && classify(r.status, r.body) === "error",
      );
      if (refused) {
        const code = (refused.body as { code?: unknown } | null)?.code;
        limit = { day, code: code !== undefined ? `code_${String(code)}` : `http_${refused.status}`, at: this.iso() };
        break;
      }
    }
    const doneDays = history.days.filter((day) => done.has(day));
    const earliest = doneDays[doneDays.length - 1];
    const finished = limit !== undefined || history.days.every((day) => done.has(day));
    return {
      ...history,
      done: doneDays,
      status: finished ? "done" : "running",
      ...(earliest ? { earliest } : {}),
      ...(limit ? { limit } : {}),
    };
  }

  /** Keep the tick (newest last) and tell Juli a skip once per distinct result per day. */
  private async record(trigger: string, result: string, told = false): Promise<void> {
    const { sched } = await this.load();
    const rec: TickRecord = { at: this.iso(), trigger, result };
    const day = gmt7Date(Math.floor(this.deps.now() / 1000));
    const skip = !told && SKIP_RESULTS.has(result);
    const key = `skip:${result}`;
    const report = skip && !(sched.tickReported?.day === day && sched.tickReported.key === key);
    await this.save({
      ...sched,
      lastTick: rec,
      tickLog: [...(sched.tickLog ?? []), rec].slice(-TICK_LOG_KEPT),
      ...(report ? { tickReported: { day, key } } : {}),
    });
    if (report) {
      await this.deps.sink.reportTick?.({ kind: "skip", trigger, result, day, at: rec.at }).catch(() => undefined);
    }
  }

  /**
   * R0-sync-outcome-visible: the seller's "Đồng bộ" read nothing: tell Juli the outcome (`result`) and whether the sync
   * is kept for later (`queued`) or ended (`not_run`). Sent on every press (a press is rare); best effort.
   */
  private async reportManual(trigger: string, result: string, manual: "queued" | "not_run", day: string): Promise<void> {
    await this.deps.sink.reportTick?.({ kind: "skip", trigger, result, day, at: this.iso(), outcomes: { manual } }).catch(() => undefined);
  }

  /** Arm the one-off start alarm (kept across worker restarts) and remember why. */
  private async setKick(reason: string, minutes: number): Promise<void> {
    const { sched } = await this.load();
    await this.save({ ...sched, kick: { reason, at: this.iso() } });
    await this.deps.alarms.create(READER_KICK_ALARM, { delayInMinutes: minutes });
  }

  /**
   * 0.3.27 (contract C): a read-back job asked for these pages: they are read in a run of their own
   * as soon as the readers are free (a kick in a few seconds). Idempotent: asking again while
   * pending changes nothing but the kick.
   */
  readNow(pages: readonly ReaderId[]): Promise<void> {
    return this.exclusive(async () => {
      const { sched } = await this.load();
      const have = sched.readback?.pages ?? [];
      const merged = [...new Set([...have, ...pages])];
      await this.save({ ...sched, readback: { pages: merged, at: sched.readback?.at ?? this.iso() }, kick: { reason: "readback", at: this.iso() } });
      await this.deps.alarms.create(READER_KICK_ALARM, { delayInMinutes: READBACK_KICK_MINUTES });
    });
  }

  /** Every page read and posted at or after `sinceMs`. */
  async readSince(pages: readonly ReaderId[], sinceMs: number): Promise<boolean> {
    const { sched } = await this.load();
    return pages.every((id) => (sched.readAt?.[id] ?? 0) >= sinceMs);
  }

  /**
   * batch 8 (0.3.40, A5): the run loop's self-heal, on every service-worker start and every heartbeat poll.
   * Chrome clears alarms when the browser restarts or the extension updates (chrome.alarms docs), so a run
   * saved in storage can lose its one-minute watchdog and sit until the next day; `due()` never kicks while
   * it sits. Here: a run past its 3 h limit is finished as expired; a run without its watchdog gets it back.
   * At rest, no page read for READER_STALL_MS on a paired, active, non-standby computer is a stall: today's
   * pass is re-armed, a kick queued and Juli told once (`scheduler: blocked:stalled`, Ops' reader problems).
   * The next run that reads a page reports `scheduler: done:recovered`. Returns what it did.
   * G6: every call is a heartbeat; the stall is measured from the later of the newest read and the start
   * of the current unbroken heartbeat chain, so a computer that was off for a weekend is not a stall on
   * its first beat after waking (only 26 h of live heartbeats without a read are).
   */
  heal(): Promise<string> {
    return this.exclusive(async () => {
      const loaded = await this.load();
      const { state } = loaded;
      const now = this.deps.now();
      const beat = loaded.sched.beats;
      const chainFirst = beat && now - beat.last <= READER_BEAT_GAP_MS && beat.first <= now ? beat.first : now;
      const sched: ReaderSchedule = { ...loaded.sched, beats: { first: chainFirst, last: now } };
      await this.save(sched);
      if (sched.run) {
        if (now - sched.run.startedAt >= RUN_MAX_AGE_MS) return `expired:${await this.finishRun(sched, sched.run, undefined, "expired")}`;
        if (this.deps.alarms.get && !(await this.deps.alarms.get(READER_WATCHDOG_ALARM).catch(() => true))) {
          await this.deps.alarms.create(READER_WATCHDOG_ALARM, {
            delayInMinutes: READER_WATCHDOG_ALARM_MINUTES,
            periodInMinutes: READER_WATCHDOG_ALARM_MINUTES,
          });
          return "watchdog_restored";
        }
        return "running";
      }
      const shopId = state.token?.shop_id;
      if (!state.token || !schedulerActive(shopId) || state.consentBlocked) return "idle";
      if (sched.blocked && sched.blocked.until > now) return "idle";
      const today = gmt7Date(Math.floor(now / 1000));
      const yesterday = gmt7Date(Math.floor(now / 1000) - 86_400);
      // a standby reads nothing by design (contract 2.4); its role is asked again every day
      if (sched.role?.role === "standby" && (sched.role.day === today || sched.role.day === yesterday)) return "idle";
      const reads = Object.values(sched.readAt ?? {}).filter((at): at is number => typeof at === "number");
      if (reads.length === 0) return "idle";
      const since = Math.max(...reads);
      if (now - Math.max(since, chainFirst) <= READER_STALL_MS) return "ok";
      if (sched.stall?.since === since && sched.stall.day === today) return "stall_known";
      const at = this.iso();
      await this.save({
        ...sched,
        lastRunDay: sched.lastRunDay === today ? undefined : sched.lastRunDay,
        mainAt: undefined,
        stall: { since, day: today, at },
      });
      await this.deps.sink
        .reportTick?.({
          kind: "run",
          trigger: "stall",
          result: "blocked:stalled",
          day: today,
          at,
          outcomes: { scheduler: `blocked:stalled|since=${new Date(since).toISOString()}` },
        })
        .catch(() => undefined);
      await this.setKick("stall", READER_KICK_DELAY_MINUTES);
      return "stalled";
    });
  }

  /** Start soon (after pairing, or a worker start that found work due). */
  requestKick(reason: string, minutes: number = READER_KICK_DELAY_MINUTES): Promise<void> {
    return this.exclusive(() => this.setKick(reason, minutes));
  }

  /** Paired, nothing running, and today's run or today's stock read not done yet. */
  due(): Promise<boolean> {
    return this.exclusive(async () => {
      const { state, sched } = await this.load();
      const shopId = state.token?.shop_id;
      if (!state.token || !schedulerActive(shopId) || state.consentBlocked || sched.run) return false;
      const now = this.deps.now();
      if (sched.blocked && sched.blocked.until > now) return false;
      const today = gmt7Date(Math.floor(now / 1000));
      // 0.3.38 (contract 9): the main pass is not due before its start time; the second pass at 13:35
      const mainReady = now >= (sched.mainAt?.day === today ? sched.mainAt.at : mainStartAt(today, 0));
      const second = sched.second?.day === today && !sched.second.done && now >= sched.second.at;
      // D618 (0.3.53): the day's evening pass once its time passed (a start after 20:35), or a missed one after today's main pass
      const evening = sched.evening?.day === today && !sched.evening.done && now >= sched.evening.at;
      const missed = missedEvening(sched, today) && sched.lastRunDay === today;
      return (sched.lastRunDay !== today && mainReady) || second || evening || missed || this.stockDue(sched, shopId, now, today);
    });
  }

  private async advance(sched: ReaderSchedule, run: ReaderRun): Promise<string> {
    const now = this.deps.now();
    const current = run.current;
    if (current) {
      const jobId = run.jobs[run.index]?.id;
      const limit =
        jobId === "item_traffic"
          ? TRAFFIC_JOB_TIMEOUT_MS
          : jobId === "orders"
            ? ORDERS_JOB_TIMEOUT_MS
            : jobId === "ads"
              ? ADS_JOB_TIMEOUT_MS
              : jobId && READER_RELOAD_ONCE.includes(jobId) && !current.reopened
                ? READER_CAPTURE_JOB_TIMEOUT_MS
                : READER_JOB_TIMEOUT_MS;
      // Q169: a page waiting on the seller's password confirmation gets that wait on top
      if (now - current.openedAt > limit + (current.waiting ? PASSWORD_MODAL_WAIT_MS : 0) + (current.waitedMs ?? 0)) {
        if (jobId === "ads" && !current.reopened) return this.retryAds(sched, run);
        // 0.3.29 (F4.6): a page that captures its own request gets one more page load (navigation only) in this run
        const again = await this.reloadJob(sched, run);
        if (again) return again;
        return this.finishJob(sched, run, "timeout");
      }
      // 0.3.28 (F5.3): the tab is on Shopee's traffic-check page (at load or later): stop everything
      const seen = await this.deps.tabs.inspect(current.tabId);
      if (seen.open && trafficCheckUrl(seen.url)) return this.block(sched, run, "traffic_check", "page");
      if (current.sentAt === undefined && now - current.openedAt > READER_LOAD_GRACE_MS) {
        const info = await this.deps.tabs.inspect(current.tabId);
        if (!info.open || info.discarded) return this.tabLost(sched, run);
        if (info.url === undefined || !info.url.startsWith(`${this.deps.origin}/`)) {
          // Redirected away from Seller Centre (or to a host we cannot see): a login wall.
          return this.block(sched, run, "login");
        }
        const wall = blockedPath(new URL(info.url).pathname);
        if (wall) return this.wall(sched, run, wall);
        // 0.3.29 (F4.6): the content script was not listening when the tab reported ready, so the job never went
        // out and the page timed out: send it again now (the watchdog repeats this every minute)
        const job = run.jobs[run.index];
        if (job && new URL(info.url).pathname.startsWith(READER_PAGES[job.id].path) && (await this.sendJob(sched, run, current.tabId, job))) return "resent";
      }
      if (current.sentAt !== undefined && run.jobs[run.index]?.id === "orders") {
        // The order list answers late: Chrome may have closed or discarded the tab meanwhile (0.3.15).
        const info = await this.deps.tabs.inspect(current.tabId);
        if (!info.open || info.discarded) return this.tabLost(sched, run);
      }
      return "waiting";
    }
    if ((run.nextAt ?? 0) > now) return "gap";
    return this.startNext(sched, run);
  }

  private async startNext(sched: ReaderSchedule, run: ReaderRun): Promise<string> {
    let job = run.jobs[run.index];
    if (!job) return this.finishRun(sched, run);
    const sectionWall = run.walls?.[readerSection(job.id)];
    if (sectionWall && sectionWall.count >= SECTION_WALLS_BLOCK) {
      // Two walls in a row in this section: its other pages are not opened in this run.
      const skipped: ReaderRun = { ...run, outcomes: withOutcome(run.outcomes, job.id, `blocked:${sectionWall.reason}`), index: run.index + 1 };
      return skipped.index >= skipped.jobs.length ? this.finishRun(sched, skipped) : this.startNext(sched, skipped);
    }
    if (job.id === "item_traffic") {
      // The ids come from the last product-list read; with none there is nothing to open.
      // 0.3.29 (F4.4): the items with views in the last product table (most viewed first), else the product list
      const itemIds = trafficItemIds(sched.itemIds ?? [], sched.viewedItems?.ids ?? []);
      if (itemIds.length === 0) {
        const skipped: ReaderRun = { ...run, outcomes: withOutcome(run.outcomes, job.id, "no_items"), index: run.index + 1 };
        return skipped.index >= skipped.jobs.length ? this.finishRun(sched, skipped) : this.startNext(sched, skipped);
      }
      job = { ...job, itemIds };
      run = { ...run, jobs: run.jobs.map((j, i) => (i === run.index ? (job as PlannedJob) : j)) };
    }
    if (job.id === "traffic") {
      // batch 8 (0.3.40, A7): the Flash Sale slots already read settled are not read again;
      // G8: the first traffic job of the run gets the Flash Sale pass, the others (catch-up) do not
      // 0.3.42 (R2-2): catch-up runs in the second / evening pass now, where it is often the run's first traffic job:
      // a catch-up or history traffic job never gets the pass (the main pass's fresh job read it today)
      const flash = !run.flashPass && job.lane !== "catchup" && job.lane !== "history";
      job = { ...job, ...((sched.flashRead?.length ?? 0) > 0 ? { flashRead: sched.flashRead } : {}), flash };
      run = { ...run, flashPass: true, jobs: run.jobs.map((j, i) => (i === run.index ? (job as PlannedJob) : j)) };
    }
    if (job.id === "ads_detail") {
      // The ongoing campaigns the last list read named; the first one's edit page is opened.
      const campaigns = (sched.adsCampaigns ?? []).slice(0, ADS_DETAIL_MAX_CAMPAIGNS);
      if (campaigns.length === 0) {
        const skipped: ReaderRun = { ...run, outcomes: withOutcome(run.outcomes, job.id, "no_campaigns"), index: run.index + 1 };
        return skipped.index >= skipped.jobs.length ? this.finishRun(sched, skipped) : this.startNext(sched, skipped);
      }
      job = { ...job, campaignIds: campaigns.map((c) => c.id), campaignKinds: campaigns.map((c) => c.kind) };
      run = { ...run, jobs: run.jobs.map((j, i) => (i === run.index ? (job as PlannedJob) : j)) };
    }
    if (job.id === "ads_keywords") {
      // R0.N4: the Shop+ campaigns the last ads list read named; the first one's detail page is opened.
      const shopPlus = (sched.adsShopCampaigns ?? []).slice(0, ADS_SHOP_KEYWORD_MAX_CAMPAIGNS);
      if (shopPlus.length === 0) {
        const skipped: ReaderRun = { ...run, outcomes: withOutcome(run.outcomes, job.id, "no_campaigns"), index: run.index + 1 };
        return skipped.index >= skipped.jobs.length ? this.finishRun(sched, skipped) : this.startNext(sched, skipped);
      }
      job = { ...job, campaignIds: shopPlus.map((c) => c.id) };
      run = { ...run, jobs: run.jobs.map((j, i) => (i === run.index ? (job as PlannedJob) : j)) };
    }
    if (job.id === "ads_products") {
      // The group campaigns (manual-mpd pages) the last list read named; the first one's page is opened.
      const groups = adsProductsCampaigns(sched.adsCampaigns ?? []);
      if (groups.length === 0) {
        const skipped: ReaderRun = { ...run, outcomes: withOutcome(run.outcomes, job.id, "no_group_campaigns"), index: run.index + 1 };
        return skipped.index >= skipped.jobs.length ? this.finishRun(sched, skipped) : this.startNext(sched, skipped);
      }
      job = { ...job, campaignIds: groups.map((c) => c.id), campaignNames: groups.map((c) => c.name ?? "") };
      run = { ...run, jobs: run.jobs.map((j, i) => (i === run.index ? (job as PlannedJob) : j)) };
    }
    if (job.id === "order_income" && job.orderIds === undefined) {
      // Completed orders (and, 0.3.32, orders with a line that named no SKU) since the last run, oldest
      // first, at most ORDER_INCOME_MAX_PER_DAY a day. 0.3.32: the order page is read as shown, one
      // order per page, so the job becomes one job per order (each a page open against the budget).
      const queued = incomePicks(sched.incomeQueue ?? [], ORDER_INCOME_MAX_PER_DAY);
      if (queued.length === 0) {
        const skipped: ReaderRun = { ...run, outcomes: withOutcome(run.outcomes, job.id, "no_orders"), index: run.index + 1 };
        return skipped.index >= skipped.jobs.length ? this.finishRun(sched, skipped) : this.startNext(sched, skipped);
      }
      const perOrder = queued.map((o) => orderPageJob(job as PlannedJob, o));
      job = perOrder[0] as PlannedJob;
      run = { ...run, jobs: [...run.jobs.slice(0, run.index), ...perOrder, ...run.jobs.slice(run.index + 1)] };
    }
    // The shared daily request budget: nothing is opened once it is spent; the rest waits for tomorrow.
    const { state } = await this.load();
    const left = this.requestsLeftFor(state, run);
    if (left <= READER_PAGE_LOAD_COST) return this.budgetSpent(sched, run);
    // 0.3.38 (contract 8): a job never passes its lane's cap. A fresh job whose cap is spent waits (the second pass
    // tries again); a catch-up or history job whose lane is empty is dropped without a word.
    // 0.3.39 (D379): the page load is charged outside the cap, so a job needs room for one request of its own
    // (order_income: room for its page load, which its cap counts)
    if (this.jobRoom(state, sched, run, job) < (PAGE_LOAD_IN_CAP.has(job.id) ? READER_PAGE_LOAD_COST : 1)) {
      const quiet = job.lane === "catchup" || job.lane === "history";
      const skipped: ReaderRun = { ...run, outcomes: quiet ? run.outcomes : withOutcome(run.outcomes, job.id, "waiting_lane", job.retry === true), index: run.index + 1 };
      return skipped.index >= skipped.jobs.length ? this.finishRun(sched, skipped) : this.startNext(sched, skipped);
    }
    if (await this.deps.fillTabOpen?.()) {
      // 0.3.28 (F5.4): the person is on a fill page: this page opens once that tab is gone
      const waiting: ReaderRun = { ...run, nextAt: this.deps.now() + FILL_TAB_WAIT_MS };
      await this.save({ ...sched, run: waiting });
      this.deps.later?.(FILL_TAB_WAIT_MS + 1_000, () => void this.tick());
      return "fill_busy";
    }
    const tabId = await this.deps.tabs.open(`${this.deps.origin}${readerPageUrl(job)}`);
    if (tabId === undefined) {
      // 0.3.39 (D379): the tab did not open (no Chrome window at night, or Chrome closing): the same page
      // is tried again in this run after a growing wait; only the last try ends it "open_failed"
      const tries = run.openTries?.[run.index] ?? 0;
      const wait = OPEN_RETRY_DELAYS_MS[tries];
      if (wait === undefined) return this.finishJob(sched, run, "open_failed", false);
      const waiting: ReaderRun = { ...run, nextAt: this.deps.now() + wait, openTries: { ...run.openTries, [run.index]: tries + 1 } };
      await this.save({ ...sched, run: waiting });
      this.deps.later?.(wait + 1_000, () => void this.tick());
      return "open_retry";
    }
    const next = { ...(await this.charge(run, READER_PAGE_LOAD_COST, true)), current: { tabId, openedAt: this.deps.now() } };
    await this.save({ ...sched, run: next });
    return "opened";
  }

  /**
   * 0.3.20: the ads page timed out once. Its tab is closed and opened again (one reload in the run)
   * for the catch-up days only (the history days wait for the next run). The first tab's requests
   * never came back to be counted, so the most it could have sent is charged to today's budget.
   */
  private async retryAds(sched: ReaderSchedule, run: ReaderRun): Promise<string> {
    const job = run.jobs[run.index] as PlannedJob;
    const current = run.current as NonNullable<ReaderRun["current"]>;
    await this.deps.tabs.close(current.tabId).catch(() => undefined);
    let closed: ReaderRun = { ...run, current: undefined };
    const { state } = await this.load();
    const planned = Math.max(1, (job.days?.length ?? 0) + (job.historyDays?.length ?? 0)) * ADS_HISTORY_DAY_COST;
    closed = await this.charge(closed, Math.min(planned, Math.max(0, this.requestsLeftFor(state, run))), false, true);
    const after = (await this.load()).state;
    if (this.requestsLeftFor(after, run) <= READER_PAGE_LOAD_COST) return this.finishJob(sched, closed, "timeout", false);
    const { historyDays: _history, ...retry } = job;
    const tabId = await this.deps.tabs.open(`${this.deps.origin}${readerPageUrl(retry)}`);
    if (tabId === undefined) return this.finishJob(sched, closed, "timeout", false);
    const reopened = await this.charge(closed, READER_PAGE_LOAD_COST, true);
    const jobs = run.jobs.map((j, i) => (i === run.index ? retry : j));
    await this.save({ ...sched, run: { ...reopened, jobs, current: { tabId, openedAt: this.deps.now(), reopened: true } } });
    return "reopened";
  }

  /** The stock run may use the whole daily budget; the daily run keeps the fill reserve back. */
  private requestsLeftFor(state: State, run: ReaderRun): number {
    return run.kind === "stock" ? spenderRequestsLeft(state, run.day) : readerRequestsLeft(state, run.day);
  }

  /** Count `n` requests against today's budget AND the current job's lane / reader (the run keeps the tally). */
  /**
   * Requests against the day's budget, its lane and the reader. 0.3.39 (D379, owner 2026-12-08): a page load
   * (`pageLoad`) sits outside the reader's fresh cap: the cap is for the page's own data calls only.
   */
  private async charge(run: ReaderRun, n: number, pageLoad = false, estimate = false): Promise<ReaderRun> {
    if (n <= 0) return run;
    await addRequests(this.deps.storage, run.day, n, run.kind === "stock" ? "stock" : "readers");
    const job = run.jobs[run.index];
    const lane: Lane = run.kind === "stock" ? "stock" : (job?.lane ?? "fresh");
    return {
      ...run,
      laneSpent: { ...run.laneSpent, [lane]: (run.laneSpent?.[lane] ?? 0) + n },
      ...(job ? { reqs: { ...run.reqs, [job.id]: (run.reqs?.[job.id] ?? 0) + n } } : {}),
      // the fresh cap counts only fresh-lane spend (catch-up of the same reader has its own lane)
      ...(job && lane === "fresh" && (!pageLoad || PAGE_LOAD_IN_CAP.has(job.id)) ? { freshReqs: { ...run.freshReqs, [job.id]: (run.freshReqs?.[job.id] ?? 0) + n } } : {}),
      // 0.3.55: a page load / the ads estimate is charged before the page answers: remembered so it can be given back
      ...(pageLoad || estimate ? { loadCharged: (run.loadCharged ?? 0) + n } : {}),
    };
  }

  /**
   * 0.3.55 (GAP-failed-page-loads-charged): the job ended without an answer (the page timed out, was closed, was sent
   * elsewhere, or its only request had no HTTP response): its page loads cost nothing and leave its lane's cap alone.
   */
  private async refundLoad(run: ReaderRun): Promise<ReaderRun> {
    const n = run.loadCharged ?? 0;
    if (n <= 0) return run;
    await refundRequests(this.deps.storage, run.day, n, run.kind === "stock" ? "stock" : "readers");
    const job = run.jobs[run.index];
    const lane: Lane = run.kind === "stock" ? "stock" : (job?.lane ?? "fresh");
    const less = (have: number | undefined) => Math.max(0, (have ?? 0) - n);
    return {
      ...run,
      loadCharged: 0,
      laneSpent: { ...run.laneSpent, [lane]: less(run.laneSpent?.[lane]) },
      ...(job ? { reqs: { ...run.reqs, [job.id]: less(run.reqs?.[job.id]) } } : {}),
      ...(job && lane === "fresh" && PAGE_LOAD_IN_CAP.has(job.id) ? { freshReqs: { ...run.freshReqs, [job.id]: less(run.freshReqs?.[job.id]) } } : {}),
    };
  }

  /** What the job's lane may still spend (contract 8), counting this run's tally and the day's earlier runs. */
  private jobRoom(state: State, sched: ReaderSchedule, run: ReaderRun, job: PlannedJob): number {
    const lanes = sched.lanes?.day === run.day ? sched.lanes : undefined;
    const spent = (id: string): number =>
      id === "stock" ? (lanes?.byLane.stock ?? 0) + (run.laneSpent?.stock ?? 0) : (lanes?.freshByReader?.[id] ?? 0) + (run.freshReqs?.[id] ?? 0);
    const cap = run.kind === "stock" ? undefined : widenedOrdersCap(job, run.day, backfillRequestsLeft(state, run.day));
    const room = jobBudgetOf({
      dayLeft: this.requestsLeftFor(state, run),
      // a page read again (F4.3 retry, a re-read after a block cleared, the seller's own "Đồng bộ") is not charged to the reader's fresh cap twice
      lane: run.kind === "stock" ? "stock" : job.retry || run.pass === "reread" || run.pass === "manual" || run.trigger === "readback" ? "second" : (job.lane ?? "fresh"),
      id: job.id,
      spent,
      // the second pass exists only against a v2 backend: until it ran, catch-up leaves its hold alone
      secondHold:
        run.kind !== "stock" && run.v2 === true && run.pass !== "second" && !(sched.second?.day === run.day && sched.second.done),
      ...(sched.dayCost?.products ? { stockCost: sched.dayCost.products } : {}),
    });
    if (cap === undefined) return room;
    const dayLeft = this.requestsLeftFor(state, run);
    // the fresh readers after it in this run keep what their caps have left today (R2-1, D687: the shared affiliate cap once)
    const laterFresh = laterFreshRoom(run.jobs.slice(run.index + 1), spent);
    const freshGrant = jobBudgetOf({ dayLeft, lane: "fresh", id: job.id, spent, secondHold: false });
    return widenedOrdersGrant({ room, cap, dayLeft, laterFresh, freshGrant });
  }

  /**
   * The job's tab is gone (closed, or discarded by Chrome) before the page answered. The orders
   * reader opens its page once more (the owner accepts one extra tab for a moment); every other
   * reader, and a second loss, ends the job as ``closed``.
   */
  private async tabLost(sched: ReaderSchedule, run: ReaderRun): Promise<string> {
    const job = run.jobs[run.index];
    const current = run.current;
    if (job?.id === "orders" && current && !current.reopened) {
      await this.deps.tabs.close(current.tabId).catch(() => undefined); // a discarded tab is still there
      const { state } = await this.load();
      if (this.requestsLeftFor(state, run) > READER_PAGE_LOAD_COST) {
        const tabId = await this.deps.tabs.open(`${this.deps.origin}${readerPageUrl(job)}`);
        if (tabId !== undefined) {
          const charged = await this.charge(run, READER_PAGE_LOAD_COST, true);
          await this.save({ ...sched, run: { ...charged, current: { tabId, openedAt: this.deps.now(), reopened: true } } });
          return "reopened";
        }
      }
    }
    return this.finishJob(sched, run, "closed", false);
  }

  private async finishJob(sched: ReaderSchedule, run: ReaderRun, outcome: string, close = true): Promise<string> {
    const job = run.jobs[run.index];
    if (close && run.current) await this.deps.tabs.close(run.current.tabId).catch(() => undefined);
    // 0.3.55 (GAP-failed-page-loads-charged): a job that never got an answer gives its page loads back
    if (noAnswerOutcome(outcome)) run = await this.refundLoad(run);
    const spender = run.kind === "stock" ? "stock" : "readers";
    if (job?.id === "shop_totals" && job.lane === "catchup") await this.releaseHoleReserve(run.day);
    let dead = false;
    // a timeout / closed tab / tab that never opened with no request answered (its page load was given back above, so
    // `reqs` holds only requests that were answered) is the same silence as an http_0
    const silent = job !== undefined && silentOutcome(outcome) && (run.reqs?.[job.id] ?? 0) === 0;
    if (job && (noResponseOutcome(outcome) || silent)) {
      // no HTTP response at all: the first is the probe (the next job), the second stops the readers for the VN day
      dead = (await noteNoResponse(this.deps.storage, spender, run.day, this.iso())) === "stopped";
    } else if (job && outcome.startsWith("done")) {
      await noteResponse(this.deps.storage, spender, run.day);
    }
    const outcomes = job ? withOutcome(run.outcomes, job.id, outcome, job.retry === true) : { ...run.outcomes };
    // 0.3.27: when each page last read and posted (a read-back's captured waits for it)
    if (job && outcome.startsWith("done")) sched = { ...sched, readAt: { ...sched.readAt, [job.id]: this.deps.now() } };
    const next: ReaderRun = {
      ...run,
      outcomes,
      index: run.index + 1,
      current: undefined,
      loadCharged: 0,
      nextAt: this.deps.now() + this.gap(),
    };
    // 0.3.55: the second no-response stopped this spender: the rest of the run is not opened
    if (dead) return this.finishRun(this.readerFailAfter(sched, run.day, job?.id, outcome), next, undefined, "session_dead");
    if (next.index >= next.jobs.length) return this.finishRun(this.readerFailAfter(sched, run.day, job?.id, outcome), next);
    // 0.3.55 (GAP-connector-run-invisible-until-done): a run in progress is visible: one throttled tick after a finished job
    const progress = job ? this.progressTick(sched, next, job, outcome) : undefined;
    await this.save({
      ...sched,
      run: next,
      ...(progress ? { progressAt: { day: run.day, at: this.deps.now() } } : {}),
      ...this.readerFailPatch(sched, run.day, job?.id, outcome),
    });
    if (progress) await this.deps.sink.reportTick?.(progress).catch(() => undefined);
    this.deps.later?.((next.nextAt ?? 0) - this.deps.now() + 1_000, () => void this.tick());
    return outcome;
  }

  /**
   * 0.3.55: what a finished job tells Juli while its run goes on: the page's outcome, its requests and what each lane has
   * spent so far. A skip tick (it never merges the reader blocks nor starts the cards chain), at most one per
   * READER_PROGRESS_TICK_MS; undefined when throttled.
   */
  private progressTick(sched: ReaderSchedule, run: ReaderRun, job: PlannedJob, outcome: string): TickReport | undefined {
    const now = this.deps.now();
    if (sched.progressAt?.day === run.day && now - sched.progressAt.at < READER_PROGRESS_TICK_MS) return undefined;
    const outcomes: Record<string, string> = { [job.id]: outcome.slice(0, 160), [`req_${job.id}`]: String(run.reqs?.[job.id] ?? 0) };
    for (const [lane, n] of Object.entries(run.laneSpent ?? {})) outcomes[`req_lane_${lane}`] = String(n ?? 0);
    return { kind: "skip", trigger: "progress", result: "job_done", day: run.day, at: this.iso(), outcomes };
  }

  private async finishRun(
    sched: ReaderSchedule,
    run: ReaderRun,
    blocked?: ReaderBlockReason,
    outcome = "finished",
  ): Promise<string> {
    if (run.current) await this.deps.tabs.close(run.current.tabId).catch(() => undefined);
    const result = blocked ? `blocked:${blocked}` : outcome;
    sched = { ...sched, lanes: this.mergeLanes(sched, run) };
    // R0-shope-overview (0.3.44): a manual sync queued while this run went must survive its closing save
    const queuedNow = (await this.load()).sched.manualPending;
    if (queuedNow && !sched.manualPending) sched = { ...sched, manualPending: queuedNow };
    if (run.kind === "stock") {
      // The 06:30 stock read: its own bookkeeping; today's daily run is untouched (and starts next).
      await this.save({
        ...sched,
        run: undefined,
        stock: {
          ...(sched.stock ?? { attempts: 1 }),
          day: run.day,
          at: this.iso(),
          outcome: run.outcomes.products ?? result,
        },
      });
      await this.deps.alarms.clear(READER_WATCHDOG_ALARM).catch(() => undefined);
      await this.reportRun("stock", result, run);
      if (!blocked && sched.lastRunDay !== run.day) await this.setKick("after_stock", READER_KICK_DELAY_MINUTES);
      await this.kickManualPending(run.day);
      await this.rereadAfterRun();
      return `stock_${result}`;
    }
    if (run.trigger === "readback") {
      // a read-back's own run: the day's run and its outcomes are untouched
      await this.save({ ...sched, run: undefined });
      await this.deps.alarms.clear(READER_WATCHDOG_ALARM).catch(() => undefined);
      await this.reportRun("readback", result, run);
      await this.kickManualPending(run.day);
      await this.rereadAfterRun();
      return result;
    }
    // 0.3.29 (F4.2): the hole list's progress, in the run report (`catchup:<dataset>=<n> days left`)
    const holes = sched.holes?.day === run.day ? sched.holes.datasets : undefined;
    const progress = holes ? catchupSummary(daysLeft(holes, run.catchupRead)) : "";
    if (progress) run = { ...run, outcomes: { ...run.outcomes, catchup: `done:${progress}` } };
    // 0.3.38 (contract 9): a pass that ended on the budget, on the 3 h limit, or with every tab failing to open is not "done":
    // it starts again at the next wake the same day (the day's budget check keeps that from looping)
    const jobOutcomes = Object.entries(run.outcomes).filter(([id]) => id !== "catchup").map(([, o]) => o);
    const noTab = jobOutcomes.length > 0 && jobOutcomes.every((o) => o.startsWith("open_failed"));
    const notDone = result === "budget_spent" || result === "lane_cap" || result === "session_dead" || result === "expired" || noTab;
    const second = run.trigger === "second_pass" && sched.second ? { ...sched.second, done: true } : sched.second;
    const evening = run.trigger === "evening_pass" && sched.evening ? { ...sched.evening, done: true } : sched.evening;
    await this.save({
      ...sched,
      run: undefined,
      ...(notDone ? {} : { lastRunDay: run.day }),
      ...(second ? { second } : {}),
      ...(evening ? { evening } : {}),
      // A re-read (or a continued / second pass) keeps the day's earlier outcomes and replaces those of the pages it read again.
      lastRun: {
        day: run.day,
        at: this.iso(),
        outcomes: (run.trigger === "reread" || run.resume) && sched.lastRun?.day === run.day ? { ...sched.lastRun.outcomes, ...run.outcomes } : run.outcomes,
        ...(blocked ? { blocked } : {}),
      },
    });
    await this.deps.alarms.clear(READER_WATCHDOG_ALARM).catch(() => undefined);
    await this.reportRun(run.trigger ?? "daily", result, run);
    await this.kickManualPending(run.day);
    await this.rereadAfterRun();
    if (run.v2 && !blocked && !notDone) await this.armSecondPass(run);
    else await this.armContentRead(run);
    // at most EXPIRED_RETRY_KICKS_PER_DAY retry kicks after a 3 h expiry per day: a run that keeps expiring cannot loop
    // 0.3.39 (D379): a run whose every tab failed to open (no Chrome window) also gets a retry kick, from the same count
    if (notDone && (result === "expired" || noTab)) {
      const { sched: now } = await this.load();
      const used = now.expiredKicks?.day === run.day ? now.expiredKicks.n : 0;
      if (used < EXPIRED_RETRY_KICKS_PER_DAY) {
        await this.save({ ...now, expiredKicks: { day: run.day, n: used + 1 } });
        await this.setKick("retry", READER_KICK_RETRY_MINUTES);
      }
    }
    return result;
  }

  /** Requests the run charged, added to the day's lane / reader totals. */
  private mergeLanes(sched: ReaderSchedule, run: ReaderRun): NonNullable<ReaderSchedule["lanes"]> {
    const base = sched.lanes?.day === run.day ? sched.lanes : { day: run.day, byLane: {}, byReader: {}, freshByReader: {} };
    const byLane: Partial<Record<Lane, number>> = { ...base.byLane };
    for (const [lane, n] of Object.entries(run.laneSpent ?? {})) byLane[lane as Lane] = (byLane[lane as Lane] ?? 0) + (n ?? 0);
    const byReader: Record<string, number> = { ...base.byReader };
    for (const [id, n] of Object.entries(run.reqs ?? {})) byReader[id] = (byReader[id] ?? 0) + n;
    const freshByReader: Record<string, number> = { ...base.freshByReader };
    for (const [id, n] of Object.entries(run.freshReqs ?? {})) freshByReader[id] = (freshByReader[id] ?? 0) + n;
    return { day: run.day, byLane, byReader, freshByReader };
  }

  /**
   * 0.3.38 (contract 9): against a v2 backend the second pass (13:35 GMT+7, the content page's minute) replaces the
   * content read-back: the content page, readers that did not finish, then the catch-up the hold kept room for.
   */
  private async armSecondPass(run: ReaderRun): Promise<void> {
    // 0.3.42 (R2-2): the second pass's end arms the evening pass
    if (run.trigger === "second_pass") return this.armEveningPass(run.day);
    // D618 (0.3.53): a missed evening pass run this morning took the kick: the day's second pass gets it back
    if (run.trigger === "evening_pass") return this.rekickSecondPass(run.day);
    if (run.trigger === "reread") return;
    await this.armPassAt(run.day, "second");
    // D618 (0.3.53): an earlier day's evening pass was missed: it runs right after this main pass, then the second pass
    const { sched } = await this.load();
    if (run.pass === "main" && missedEvening(sched, run.day)) await this.setKick("evening_missed", READER_KICK_DELAY_MINUTES);
  }

  /** D618 (0.3.53): the kick of the day's second pass, when it is armed and not run yet (at least a minute out). */
  private async rekickSecondPass(day: string): Promise<void> {
    const { sched } = await this.load();
    if (sched.second?.day !== day || sched.second.done) return;
    await this.deps.alarms.create(READER_KICK_ALARM, { when: Math.max(sched.second.at, this.deps.now() + 60_000) });
  }

  /** 0.3.42 (R2-2): the evening pass (catch-up, history), once the day's second pass ended. */
  private async armEveningPass(day: string): Promise<void> {
    await this.armPassAt(day, "evening");
  }

  /** Arm the day's second (13:35 GMT+7) or evening (20:35 GMT+7 + jitter) pass once: its kick alarm, at least a minute out. */
  private async armPassAt(day: string, which: "second" | "evening"): Promise<void> {
    const { sched } = await this.load();
    if (sched[which]?.day === day) return;
    const now = this.deps.now();
    const at =
      which === "second" ? (gmt7DateStart(day) + CONTENT_READY_MINUTE_GMT7 * 60) * 1000 : eveningStartAt(day, (this.deps.random ?? Math.random)());
    await this.save({ ...sched, [which]: { day, at } });
    await this.deps.alarms.create(READER_KICK_ALARM, { when: Math.max(at, now + 60_000) });
  }

  /**
   * 0.3.42 (R2-4, D417): what the stock run needs to know before it reads: does another computer hold the shop's
   * reads today? The answer of today is kept; a skip whose `until` passed (the holder went silent) asks again.
   */
  private async leaseSkips(sched: ReaderSchedule, state: State, today: string, now: number): Promise<{ sched: ReaderSchedule; skip: boolean }> {
    const known = sched.lease?.day === today ? sched.lease : undefined;
    if (known && !(known.skip && known.until !== undefined && now >= known.until)) return { sched, skip: known.skip };
    let answer: ReadDays | undefined;
    try {
      answer = await this.deps.sink.readDays?.({ pass: "main", budgetLeft: readerRequestsLeft(state, today), blocked: this.blockedSections(sched, today) });
    } catch {
      answer = undefined;
    }
    // no answer (offline) or an old backend: the stock run goes on as before
    if (!answer || (answer.contract ?? 0) < 2) return { sched, skip: false };
    return this.noteLease(sched, today, answer, now);
  }

  /** 0.3.42 (R2-4, D417): keep the read-days answer's lease and the others' spend; a skip asks again at `takeover_at`. */
  private async noteLease(sched: ReaderSchedule, today: string, answer: ReadDays, now: number): Promise<{ sched: ReaderSchedule; skip: boolean }> {
    const skip = answer.skipReads === true;
    const next: ReaderSchedule = { ...sched, lease: { day: today, skip, ...(skip && answer.takeoverAt ? { until: answer.takeoverAt } : {}) } };
    await this.save(next);
    if (!skip && answer.othersUsed !== undefined) await noteOthersUsed(this.deps.storage, today, answer.othersUsed);
    if (skip && answer.takeoverAt && answer.takeoverAt > now) {
      await this.setKick("lease", Math.max(READER_KICK_DELAY_MINUTES, Math.ceil((answer.takeoverAt - now) / 60_000)));
      return { sched: (await this.load()).sched, skip };
    }
    return { sched: next, skip };
  }

  /**
   * 0.3.32: a daily run that ended before 13:30 GMT+7 did not read Phân tích Nội dung (the day is
   * not there yet): its own read-back run is armed for CONTENT_READY_MINUTE_GMT7 the same day.
   */
  private async armContentRead(run: ReaderRun): Promise<void> {
    const { state, sched } = await this.load();
    const shopId = state.token?.shop_id;
    if (!readerActive("affiliate_content", shopId) || (this.deps.readers && !this.deps.readers.includes("affiliate_content"))) return;
    if (run.jobs.some((j) => j.id === "affiliate_content")) return;
    const now = this.deps.now();
    const wait = CONTENT_READY_MINUTE_GMT7 - gmt7Minute(now);
    if (wait <= 0) return;
    await this.save({ ...sched, readback: { pages: ["affiliate_content"], at: this.iso(), notBefore: now + wait * 60_000 } });
    await this.deps.alarms.create(READER_KICK_ALARM, { delayInMinutes: wait });
  }

  /** 0.3.29 (F4.3): a data call proved a section while this run was going: arm the re-read of its blocked pages now. */
  private async rereadAfterRun(): Promise<void> {
    const { sched } = await this.load();
    const pending = sched.rereadAfterRun;
    if (!pending) return;
    const cleared = { ...sched, rereadAfterRun: undefined };
    await this.save(cleared);
    if (pending.day === gmt7Date(Math.floor(this.deps.now() / 1000))) await this.armReread(cleared, pending.section);
  }

  /** 0.3.55: today's hole-day re-read ran (or has nothing to read): the lower-value spenders may use its reserve. */
  private async releaseHoleReserve(day: string): Promise<void> {
    await this.deps.storage.set({ holeReread: { day } });
  }

  /** 0.3.55: a spender stopped for the VN day tells Juli once a day: a skip tick `session_dead`, trigger = the spender. */
  private async reportDead(spender: "readers" | "stock"): Promise<void> {
    const today = gmt7Date(Math.floor(this.deps.now() / 1000));
    if (!(await takeReport(this.deps.storage, spender, today))) return;
    const { state } = await this.load();
    const spent = state.budget?.day === today ? (state.budget.bySpender?.[spender] ?? 0) : 0;
    await this.deps.sink
      .reportTick?.({ kind: "skip", trigger: spender, result: "session_dead", day: today, at: this.iso(), outcomes: { [`req_lane_${spender}`]: String(spent) } })
      .catch(() => undefined);
  }

  private async reportRun(trigger: string, result: string, run: ReaderRun): Promise<void> {
    const { state, sched } = await this.load();
    // contract 6.2: req_<reader> (readers with requests), stopped_<dataset>; the cap by version is the client's
    const outcomes: Record<string, string> = { ...run.outcomes };
    for (const [id, n] of Object.entries(run.reqs ?? {})) if (n > 0) outcomes[`req_${id}`] = String(n);
    for (const dataset of stoppedFor(state, this.deps.version)) outcomes[`stopped_${dataset}`] = "drift";
    // 0.3.55: what each spender charged today (a burn is attributable the same day) and a stop for a dead session
    const bySpender = state.budget?.day === run.day ? (state.budget.bySpender ?? {}) : {};
    for (const [spender, n] of Object.entries(bySpender)) if (n > 0) outcomes[`req_lane_${spender}`] = String(n);
    if (result === "session_dead") {
      const spender = run.kind === "stock" ? "stock" : "readers";
      outcomes[`req_lane_${spender}`] = String(bySpender[spender] ?? 0); // the lane is named even when it spent nothing
      await takeReport(this.deps.storage, spender, run.day);
    }
    // batch 8 (0.3.40): the first run that reads a page after a stall clears Ops' "scheduler" problem
    if (sched.stall && !sched.stall.recovered && Object.values(run.outcomes).some((o) => o.startsWith("done"))) {
      outcomes.scheduler = "done:recovered";
      await this.save({ ...sched, stall: { ...sched.stall, recovered: true } });
    }
    let v2: TickV2 | undefined;
    if (run.v2) {
      const lanes = sched.lanes?.day === run.day ? sched.lanes.byLane : {};
      const used = DAILY_REQUEST_BUDGET - requestsLeft(state, run.day);
      v2 = {
        pass: run.kind === "stock" ? "stock" : (run.pass ?? "main"),
        budget: {
          used,
          left: readerRequestsLeft(state, run.day),
          lanes: Object.fromEntries((["fresh", "catchup", "history", "stock", "second"] as const).map((lane) => [lane, lanes[lane] ?? 0])),
        },
        ...(run.unpaidTries && run.unpaidTries.length > 0 ? { unpaid_tries: run.unpaidTries } : {}),
        ...(run.unavailable && run.unavailable.length > 0 ? { unavailable: run.unavailable } : {}),
        ...(run.catchupRead && Object.keys(run.catchupRead).length > 0 ? { read_days: run.catchupRead } : {}),
      };
    }
    this.runReported = true;
    await this.deps.sink
      .reportTick?.({ kind: "run", trigger, result, day: run.day, at: this.iso(), outcomes, ...(v2 ? { v2 } : {}) })
      .catch(() => undefined);
  }

  /** The day's request budget is spent: this job and the rest wait for tomorrow's run. */
  private async budgetSpent(sched: ReaderSchedule, run: ReaderRun, result: "budget_spent" | "lane_cap" = "budget_spent"): Promise<string> {
    const outcomes = { ...run.outcomes };
    // 0.3.56 (D733): a lane cap names its jobs waiting_lane; only a spent day budget is waiting_budget
    const waiting = result === "lane_cap" ? "waiting_lane" : "waiting_budget";
    for (const job of run.jobs.slice(run.index)) outcomes[job.id] = mergeOutcome(outcomes[job.id], waiting);
    return this.finishRun(sched, { ...run, outcomes }, undefined, result);
  }

  /**
   * A login wall or CAPTCHA on the current page (0.3.22). It blocks only this page when a page of
   * ANOTHER section read fine in this run and that section has no wall since: the session is alive,
   * this section asks again (Phân tích bán hàng's password re-confirmation). The run goes on; the
   * page's outcome is "blocked:<reason>", told to Juli in the run report and as a stop event. With
   * no such proof (the first page of a run, or walls in both sections) it is a session-wide logout:
   * the whole run stops as before, so a logged-out session gets no more tabs than before 0.3.22.
   */
  private async wall(sched: ReaderSchedule, run: ReaderRun, reason: "login" | "captcha" | "password_recheck" | "traffic_check", detail?: string): Promise<string> {
    // 0.3.28 (F5.3): Shopee's traffic check is never one page only: everything pauses
    if (reason === "traffic_check") return this.block(sched, run, reason, detail);
    const job = run.jobs[run.index];
    if (!job || (run.kind === "stock" && reason !== "password_recheck")) return this.block(sched, run, reason, detail);
    const section = readerSection(job.id);
    const walls = run.walls ?? {};
    // The password dialog itself proves the session is logged in: it is always this page only
    // (0.3.25), in any run, even on its first page; no run-wide stop, no cool-down.
    // 0.3.29: a re-read starts from a data call that proved its own section alive (run.live is seeded with it)
    const proof =
      reason === "password_recheck" ||
      (run.live ?? []).some((s) => (s !== section || run.trigger === "reread") && !walls[s]) ||
      // 0.3.58 (GAP-evening-pass-stops-on-dc-login): a Data Center login wall before any other section was
      // walled is that section's block (its per-tab password re-check), not a logout; a real logout walls the
      // next other-section page too, which has no proof and stops the run as before
      (reason === "login" && section === DATACENTER_SECTION && !Object.keys(walls).some((s) => s !== section));
    if (!proof) return this.block(sched, run, reason, detail);
    const count = (walls[section]?.count ?? 0) + 1;
    await this.deps.sink
      .reportBlock?.({
        reader: job.id,
        page: READER_PAGES[job.id].path,
        status: reason,
        code: `reader_only${detail ? `:${detail}` : ""}`.slice(0, 40),
        at: this.iso(),
      })
      .catch(() => undefined);
    return this.finishJob(sched, { ...run, walls: { ...walls, [section]: { count, reason } } }, `blocked:${reason}`);
  }

  /** A stop that halts every reader: close the tab, remember why, tell Juli, open no other page. */
  private async block(sched: ReaderSchedule, run: ReaderRun, reason: ReaderBlockReason, detail?: string): Promise<string> {
    const job = run.jobs[run.index];
    const now = this.deps.now();
    const until = now + blockMs(reason);
    // contract R: the page's outcome reads "blocked:traffic_check" (section seller_centre) with the
    // pause's end in the outcome's note (the tick's outcomes already carry "<outcome>|<note>")
    const outcome = reason === "traffic_check" ? `blocked:traffic_check|until=${new Date(until).toISOString()}` : `blocked_${reason}`;
    const outcomes = job ? withOutcome(run.outcomes, job.id, outcome, job.retry === true) : { ...run.outcomes };
    // Ops sees the stop (reader, page, status, time); a failed post never changes the stop.
    await this.deps.sink
      .reportBlock?.({
        reader: job?.id ?? "products",
        page: job ? READER_PAGES[job.id].path : "",
        status: reason,
        ...(detail ? { code: detail.slice(0, 40) } : {}),
        at: this.iso(),
      })
      .catch(() => undefined);
    return this.finishRun(
      { ...sched, blocked: { at: this.iso(), reason, page: job?.id ?? "products", until } },
      { ...run, outcomes },
      reason,
    );
  }

  /**
   * A stop seen OUTSIDE the readers (a fill job's page asked for the Shopee password again): the
   * same cool-down as a login wall, the run in progress is ended (its tab closed), and Juli is told.
   */
  haltFor(reason: ReaderBlockReason, page: string, detail?: string): Promise<void> {
    return this.exclusive(async () => {
      const { sched } = await this.load();
      const now = this.deps.now();
      const until = now + blockMs(reason);
      // a firm stop in force (traffic check, rate limit) is never replaced by a liftable one, never
      // shortened, and the same stop seen again is neither extended nor told twice
      const held = sched.blocked;
      if (held && firm(held.reason) && held.until > now && (!firm(reason) || held.reason === reason || held.until >= until)) return;
      const blocked = { at: this.iso(), reason, page: sched.run?.jobs[sched.run.index]?.id ?? ("products" as ReaderId), until };
      if (sched.run) await this.finishRun({ ...sched, blocked }, sched.run, reason);
      else await this.save({ ...sched, blocked });
      await this.deps.sink
        .reportBlock?.({ reader: "fill", page, status: reason, ...(detail ? { code: detail.slice(0, 40) } : {}), at: this.iso() })
        .catch(() => undefined);
      if (reason === "traffic_check") {
        // 0.3.28 (F5.3b): a traffic check seen by a FILL tab reaches Juli as a block too: a run tick
        // whose one page outcome is the fill's (the backend merges a non-daily run's blocks, section
        // seller_centre), with the pause's end in the outcome's note
        await this.deps.sink
          .reportTick?.({
            kind: "run",
            trigger: "fill",
            result: "blocked:traffic_check",
            day: gmt7Date(Math.floor(now / 1000)),
            at: this.iso(),
            outcomes: { fill: `blocked:traffic_check|until=${new Date(until).toISOString()}` },
          })
          .catch(() => undefined);
      }
    });
  }

  /**
   * 0.3.28 (F5.3): a tab's address changed. The scheduler's own reader tab on Shopee's traffic-check
   * page stops the run and pauses everything (6 h). True when the tab is the scheduler's own.
   */
  onTabUrl(tabId: number, url: string | undefined): Promise<boolean> {
    return this.exclusive(async () => {
      const { sched } = await this.load();
      const run = sched.run;
      if (!run?.current || run.current.tabId !== tabId) return false;
      if (trafficCheckUrl(url)) await this.block(sched, run, "traffic_check", "page");
      return true;
    });
  }

  /** The content script of a tab reports ready. True when the tab is the scheduler's own. */
  onTabReady(tabId: number, url: string | undefined): Promise<boolean> {
    return this.exclusive(async () => {
      const { sched } = await this.load();
      const run = sched.run;
      if (!run?.current || run.current.tabId !== tabId) return false;
      if (run.current.sentAt !== undefined) return true; // a reload / SPA re-run: the job is already sent
      const job = run.jobs[run.index] as PlannedJob;
      const pathname = (() => {
        try {
          return new URL(url ?? "").pathname;
        } catch {
          return "";
        }
      })();
      const wall = blockedPath(pathname);
      if (wall) {
        await this.wall(sched, run, wall);
        return true;
      }
      if (!pathname.startsWith(READER_PAGES[job.id].path)) {
        // Seller Centre sent the tab elsewhere (a section this sub-account may not have).
        await this.finishJob(sched, run, "redirected");
        return true;
      }
      await this.sendJob(sched, run, tabId, job); // not listening yet: the watchdog sends it again (advance)
      return true;
    });
  }

  /** Send the run's current job to its tab and remember it went out; false when the content script is not listening. */
  private async sendJob(sched: ReaderSchedule, run: ReaderRun, tabId: number, job: PlannedJob): Promise<boolean> {
    // 0.3.38 (contract 8): the job gets what its lane has left, never more than the day has
    const budget = Math.max(0, this.jobRoom((await this.load()).state, sched, run, job));
    try {
      await this.deps.tabs.send(tabId, {
        type: "reader-job",
        job: {
          id: job.id,
          ...(job.days ? { days: job.days } : {}),
          ...(job.itemIds ? { itemIds: job.itemIds } : {}),
          ...(job.campaignIds ? { campaignIds: job.campaignIds } : {}),
          // The list titles reach the page (0.3.16): before, the reader never saw them.
          ...(job.campaignNames ? { campaignNames: job.campaignNames.map((n) => n.slice(0, 255)) } : {}),
          ...(job.orderIds ? { orderIds: job.orderIds } : {}),
          ...(job.orderSns ? { orderSns: job.orderSns } : {}),
        ...(job.incomeFor ? { incomeFor: job.incomeFor } : {}),
        ...(job.fixBodies ? { fixBodies: job.fixBodies } : {}),
        ...(job.fixLast ? { fixLast: job.fixLast } : {}),
          ...(job.history ? { history: job.history } : {}),
          ...(job.sinceDay ? { sinceDay: job.sinceDay } : {}),
          ...(job.historyDays ? { historyDays: job.historyDays } : {}),
          ...(job.flashRead ? { flashRead: job.flashRead } : {}),
          ...(job.flash === false ? { flash: false } : {}),
          // 0.3.54 (D706 (4)): the catch-up lane's shop totals are asked one day per request
          ...(job.lane === "catchup" ? { catchup: true } : {}),
          // 0.3.39 (D379): the page's second load in this run waits longer for its own calls
          ...(run.current?.reopened ? { slow: true } : {}),
          // 0.3.57 (GAP-password-recheck-per-page): one whole password wait per section and run
          ...(run.walls?.[readerSection(job.id)]?.reason === "password_recheck" ? { passwordWait: false } : {}),
          // What is left of today's shared budget for this job's own requests.
          budget,
        },
      });
    } catch {
      return false;
    }
    const current = run.current as NonNullable<ReaderRun["current"]>;
    await this.save({ ...sched, run: { ...run, current: { ...current, sentAt: this.deps.now() } } });
    return true;
  }

  /**
   * 0.3.29 (F4.6): a page that captures its own request (affiliate pages, the order page's income call,
   * promotions) missed it: close the tab and load the page once more in the same run (navigation only,
   * counted against the budget). Undefined when it was loaded twice already or the budget has no room.
   */
  private async reloadJob(sched: ReaderSchedule, run: ReaderRun, anyPage = false): Promise<string | undefined> {
    const job = run.jobs[run.index];
    const current = run.current;
    if (!job || !current || current.reopened || !(anyPage || READER_RELOAD_ONCE.includes(job.id))) return undefined;
    await this.deps.tabs.close(current.tabId).catch(() => undefined);
    const { state } = await this.load();
    if (this.requestsLeftFor(state, run) <= READER_PAGE_LOAD_COST) return undefined;
    const tabId = await this.deps.tabs.open(`${this.deps.origin}${readerPageUrl(job)}`);
    if (tabId === undefined) return undefined;
    // 0.3.39 (D379): the second load is shown once (a background tab Chrome throttles may never make the
    // page's own calls) before the page gives up; the seller's tab gets focus back when it closes
    if (anyPage) await this.deps.tabs.focus?.(tabId).catch(() => undefined);
    const charged = await this.charge(run, READER_PAGE_LOAD_COST, true);
    await this.save({ ...sched, run: { ...charged, current: { tabId, openedAt: this.deps.now(), reopened: true } } });
    return "reopened";
  }

  /** A page hook's answer for the job it was sent. True when the tab is the scheduler's own. */
  /**
   * R0-password-modal-wait (Q169): the page hook waits on Seller Centre's password re-check modal
   * (the seller types it in the open tab; the Connector never does). Noted on the current page so
   * its timeout grows by the wait and the popup asks the seller. Another tab's note is ignored.
   */
  onWaiting(tabId: number, message: { reason?: unknown }): Promise<boolean> {
    return this.exclusive(async () => {
      const { sched } = await this.load();
      const run = sched.run;
      if (!run?.current || run.current.tabId !== tabId) return false;
      if (message.reason === "cleared") {
        // F2: the modal is gone: no more waiting line, and only the time actually waited extends the cap
        const { waiting, ...rest } = run.current;
        if (!waiting) return false;
        const waited = Math.min(PASSWORD_MODAL_WAIT_MS, Math.max(0, this.deps.now() - waiting.at));
        run.current = { ...rest, waitedMs: (rest.waitedMs ?? 0) + waited };
      } else if (message.reason === "password_modal") {
        const first = !run.current.waiting;
        run.current = { ...run.current, waiting: { reason: "password_modal", at: this.deps.now() } };
        await this.save(sched);
        // 0.3.57 (GAP-password-recheck-per-page): Shopee asks again in each new tab, so the seller must
        // confirm in THIS one: show it in its window (never the window's focus; never typed into)
        if (first) await this.deps.tabs.focus?.(tabId).catch(() => undefined);
        return true;
      } else return false;
      await this.save(sched);
      return true;
    });
  }

  onResult(tabId: number, message: { job?: unknown; status?: unknown; detail?: unknown; responses?: unknown }): Promise<boolean> {
    return this.exclusive(async () => {
      const { state, sched } = await this.load();
      let run = sched.run;
      if (!run?.current || run.current.tabId !== tabId) return false;
      const job = run.jobs[run.index] as PlannedJob;
      if (message.job !== job.id) return true; // stale
      const status = String(message.status ?? "error");
      if (status === "blocked_traffic_check") {
        run = await this.countRequests(run, message.responses);
        await this.block(sched, run, "traffic_check", "page");
        return true;
      }
      if (status === "blocked_captcha" || status === "blocked_login" || status === "blocked_password_recheck") {
        const detail = outcomeNote(message.detail).replace(/[^A-Za-z0-9_.:-]/g, "_");
        const reason = status === "blocked_captcha" ? "captcha" : status === "blocked_password_recheck" ? "password_recheck" : "login";
        await this.wall(sched, run, reason, detail || undefined);
        return true;
      }
      if (status === "blocked_rate") {
        run = await this.countRequests(run, message.responses);
        await this.block(sched, run, "rate_limit", String((message as { detail?: unknown }).detail ?? ""));
        return true;
      }
      if (status === "blocked_no_permission") {
        // 0.3.26: the account may not open this page (Tài chính): this page only, the run goes on.
        // Told to Juli in the run report ("blocked:no_permission" -> Thực hiện's block line).
        // The queue is kept whole (shopReaderState does not run) and the page is tried again tomorrow.
        run = await this.countRequests(run, message.responses);
        const detail = outcomeNote(message.detail).replace(/[^A-Za-z0-9_.:-]/g, "_");
        await this.deps.sink
          .reportBlock?.({
            reader: job.id,
            page: READER_PAGES[job.id].path,
            status: "no_permission",
            code: `reader_only${detail ? `:${detail}` : ""}`.slice(0, 40),
            at: this.iso(),
          })
          .catch(() => undefined);
        await this.finishJob(sched, run, `blocked:no_permission${detail ? `|${detail}` : ""}`);
        return true;
      }
      // 0.3.38 (contract 4, R5): a reader that stopped on its budget hands back what it read: that is posted
      // (the cut day incomplete) like a finished read, and the job ends as waiting_lane (0.3.56).
      // Only against a v2 backend (the run's read-days answer had contract >= 2): a v1 backend / postReader knows no cut day,
      // so there the answer is dropped as in 0.3.37 (the day's budget check ends the run).
      const cut = run.v2 === true && status === "budget_spent" && Array.isArray(message.responses) && message.responses.length > 0;
      if (status === "budget_spent" && !cut) {
        run = await this.countRequests(run, message.responses);
        // 0.3.55: the page's `budget_spent` is its JOB budget (the lane's room, `sendJob`); the day has room when more than
        // a page load is left: then it was the lane / reader cap, not the day's budget, and it is named so
        const dayHasRoom = this.requestsLeftFor((await this.load()).state, run) > READER_PAGE_LOAD_COST;
        // the page never read anything: its page load is given back (a lane cap hit by the load itself is not a spend)
        if (dayHasRoom && !(Array.isArray(message.responses) && message.responses.length > 0)) run = await this.refundLoad(run);
        // 0.3.39 (D379, owner 2026-12-08): a stop on the job's own lane cap ends that job only (waiting_lane, 0.3.56); the
        // run goes on while the day's budget has room for another page (lane caps are contract 8: a v2 run only)
        if (run.v2 === true && dayHasRoom) {
          await this.finishJob(sched, run, "waiting_lane");
          return true;
        }
        if (run.current) await this.deps.tabs.close(run.current.tabId).catch(() => undefined);
        await this.budgetSpent(sched, { ...run, current: undefined, outcomes: { ...run.outcomes } }, dayHasRoom ? "lane_cap" : "budget_spent");
        return true;
      }
      // The hook's reason, short and free of order ids / buyer data (endpoint + http status only).
      const note = outcomeNote(message.detail);
      if (status === "needs_template" || status === "needs_data_page") {
        // 0.3.29 (F4.6, F4.9): the page's own request was not seen: load the page once more in this run
        run = await this.countRequests(run, message.responses);
        // 0.3.39 (D379): every page gets this second (shown, slower) load, not only the captured-only ones
        if (await this.reloadJob(sched, run, status === "needs_template")) return true;
      }
      if (status !== "done" && !cut) {
        await this.finishJob(sched, run, note ? `${status}:${note}` : status);
        return true;
      }
      const responses = Array.isArray(message.responses) ? (message.responses as ReaderResponse[]) : [];
      // G8: the Flash Sale pass is a once-a-run cost, not a day's (the planner reserves it apart)
      const replays = responses.filter((r) => r.source === "replay" && r.endpoint !== "flash_sale_slots" && r.endpoint !== "flash_sale_ranking").length;
      run = await this.countRequests(run, responses);
      const readerJob: ReaderJob & { budgetCut?: boolean } = {
        id: job.id,
        days: job.days,
        ...(job.itemIds ? { itemIds: job.itemIds } : {}),
        ...(job.campaignIds ? { campaignIds: job.campaignIds } : {}),
        ...(job.campaignNames ? { campaignNames: job.campaignNames } : {}),
        ...(job.orderIds ? { orderIds: job.orderIds } : {}),
        ...(job.orderSns ? { orderSns: job.orderSns } : {}),
        ...(job.incomeFor ? { incomeFor: job.incomeFor } : {}),
        ...(job.fixBodies ? { fixBodies: job.fixBodies } : {}),
        ...(job.fixLast ? { fixLast: job.fixLast } : {}),
        ...(job.history ? { history: job.history } : {}),
        ...(job.sinceDay ? { sinceDay: job.sinceDay } : {}),
        ...(job.historyDays ? { historyDays: job.historyDays } : {}),
        // 0.3.54 (D706): the soft-drift report names the job kind (catch-up vs scheduled)
        ...(job.lane === "catchup" ? { catchup: true } : {}),
        // the cut day is posted incomplete (`complete: false`): the poster reads this flag
        ...(cut ? { budgetCut: true } : {}),
        // 0.3.38: the read-days answer had contract >= 2: the readers' posts say whether a day was read whole
        ...(run.v2 ? { v2: true } : {}),
      };
      const posted = await this.deps.sink.postReader(readerJob, responses);
      const skippedEntries =
        job.id === "ads" ? (job.days ?? []).reduce((sum, day) => sum + adsDayAnswer(responses, day).skipped, 0) : 0;
      const summary = [
        // 0.3.34 (C-H1): the summary keeps the plain head ("=rejected", what Juli's reader_status
        // reads); the reason goes after it (jobOutcome)
        ...Object.entries(posted).map(([key, outcome]) => `${key}=${String(outcome).split(":", 1)[0]}`),
        // Entries without a campaign id (GMV Max shop-level, totals) are counted, never drift.
        ...(skippedEntries > 0 ? [`ads_entries_skipped=${skippedEntries}`] : []),
      ].join(",");
      // An ads day is read only when Juli accepted its upload: a failed, queued or empty
      // ("ignored" -- Shopee had not finished the day) answer leaves it in the plan.
      const adsPosted =
        job.id === "ads"
          ? [
              ...(sched.adsPosted ?? []),
              ...(job.days ?? []).filter((day) => adsDayRead(posted[`ads_campaign_daily:${day}`] as CaptureOutcome | undefined, responses, day)),
            ].slice(-ADS_DONE_KEPT)
          : sched.adsPosted;
      const adsHistory = job.id === "ads" ? this.adsHistoryAfter(sched.adsHistory, job, posted, responses, adsPosted ?? []) : sched.adsHistory;
      const itemIds = job.id === "products" ? ids(responses, sched.itemIds) : sched.itemIds;
      const viewedNow = job.id === "product_period" ? viewedItemIds(responses) : [];
      const viewedItems = viewedNow.length > 0 ? { day: run.day, ids: viewedNow } : sched.viewedItems;
      // batch 8 (0.3.40, A7): a slot whose ranking landed settled (A4) is never read again
      const flashNow = job.id === "traffic" ? settledRankings(responses) : [];
      const flashRead = flashNow.length > 0 ? [...new Set([...(sched.flashRead ?? []), ...flashNow])].slice(-FLASH_SALE_READ_KEPT) : sched.flashRead;
      const trafficDone =
        job.id === "item_traffic"
          ? [...(sched.trafficDone ?? []), ...completedTrafficDays(readerJob, responses)].slice(-TRAFFIC_DONE_KEPT)
          : sched.trafficDone;
      // The list's settings landed: remember the day and the ongoing campaigns for ads_detail.
      const settingsPosted =
        job.id === "ads" &&
        Object.entries(posted).some(([key, outcome]) => key.startsWith("ads_campaign_settings:") && outcome === "posted");
      const adsSettingsDay = settingsPosted ? run.day : sched.adsSettingsDay;
      const adsCampaigns = job.id === "ads" && settingsPosted ? ongoingAdsCampaigns(responses) : sched.adsCampaigns;
      const adsShopCampaigns = job.id === "ads" && settingsPosted ? shopPlusCampaigns(responses) : sched.adsShopCampaigns;
      const unsettled = job.id === "orders" ? await this.unsettledPicks(sched, run, responses) : [];
      const extra = this.shopReaderState(sched, run, job, posted, responses, state.token?.shop_id, !note.startsWith("partial"), note, unsettled);
      // 0.3.19: the product list with stock landed (the 06:30 stock read counts it), the traffic days posted.
      const productsAt = job.id === "products" && posted.item_snapshot === "posted" ? this.deps.now() : sched.productsAt;
      const trafficOverviewDone =
        job.id === "traffic"
          ? [
              ...(sched.trafficOverviewDone ?? []),
              ...(job.days ?? []).filter((day) => posted[`traffic_overview:${day}:confirmed`] === "posted"),
            ].slice(-TRAFFIC_OVERVIEW_DONE_KEPT)
          : sched.trafficOverviewDone;
      // The page read: its section's session is alive (0.3.22), and its wall count starts again.
      const section = readerSection(job.id);
      const { [section]: _cleared, ...walls } = run.walls ?? {};
      // 0.3.29 (F4.3): this section answered, so the pages it blocked earlier in THIS run (a password dialog the
      // seller has since confirmed) are queued once more at the end of the run; their outcome is replaced by the
      // new read, so the run's report does not write the cleared block again.
      const retried = new Set(run.retried ?? []);
      const again = run.jobs
        .slice(0, run.index)
        .filter((j) => readerSection(j.id) === section && !retried.has(j.id) && (run.outcomes[j.id] ?? "").split("|").some((part) => /^blocked:(login|password_recheck)/.test(part)));
      for (const j of again) retried.add(j.id);
      const retries = again.map((j) => ({ ...j, retry: true }));
      const catchupRead = this.catchupRead(run, job, readerJob, posted, responses);
      // R0.N5: the days this job posted, early or settled, for the local re-read ledger
      const landedNow = this.catchupRead({ ...run, catchupRead: undefined }, { ...job, days: job.days && job.days.length > 0 ? job.days : lastFinishedDays(this.deps.now(), 1) }, readerJob, posted, responses);
      const keyed: Record<string, string[]> = { ...(landedNow ?? {}) };
      for (const [key, result] of Object.entries(posted)) {
        const m = /^([a-z_]+):(\d{4}-\d{2}-\d{2})/.exec(key);
        if (m && result === "posted") keyed[m[1] as string] = [...new Set([...(keyed[m[1] as string] ?? []), m[2] as string])];
      }
      const earlyReads = Object.keys(keyed).length > 0 ? noteEarlyReads(sched.earlyReads, keyed, this.deps.now()) : sched.earlyReads;
      const tries = job.id === "order_income" && !cut ? this.unpaidTriesOf(sched, job, posted, responses) : [];
      // 0.3.38 (contract 7): the days the readers found Shopee cannot answer ("<dataset>:<day>" = "unavailable:<reason>")
      // 0.3.39 (D379): and the hole days Shopee refused with an error code
      const unavailable = run.v2 ? [...unavailableDays(posted), ...refusedDays(job, responses)] : [];
      let outcome = jobOutcome(job.id, posted, summary, note, responses);
      // a cut read keeps what it posted but is not final: waiting_lane leads (the second pass reads it again)
      if (cut) outcome = mergeOutcome("waiting_lane", outcome);
      // 0.3.29 (F4.6): an affiliate period answered "empty" while the programme showed data in this run is a failed read
      let waitingData = false;
      if (AFFILIATE_PERIOD_READERS.has(job.id) && run.affiliateData && /=empty\b/.test(outcome) && !/=posted\b/.test(outcome)) {
        // 0.3.39 (D379): against a v2 backend, a day of the last AFFILIATE_EMPTY_SETTLED_DAYS is not a failure
        // but "waiting_data": Shopee has not filled the period yet. Not final (the second pass and tomorrow read it
        // again), never counted as a failed read, and the day is not marked read today. An older day's empty is accepted.
        waitingData = run.v2 === true && affiliateDaysRecent(job.days, this.deps.now());
        outcome = waitingData ? `waiting_data:${job.id}` : `error:${job.id}:empty_with_data`;
      }
      const affiliateData =
        run.affiliateData === true ||
        ((job.id === "affiliate" || job.id === "affiliate_dashboard") &&
          Object.entries(posted).some(([key, result]) => /^affiliate_(order_lines|shop_period)/.test(key) && result === "posted"));
      const read: ReaderRun = {
        ...run,
        live: [...new Set([...(run.live ?? []), section])],
        walls,
        jobs: [...run.jobs, ...retries],
        retried: [...retried],
        ...(catchupRead && !waitingData ? { catchupRead } : {}),
        ...(affiliateData ? { affiliateData } : {}),
        ...(tries.length > 0 ? { unpaidTries: [...(run.unpaidTries ?? []), ...tries].slice(-100) } : {}),
        ...(unavailable.length > 0 ? { unavailable: [...(run.unavailable ?? []), ...unavailable].slice(-200) } : {}),
      };
      // contract 3.1 / 8: the days accepted complete today, and what a catch-up day last cost (per reader)
      const readToday = waitingData ? undefined : this.readTodayAfter(sched, run.day, catchupRead, run.catchupRead);
      const dayCost = job.lane === "catchup" && (job.days?.length ?? 0) > 0 && replays > 0 ? { ...sched.dayCost, [job.id]: Math.max(1, Math.ceil(replays / (job.days?.length ?? 1))) } : sched.dayCost;
      const stockCost = run.kind === "stock" && job.id === "products" ? { ...(dayCost ?? {}), products: Math.max(1, (read.laneSpent?.stock ?? 0)) } : dayCost;
      // 0.3.54 (D706 (5)): each hole day this read answered with GMV but no day points counts one soft try today
      const softDays = job.id === "shop_totals" ? softTotalsDays(responses, job.days, this.deps.now()) : [];
      const softTries = softDays.length > 0 ? softTriesAfter(sched.softTries, run.day, "shop_overview", softDays) : undefined;
      await this.finishJob(
        { ...sched, ...(softTries ? { softTries } : {}), adsPosted, adsHistory, itemIds, trafficDone, adsSettingsDay, adsCampaigns, adsShopCampaigns, ...(earlyReads ? { earlyReads } : {}), productsAt, trafficOverviewDone, viewedItems, ...(flashRead ? { flashRead } : {}), ...extra, ...(readToday ? { readToday } : {}), ...(stockCost ? { dayCost: stockCost } : {}) },
        read,
        outcome,
      );
      // a cut that emptied the day ends the run; one that only hit its lane's cap lets the run go on
      if (cut) {
        const after = await this.load();
        if (after.sched.run && this.requestsLeftFor(after.state, after.sched.run) <= READER_PAGE_LOAD_COST) await this.budgetSpent(after.sched, after.sched.run);
      }
      return true;
    });
  }

  /** Days accepted complete this VN day, per dataset (contract 3.1): `landed` is the run's progress after this job. */
  private readTodayAfter(sched: ReaderSchedule, day: string, landed: Record<string, string[]> | undefined, before: Record<string, string[]> | undefined): ReaderSchedule["readToday"] | undefined {
    if (!landed || landed === before) return undefined;
    const base = sched.readToday?.day === day ? sched.readToday.datasets : {};
    const datasets: Record<string, string[]> = { ...base };
    for (const [dataset, days] of Object.entries(landed)) datasets[dataset] = [...new Set([...(datasets[dataset] ?? []), ...days])].slice(-90);
    return { day, datasets };
  }

  /** #278: one entry per named order whose page was opened and read (its keyed ref, never an order id). */
  private unpaidTriesOf(sched: ReaderSchedule, job: PlannedJob, posted: Record<string, string>, responses: ReaderResponse[]): { ref: string; result: "paid" | "not_final" | "not_read" }[] {
    const sent = new Set(job.orderIds ?? []);
    const answered = new Set(responses.filter((r) => (r.endpoint === "order_income_components" || r.endpoint === "order_detail") && r.orderId).map((r) => r.orderId as string));
    const landed = posted.order_income === "posted" || posted.order_income === "queued";
    const read = landed ? incomeReadIds(responses) : new Set<string>();
    return (sched.incomeQueue ?? [])
      .filter((o) => o.ref && sent.has(o.id))
      .map((o) => ({ ref: o.ref as string, result: read.has(o.id) ? ("paid" as const) : answered.has(o.id) ? ("not_final" as const) : ("not_read" as const) }));
  }

  /** 0.3.29 (F4.2): the hole days this job's posts landed (per dataset), added to the run's progress. */
  private catchupRead(run: ReaderRun, job: PlannedJob, readerJob: ReaderJob, posted: Record<string, string>, responses: ReaderResponse[]): Record<string, string[]> | undefined {
    const days = job.days ?? [];
    const landed: Record<string, string[]> = {};
    const add = (dataset: string, list: string[]) => {
      if (list.length > 0) landed[dataset] = [...new Set([...(run.catchupRead?.[dataset] ?? []), ...list])];
    };
    if (job.id === "traffic") {
      for (const [dataset, list] of Object.entries(trafficDaysRead(days, posted))) add(dataset, list);
    } else if (job.id === "ads") {
      add("ads_campaign_daily", days.filter((day) => adsDayRead(posted[`ads_campaign_daily:${day}`] as CaptureOutcome | undefined, responses, day)));
    } else if (job.id === "item_traffic") {
      add("item_traffic_sources", completedTrafficDays(readerJob, responses));
    } else if (job.id === "shop_totals" && posted["shop_overview:confirmed"] === "posted") {
      add("shop_overview", days);
    } else if (job.id === "ads_products") {
      if (Object.entries(posted).some(([key, outcome]) => key.startsWith("ads_campaign_period") && outcome === "posted")) add("ads_campaign_period", days);
    }
    // 0.3.38: the readers added for contract 2 (item lists, the affiliate pages) name each day they posted as "<dataset>:<day>..."
    if (job.lane === "catchup" && !["traffic", "ads", "item_traffic", "shop_totals", "ads_products"].includes(job.id)) {
      for (const [key, outcome] of Object.entries(posted)) {
        const m = /^([a-z_]+):(\d{4}-\d{2}-\d{2})/.exec(key);
        if (m && outcome === "posted" && days.includes(m[2] as string) && (READER_DATASETS[job.id] as readonly string[]).includes(m[1] as string)) add(m[1] as string, [m[2] as string]);
      }
    }
    return Object.keys(landed).length > 0 ? { ...(run.catchupRead ?? {}), ...landed } : undefined;
  }

  /** The job's own replayed requests count against today's shared budget (page-made calls do not). */
  private countRequests(run: ReaderRun, responses: unknown): Promise<ReaderRun> {
    const list = Array.isArray(responses) ? (responses as ReaderResponse[]) : [];
    // 0.3.55: a request with no HTTP response (status 0) is free
    return this.charge(run, list.filter((r) => r.source === "replay" && r.status !== 0).length);
  }

  /**
   * 7b (owner #101): the orders of this list read that Juli names as completed without a payment
   * (matched by their keyed refs), at most UNSETTLED_MAX_PER_RUN, oldest first. Empty when Juli named
   * none, or the key is not available (nothing is queued by guessing).
   */
  private async unsettledPicks(sched: ReaderSchedule, run: ReaderRun, responses: ReaderResponse[]): Promise<{ id: string; sn?: string; completedAt: number; ref?: string }[]> {
    const listed = sched.holes?.day === run.day ? sched.holes.unsettled : undefined;
    if (!listed) return [];
    const refs = new Set(Object.values(listed).flat());
    if (refs.size === 0) return [];
    let hasher: Awaited<ReturnType<NonNullable<SchedulerDeps["sink"]["orderRefHasher"]>>>;
    try {
      hasher = await this.deps.sink.orderRefHasher?.();
    } catch {
      hasher = undefined;
    }
    if (!hasher) return [];
    const known = new Set((sched.incomeQueue ?? []).map((o) => o.id));
    const found = await unsettledOrders(responses, refs, hasher, this.deps.now());
    const picks = found.filter((o) => !known.has(o.id)).slice(0, UNSETTLED_MAX_PER_RUN);
    // 0.3.38 (#278): the keyed ref stays with the queued order so a later answer that stops naming it can drop it
    if (!run.v2) return picks;
    return Promise.all(picks.map(async (o) => ({ ...o, ref: await hasher(o.sn ?? o.id) })));
  }

  /** Bookkeeping of the shop totals / order list / per-order income jobs after a finished read. */
  private shopReaderState(
    sched: ReaderSchedule,
    run: ReaderRun,
    job: PlannedJob,
    posted: Record<string, string>,
    responses: ReaderResponse[],
    shopId: string | undefined,
    complete = true,
    note = "",
    unsettled: { id: string; sn?: string; completedAt: number; ref?: string }[] = [],
  ): Partial<ReaderSchedule> {
    if (job.id === "shop_totals") {
      // Done when the confirmed post (the one Tổng quan reads) landed; the 30-day read marks the shop backfilled.
      if (posted["shop_overview:confirmed"] !== "posted") return {};
      return {
        totalsDay: run.day,
        totalsBackfilledShop: (job.days?.length ?? 0) >= SHOP_TOTALS_BACKFILL_DAYS ? shopId : sched.totalsBackfilledShop,
      };
    }
    if (job.id === "product_period") {
      // Done when the confirmed post (the one Tổng quan reads) landed.
      return posted["product_period:confirmed"] === "posted" ? { productPeriodDay: run.day } : {};
    }
    if (job.id === "orders") {
      const now = this.deps.now();
      // 0.3.29 (F4.9): orders completed since the last income read that LANDED (not since the last run): a
      // page that could not be read for days no longer loses those orders. An install that never read
      // one looks back over the whole queue window.
      const usual =
        sched.incomeReadAt ??
        (sched.incomeSince !== undefined ? now - ORDER_INCOME_QUEUE_DAYS * 86_400_000 : now - ORDER_INCOME_FIRST_RUN_DAYS * 86_400_000);
      // batch-1124-a S1 (#48): a backfill read queues its completed orders' order page again (buyer
      // vouchers), read before or not; the queue's own caps and daily maximum still apply
      const since = job.orderBackfill && job.sinceDay ? Math.min(usual, gmt7DateStart(job.sinceDay) * 1000) : usual;
      const known = new Set((sched.incomeQueue ?? []).map((o) => o.id));
      const completed = completedOrders(responses);
      const doneIds = new Set(completed.map((o) => o.id));
      const fresh = completed
        .filter((o) => o.completedAt >= since && !known.has(o.id))
        .sort((a, b) => a.completedAt - b.completedAt);
      const horizon = now - ORDER_INCOME_QUEUE_DAYS * 86_400_000;
      // 0.3.32: an order queued for its lines only asks for its income too once it has completed
      const upgraded = (sched.incomeQueue ?? []).map((o) => (o.income === false && doneIds.has(o.id) ? { ...o, income: true } : o));
      const givenUp = new Set(sched.pageFixGivenUp ?? []);
      // 7b: orders Juli lists as completed with no payment join whatever their completion day
      const freshIds = new Set([...upgraded, ...fresh].map((o) => o.id));
      const owed = unsettled.filter((o) => !freshIds.has(o.id)).map((o) => ({ ...o, income: true }));
      const withFixes = withSkuFixes([...upgraded, ...owed, ...fresh], skuLessOrders(responses).filter((o) => !givenUp.has(o.id)), now);
      // batch-1220-w3 ETL-G2 gap 8: in-transit orders, for their page's buyer block only (read once)
      const alreadyRead = new Set((sched.buyerRead ?? []).map((o) => o.id));
      const queue = withBuyerReads(withFixes, buyerVoucherOrders(responses).filter((o) => !alreadyRead.has(o.id)), now)
        .filter((o) => o.completedAt >= horizon)
        .slice(0, ORDER_INCOME_QUEUE_MAX);
      return {
        ordersDay: posted.order_lines === "posted" || responses.length > 0 ? run.day : sched.ordersDay,
        // Read back to its sinceDay: the next run starts from here (minus the overlap).
        // 0.3.20: a list with no order since sinceDay is read back to it too.
        ordersCoveredDay:
          (posted.order_lines === "posted" || note === "no_new_orders" || note === "no_orders") && complete ? run.day : sched.ordersCoveredDay,
        incomeQueue: queue,
        incomeSince: now,
      };
    }
    if (job.id === "order_income") {
      // 0.3.26: only orders whose income was read (and posted / queued to post) leave the queue; an
      // order whose own request was answered with a refusal / no final amount stays for tomorrow,
      // counted once per day, and is dropped after ORDER_INCOME_MAX_FAILED_DAYS failed days. An
      // order never requested (no order key on the page, a stop before its turn) is left unchanged.
      const sent = new Set(job.orderIds ?? []);
      // gap 8: a page that posted only its buyer block did not answer for the order's income
      const answered = new Set(
        responses
          .filter((r) => (r.endpoint === "order_income_components" || r.endpoint === "order_detail") && r.orderId && !isBuyerOnlyAnswer(r))
          .map((r) => r.orderId as string),
      );
      const landed = posted.order_income === "posted" || posted.order_income === "queued";
      const read = landed ? incomeReadIds(responses) : new Set<string>();
      // 0.3.32 (C1): the order page's SKUs re-posted the order's lines
      const linesLanded = posted.order_lines === "posted" || posted.order_lines === "queued";
      const fixedIds = new Set(
        linesLanded ? responses.filter((r) => r.endpoint === "order_detail" && r.orderId).map((r) => r.orderId as string) : [],
      );
      const givenUp = (sched.incomeQueue ?? [])
        .filter((o) => sent.has(o.id) && o.fix !== undefined && fixedIds.has(o.id) && (o.fixFailedDays ?? 0) + 1 >= PAGE_FIX_MAX_FAILS)
        .map((o) => o.id);
      // gap 8 (verifier finding 1): the buyer-only orders read now are recorded, so a later orders run
      // that still sees them in transit never queues them again (aged out with the orders window)
      const nowMs = this.deps.now();
      const buyerSent = (sched.incomeQueue ?? []).filter((o) => sent.has(o.id) && o.buyer === true && o.income === false && o.fix === undefined);
      const buyerRead = buyerSent.length > 0 ? keptBuyerReads(sched.buyerRead, buyerSent.map((o) => o.id), nowMs) : undefined;
      const incomeQueue = (sched.incomeQueue ?? []).flatMap((o) => {
        // 0.3.32: a page read that could not name the line counts once a day (the last one posts the lines without a SKU)
        if (sent.has(o.id) && o.fix !== undefined && !fixedIds.has(o.id) && o.fixFailedDay !== run.day) {
          o = { ...o, fixFailedDays: (o.fixFailedDays ?? 0) + 1, fixFailedDay: run.day };
        }
        // gap 8: an in-transit order read for its buyer block leaves after its one read, shown or not
        if (sent.has(o.id) && o.buyer === true && o.income === false && o.fix === undefined) return [];
        if (!sent.has(o.id) || !answered.has(o.id)) return [o];
        const linesDone = o.fix === undefined || fixedIds.has(o.id);
        const incomeDone = o.income === false || read.has(o.id);
        if (linesDone && incomeDone) return [];
        if (linesDone) o = { ...o, fix: undefined };
        if (read.has(o.id)) return [{ ...o, income: false }];
        if (o.failedDay === run.day) return [o];
        const failedDays = (o.failedDays ?? 0) + 1;
        return failedDays >= ORDER_INCOME_MAX_FAILED_DAYS ? [] : [{ ...o, failedDays, failedDay: run.day }];
      });
      return {
        incomeDay: run.day,
        incomeQueue,
        ...(read.size > 0 ? { incomeReadAt: this.deps.now() } : {}),
        ...(buyerRead ? { buyerRead } : {}),
        ...(givenUp.length > 0 ? { pageFixGivenUp: [...(sched.pageFixGivenUp ?? []), ...givenUp].slice(-ORDER_INCOME_QUEUE_MAX) } : {}),
      };
    }
    if (job.id === "affiliate" && job.history && shopId) {
      // The history is done once every window posted (or Shopee answered it empty); a failed
      // window keeps it planned for tomorrow's run.
      const lines = Object.entries(posted).filter(([key]) => key.startsWith("affiliate_order_lines"));
      const ok = lines.length > 0 && lines.every(([, outcome]) => outcome === "posted" || outcome === "empty");
      return ok ? { affiliateHistoryShop: shopId } : {};
    }
    return {};
  }

  /** The seller (or an extension page) closed the scheduler's tab: move on, do not block. */
  onTabRemoved(tabId: number): Promise<void> {
    return this.exclusive(async () => {
      const { sched } = await this.load();
      if (sched.run?.current?.tabId === tabId) await this.tabLost(sched, sched.run);
    });
  }

  /**
   * The pages today's run left blocked by a login / password wall (0.3.25): the outcome heads are
   * "blocked:login", "blocked:password_recheck" (this page only) and "blocked_login" (the page
   * that stopped the run; the password dialog never stops a run).
   */
  private blockedPages(sched: ReaderSchedule, today: string): ReaderId[] {
    if (sched.lastRun?.day !== today) return [];
    return Object.entries(sched.lastRun.outcomes)
      // 0.3.55: the wall can come after a timeout ("timeout|blocked:password_recheck"): any "|" part counts, not only the head
      .filter(([, outcome]) => String(outcome).split("|").some((part) => /^(blocked[:_]login|blocked:password_recheck)/.test(part)))
      .map(([id]) => id as ReaderId);
  }

  /**
   * A block has cleared (a data call proved the session, or the seller pressed "Đồng bộ"): arm ONE
   * re-read of today's blocked pages a few minutes from now (0.3.25). Not while a run is going, not
   * when one is armed already, and at most READER_REREAD_MAX_PER_DAY starts a day.
   */
  private async armReread(sched: ReaderSchedule, section?: string): Promise<void> {
    const today = gmt7Date(Math.floor(this.deps.now() / 1000));
    const pages = this.blockedPages(sched, today);
    if (sched.run) {
      // 0.3.29 (F4.3): a run is going: its end arms the re-read (before, the clear was simply lost)
      if (sched.rereadAfterRun?.day !== today) await this.save({ ...sched, rereadAfterRun: { day: today, ...(section ? { section } : {}) } });
      return;
    }
    if (pages.length === 0 || sched.reread?.day === today) return;
    if (sched.rereadCount?.day === today && sched.rereadCount.n >= READER_REREAD_MAX_PER_DAY) return;
    await this.save({ ...sched, reread: { day: today, pages, ...(section ? { section } : {}) }, kick: { reason: "reread", at: this.iso() } });
    await this.deps.alarms.create(READER_KICK_ALARM, { delayInMinutes: READER_REREAD_DELAY_MINUTES });
  }

  /**
   * A data call succeeded in a Seller Centre tab: a login block is over (retry today), and the
   * pages today's walls blocked are read again, only those, when the call was on /datacenter
   * (Phân tích bán hàng: its password dialog is confirmed). `section` is that tab's section.
   */
  sessionSeen(section?: string): Promise<void> {
    return this.exclusive(async () => {
      // 0.3.55: a data call proves the session: a spender stopped for no-response today may send its probe again
      const lifted = await liftOnSession(this.deps.storage, gmt7Date(Math.floor(this.deps.now() / 1000)));
      if (lifted.length > 0 && !(await this.load()).sched.run) await this.setKick("session_back", READER_KICK_DELAY_MINUTES);
      let { sched } = await this.load();
      // 0.3.28 (F5.3): a data call never lifts nor works around a traffic-check pause
      if (firm(sched.blocked?.reason) && sched.blocked!.until > this.deps.now()) return;
      // 0.3.29 (F4.3): a password_recheck stop (a fill page asked for it) is lifted by a data call too
      const lifts = sched.blocked?.reason === "login" || sched.blocked?.reason === "password_recheck";
      if (lifts) {
        const wasRunWide = sched.lastRun?.blocked === "login" || sched.lastRun?.blocked === "password_recheck";
        sched = { ...sched, blocked: undefined, lastRunDay: wasRunWide ? undefined : sched.lastRunDay };
        await this.save(sched);
      }
      if (lifts || section === "datacenter") await this.armReread(sched, section);
    });
  }

  /** The seller pressed "Đồng bộ": lift a block (they may have solved the CAPTCHA) and retry today. */
  clearBlock(): Promise<void> {
    return this.exclusive(async () => {
      let { sched } = await this.load();
      // A rate-limit stop is Shopee asking us to slow down, a traffic check asks us to stop (0.3.28):
      // neither "Đồng bộ" nor "Đối chiếu ngay" lifts them before their `until`.
      if (firm(sched.blocked?.reason) && sched.blocked!.until > this.deps.now()) return;
      if (sched.blocked) {
        sched = { ...sched, blocked: undefined, lastRunDay: sched.lastRun?.blocked ? undefined : sched.lastRunDay };
        await this.save(sched);
      }
      await this.armReread(sched);
    });
  }
}


/** 0.3.32: one order page job (the order the page opens is its only order). */
export function orderPageJob(job: PlannedJob, o: IncomeQueued): PlannedJob {
  return {
    ...job,
    orderIds: [o.id],
    orderSns: [o.sn ?? ""],
    incomeFor: [o.income !== false],
    fixBodies: [o.fix ?? null],
    ...(o.fix !== undefined ? { fixLast: [(o.fixFailedDays ?? 0) + 1 >= PAGE_FIX_MAX_FAILS] } : {}),
    ...(o.buyer === true && o.income === false ? { buyerFor: [true] } : {}),
  };
}

/**
 * batch-1220-w3 ETL-G2 gap 8: in-transit orders join the queue for their page's buyer block only
 * (`income: false, buyer: true`), at most BUYER_VOUCHER_MAX_PER_RUN a run, never one already queued.
 */
export function withBuyerReads(queue: IncomeQueued[], picks: { id: string; sn?: string }[], now: number): IncomeQueued[] {
  const known = new Set(queue.map((o) => o.id));
  const fresh = picks.filter((o) => !known.has(o.id)).slice(0, BUYER_VOUCHER_MAX_PER_RUN);
  return [...queue, ...fresh.map((o) => ({ id: o.id, ...(o.sn ? { sn: o.sn } : {}), completedAt: now, income: false, buyer: true }))];
}

/** gap 8 (verifier finding 1): the buyer-read record plus `ids`, read at `now`: aged out after ORDER_INCOME_QUEUE_DAYS, capped (newest last). */
export function keptBuyerReads(record: { id: string; at: number }[] | undefined, ids: string[], now: number): { id: string; at: number }[] {
  const horizon = now - ORDER_INCOME_QUEUE_DAYS * 86_400_000;
  const fresh = new Set(ids);
  const kept = (record ?? []).filter((o) => o.at >= horizon && !fresh.has(o.id));
  return [...kept, ...ids.map((id) => ({ id, at: now }))].slice(-ORDER_INCOME_QUEUE_MAX);
}

/** gap 8: a day's order pages: every income / SKU order first, then the buyer-only ones, in queue order. */
export function incomePicks(queue: IncomeQueued[], max: number): IncomeQueued[] {
  const buyerOnly = (o: IncomeQueued) => o.buyer === true && o.income === false && o.fix === undefined;
  return [...queue.filter((o) => !buyerOnly(o)), ...queue.filter(buyerOnly)].slice(0, max);
}

/**
 * 0.3.32 (C1): orders with a line that named no SKU join the order page queue with their trimmed
 * answer (`fix`); an order already queued for its income gets the answer added, a new one is read
 * for its lines only (`income: false`) until it completes.
 */
export function withSkuFixes(queue: IncomeQueued[], skuLess: { id: string; sn?: string; body: unknown }[], now: number): IncomeQueued[] {
  const out = queue.map((o) => ({ ...o }));
  for (const s of skuLess) {
    const known = out.find((o) => o.id === s.id);
    if (known) known.fix = s.body;
    else out.push({ id: s.id, ...(s.sn ? { sn: s.sn } : {}), completedAt: now, income: false, fix: s.body });
  }
  return out;
}


/** The minute of the GMT+7 day (0..1439). */
export function gmt7Minute(nowMs: number): number {
  return Math.floor(nowMs / 60_000 + 7 * 60) % 1440;
}


// -- one outcome per reader in a run (0.3.32, batch-1123-a C2) -----------------------------------
// A run can open one reader more than once (today's ads days, then the ads history; one order page
// per order). Its report keys outcomes by reader, so each job's outcome is MERGED into the reader's:
// the worst status first (error > blocked > empty > ok, the backend's reader_status), then every
// other job's outcome after "|", so no reason is lost. The backend reads the status from the head.

const OUTCOME_EMPTY = new Set(["no_orders", "no_new_orders", "no_items", "no_campaigns", "no_group_campaigns"]);
const POST_REFUSED = new Set(["rejected", "drift", "refused", "unpaired", "stopped"]);
const POST_ACCEPTED = new Set(["posted", "queued"]);
const POST_NOTHING = new Set(["empty", "ignored"]);
/** The backend's report field cap (`_MAX_OUTCOME_LEN`). */
const OUTCOME_MAX = 160;

/** 3 error, 2 blocked, 1 empty, 0 ok: the status of an outcome's head (what precedes the first "|"). */
export function outcomeRank(outcome: string): number {
  const head = outcome.split("|")[0]?.trim() ?? "";
  if (head.startsWith("blocked:") || head === "waiting_budget" || head === "waiting_lane") return 2;
  if (OUTCOME_EMPTY.has(head)) return 1;
  if (head === "fresh" || head === "skipped") return 0;
  if (head === "done" || head.startsWith("done:")) {
    const results = head
      .slice(5)
      .split(",")
      .map((pair) => pair.split("=")[1] ?? "")
      .filter((v) => v && v !== "held");
    // 0.3.34 (C-H1): a refusal carries its reason ("rejected:period_too_long"): ranked by its head
    if (results.some((v) => POST_REFUSED.has(v.split(":", 1)[0] ?? v))) return 3;
    if (results.some((v) => POST_ACCEPTED.has(v))) return 0;
    return results.length > 0 && results.every((v) => POST_NOTHING.has(v)) ? 1 : 0;
  }
  return 3;
}

/** `previous` (the reader's outcome so far in this run) merged with one more job's `next`. */
export function mergeOutcome(previous: string | undefined, next: string): string {
  if (previous === undefined || previous === "" || previous === next) return next;
  if (previous.split("|").includes(next)) return previous;
  const merged = outcomeRank(next) > outcomeRank(previous) ? `${next}|${previous}` : `${previous}|${next}`;
  return merged.slice(0, OUTCOME_MAX);
}

/** A page read again in the same run after its section answered (F4.3): its new outcome replaces the block it re-reads. */
const CLEARED_BLOCK = /^blocked:(login|password_recheck)/;

function withOutcome(outcomes: Record<string, string>, reader: string, next: string, retry = false): Record<string, string> {
  const previous = retry
    ? (outcomes[reader] ?? "").split("|").filter((part) => part && !CLEARED_BLOCK.test(part)).join("|") || undefined
    : outcomes[reader];
  return { ...outcomes, [reader]: mergeOutcome(previous, next) };
}
