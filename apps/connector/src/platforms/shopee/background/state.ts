// What the extension keeps in chrome.storage.local: the ingest token (never a
// Juli password or session), per-dataset stops after drift, the last sync, and a
// small retry queue of posts that failed on the network.

import { FILL_REQUEST_RESERVE, type Dataset, type ReaderId } from "../config";
import { saveState as saveCoreState, sharedRequestsLeft, type FillJobsState, type RequestBudget, type Storage } from "../../../core/state";

// The platform-free half (storage, the shared daily request budget, fill-job bookkeeping) is core's.
export {
  addRequests,
  backfillRequestsLeft,
  type FillJobsState,
  holeRereadHold,
  noteOthersUsed,
  refundRequests,
  type RequestBudget,
  requestsLeft,
  spenderRequestsLeft,
  sharedRequestsLeft,
  type Storage,
} from "../../../core/state";

export function saveState(storage: Storage, patch: Partial<State>): Promise<void> {
  return saveCoreState(storage, patch);
}
import type { IngestBody, TokenInfo } from "../../../core/ingest/client";

export interface Stop {
  version: string;
  at: string;
  unexpected: string[];
  missing: string[];
}

/**
 * A completed order waiting for its income read. 0.3.26: an order whose income answer failed
 * (refused, not 2xx, no final amount yet) stays queued; `failedDays` counts the days it failed
 * (`failedDay` the last one), and it is dropped after ORDER_INCOME_MAX_FAILED_DAYS.
 */
export interface IncomeQueued {
  id: string;
  sn?: string;
  completedAt: number;
  failedDays?: number;
  failedDay?: string;
  /** 0.3.32: false = the order is not completed: its page is read only for its lines (no income yet). */
  income?: boolean;
  /** 0.3.32 (C1): the order's trimmed get_one_order answer when a line named no SKU (no buyer data). */
  fix?: unknown;
  /** 0.3.32: page reads that could not name the line (one a day); at PAGE_FIX_MAX_FAILS its lines are posted without a SKU. */
  fixFailedDays?: number;
  fixFailedDay?: string;
  /** 0.3.38 (#278): the keyed ref of an order queued ONLY because Juli named it; it leaves the queue on the first daily answer that does not name it. */
  ref?: string;
  /** batch-1220-w3 ETL-G2 gap 8: an in-transit order queued for its page's buyer block only (read once). */
  buyer?: boolean;
}

/** 0.3.38 (contract 8): the request lane a job is charged to. */
export type Lane = "fresh" | "catchup" | "history" | "stock" | "second";

export interface Queued {
  dataset: Dataset;
  body: IngestBody;
  attempts: number;
}

export type BackfillStopReason =
  /** Seller Centre refused the session (logged out): resumes once the page loads data again. */
  | "session"
  /** Seller Centre answered code 10006 (invalid param) for a day: format drift; a new version retries. */
  | "invalid_param"
  /** Another Seller Centre error code, or repeated 5xx / network failures: a new version retries. */
  | "shopee_error"
  /** Juli refused the shop (403 consent_required): resumes when the seller retries or pairs again. */
  | "consent_required"
  /** Juli no longer accepts the token: resumes after pairing again. */
  | "unpaired";

/** The one-time backfill of the last 30 finished days (per shop). */
export interface Backfill {
  shopId: string;
  createdAt: string;
  /** The planned GMT+7 days, newest first; fixed when the backfill starts. */
  days: string[];
  /** Days whose every dataset was accepted (or had nothing to send): never fetched again. */
  done: string[];
  /** Datasets already accepted for a day not yet done (a partial day re-fetches only the rest). */
  accepted: Record<string, Dataset[]>;
  /** Transient failures per day. */
  attempts: Record<string, number>;
  status: "running" | "done" | "stopped";
  stop?: {
    reason: BackfillStopReason;
    at: string;
    version: string;
    day?: string;
    dataset?: Dataset;
    code?: string;
  };
  /** The tab had not loaded a Seller Centre data page yet: wait for the page's next data call. */
  needsDataPage?: boolean;
  /** After a transient failure: no day is sent before this time (ms since epoch). */
  notBefore?: number;
  /** The day sent to a tab and not answered yet (ms since epoch). */
  inFlight?: { day: string; at: number };
}

/**
 * One page the scheduler opens: its reader, and (ads, item_traffic) the finished days to read
 * there; item_traffic also carries the item ids to read (filled in when its turn comes).
 */
export interface PlannedJob {
  id: ReaderId;
  days?: string[];
  itemIds?: string[];
  /** batch 8 (0.3.40): traffic: the Flash Sale slots already read settled (filled in at its turn). */
  flashRead?: string[];
  /** batch 8 (G8): traffic: false = this job skips the Flash Sale pass (another traffic job of the run did it). */
  flash?: boolean;
  /** ads_detail: the ongoing campaigns to read (filled in when its turn comes) and their kind. */
  campaignIds?: string[];
  campaignKinds?: string[];
  /** ads_products: the group campaigns' titles (parallel to `campaignIds`). */
  campaignNames?: string[];
  /** order_income: the completed orders to read (raw ids stay in this browser; filled in at its turn). */
  orderIds?: string[];
  orderSns?: string[];
  /** order_income (0.3.32): per order, whether its income is read, and its stored answer to put SKUs on. */
  incomeFor?: boolean[];
  fixBodies?: (unknown | null)[];
  fixLast?: boolean[];
  /** affiliate: older purchase windows to read once (0.3.17). */
  history?: { start: string; end: string }[];
  /** orders (0.3.19): read back to orders placed on this GMT+7 day (catch-up by date). */
  sinceDay?: string;
  /** orders (batch-1124-a S1): `sinceDay` reaches back into the server's order_lines_backfill days. */
  orderBackfill?: boolean;
  /** ads (0.3.19): older days of the once-per-shop ads history, newest first, after `days`. */
  historyDays?: string[];
  /** 0.3.32: a page read again in this run after its section answered (F4.3); its outcome replaces the block. */
  retry?: boolean;
  /** 0.3.38: the lane the job is charged to (default fresh). */
  lane?: Lane;
}

/** One scheduled run: the pages in order, one open tab at a time (persisted: the worker may restart). */
export interface ReaderRun {
  /** The GMT+7 day the run belongs to (one run per day). */
  day: string;
  /** "stock" (0.3.19): the 06:30 product-list-only run; absent = the daily run. */
  kind?: "stock";
  startedAt: number;
  jobs: PlannedJob[];
  index: number;
  /** batch 8 (G8): a traffic job of this run already got the Flash Sale pass (one pass per run). */
  flashPass?: boolean;
  current?: {
    tabId: number;
    openedAt: number;
    sentAt?: number;
    reopened?: boolean;
    /** R0-password-modal-wait (Q169): the page is waiting on the seller (password re-check modal) since `at`. */
    waiting?: { reason: "password_modal"; at: number };
    /** F2: the time already spent waiting on the modal (added to the page's timeout once it closed). */
    waitedMs?: number;
  };
  /** No page is opened before this time (ms since epoch): the gap between pages. */
  nextAt?: number;
  /** 0.3.39 (D379): per job index, the tab opens that failed so far in this run (OPEN_RETRY_DELAYS_MS). */
  openTries?: Record<number, number>;
  /** Per page id: how it ended. */
  outcomes: Record<string, string>;
  /** 0.3.22: Seller Centre sections ("portal", "datacenter") with a page read in this run. */
  live?: string[];
  /** 0.3.25: "reread" for a run started after a block cleared (reported to Juli as that trigger). */
  trigger?: string;
  /** 0.3.22: per section, the login / CAPTCHA walls since its last read (two block its other pages). */
  walls?: Record<string, { count: number; reason: ReaderBlockReason }>;
  /** 0.3.29 (F4.2): per dataset, the hole days this run read (accepted by Juli). */
  catchupRead?: Record<string, string[]>;
  /** 0.3.29 (F4.3): pages already queued a second time in this run after their section answered. */
  retried?: ReaderId[];
  /** 0.3.29 (F4.6): the affiliate programme showed data in this run (an empty period after that is an error). */
  affiliateData?: boolean;
  /** 0.3.38: the read-days answer of this run had contract >= 2 (v2 tick fields are sent only then). */
  v2?: boolean;
  /** 0.3.38: which pass this run is (the tick's `pass`). */
  pass?: "main" | "second" | "evening" | "reread" | "manual" | "readback" | "stock";
  /** 0.3.38: requests this run charged, per lane and per reader (`budget.lanes`, `req_<reader>`). */
  laneSpent?: Partial<Record<Lane, number>>;
  /** 0.3.55: what the CURRENT job charged for its page loads (and the ads estimate): given back when the job never answered. */
  loadCharged?: number;
  reqs?: Record<string, number>;
  /** 0.3.38: the part of `reqs` spent in the fresh lane (what the reader's fresh cap counts). */
  freshReqs?: Record<string, number>;
  /** 0.3.38 (#278): one entry per named order whose page was opened. */
  unpaidTries?: { ref: string; result: "paid" | "not_final" | "not_read" }[];
  /** 0.3.38 (contract 7): days Shopee cannot answer, reported by the readers (`empty_past_30`), for the v2 tick (max 200). */
  unavailable?: { dataset: string; day: string; reason: string }[];
  /** 0.3.38: a later start of today's main pass that continues it: its outcomes merge into the day's. */
  resume?: boolean;
}

/** `rate_limit`: HTTP 429 / 403 or Shopee wording for "too many requests" (P97). */
/** 0.3.28 (contract R): "traffic_check" = Shopee's anti-bot page (/verify/traffic…): readers, fills and read-backs pause 6 h. */
export type ReaderBlockReason = "captcha" | "login" | "password_recheck" | "rate_limit" | "traffic_check";

/** One scheduler tick that started from rest: what woke it and how it ended (a skip reason or a start). */
export interface TickRecord {
  at: string;
  trigger: string;
  result: string;
}

/** The ads history of one shop: the planned days (fixed at its start), the days read, how it ended. */
export interface AdsHistory {
  shopId: string;
  createdAt: string;
  /** GMT+7 days, newest first. */
  days: string[];
  done: string[];
  status: "running" | "done";
  /** The oldest day read so far. */
  earliest?: string;
  /** Shopee refused this day (the end of what it keeps): older days are not asked for. */
  limit?: { day: string; code: string; at: string };
}

/** The tab-opening schedule's bookkeeping. */
export interface ReaderSchedule {
  /** 0.3.55: when a run in progress last told Juli about a finished job (throttled). */
  progressAt?: { day: string; at: number };
  /** 0.3.19: the last tick from rest and the last few (every skip reason is kept, newest last). */
  lastTick?: TickRecord;
  tickLog?: TickRecord[];
  /** Why the pending one-off start alarm was set (pair / boot / retry). */
  kick?: { reason: string; at: string };
  /** What was last told to Juli (one report per distinct result per day). */
  tickReported?: { day: string; key: string };
  /** Shop traffic days (traffic_overview confirmed) posted by the traffic reader (last 14). */
  trafficOverviewDone?: string[];
  /** Orders: the GMT+7 day of the last run that read back to its `sinceDay` (complete). */
  ordersCoveredDay?: string;
  /** When the product list (with stock) last posted its item_snapshot (ms). */
  productsAt?: number;
  /** The once-per-shop 90-day ads history (0.3.19), kept beside the 30-day mydata backfill. */
  adsHistory?: AdsHistory;
  /** The 06:30 stock run: its GMT+7 day, attempts that day, and the last outcome. */
  stock?: { day: string; attempts: number; at?: string; outcome?: string };
  /** 0.3.56 (t2 round 3): the GMT+7 day a start ended before the lease / role step (blocked, fill_busy, session_dead). */
  lastOutcomeDay?: string;
  lastRunDay?: string;
  lastRun?: { day: string; at: string; outcomes: Record<string, string>; blocked?: ReaderBlockReason };
  run?: ReaderRun;
  /** 0.3.25: pages blocked today by a login / password wall, to read again once the block clears (once per clear). */
  reread?: { day: string; pages: ReaderId[]; /** 0.3.29: the section a data call proved alive. */ section?: string };
  /** 0.3.29 (F4.3): a data call proved a section while a run was going: re-read its blocked pages when the run ends. */
  rereadAfterRun?: { day: string; section?: string };
  /** 0.3.38: the day's read-days answer had `contract >= 2`, so v2 tick fields may be sent. */
  contractDay?: string;
  /** 0.3.38 (contract 2.4): the last role the backend gave (the stock run is skipped while standby). */
  role?: { day: string; role: "primary" | "standby" | "acting_primary"; takeoverAt?: number };
  /** 0.3.38 (contract 9): when today's main pass may start (06:35 GMT+7 plus jitter), ms. */
  mainAt?: { day: string; at: number };
  /** 0.3.38 (contract 9): today's second pass (13:35 GMT+7): armed once the main pass ended, done after it ran. */
  second?: { day: string; at: number; done?: boolean };
  /** 0.3.42 (R2-2): today's evening pass (20:35 GMT+7 + jitter): catch-up and history; armed once the second pass ended. */
  evening?: { day: string; at: number; done?: boolean };
  /**
   * 0.3.42 (R2-4, D417): the shop's read lease as the read-days answer last named it: `skip` = another computer reads
   * the shop today (no reader request here; fills still run) until `until` (ms), when this one asks again.
   */
  lease?: { day: string; skip: boolean; until?: number };
  /** 0.3.38 (contract 8): requests per lane / reader charged today by runs that ended. */
  lanes?: { day: string; byLane: Partial<Record<Lane, number>>; byReader: Record<string, number>; freshByReader?: Record<string, number> };
  /** 0.3.38: retry kicks armed today after an expired run (bounded per day). */
  expiredKicks?: { day: string; n: number };
  /** 0.3.38 (contract 3.1): days accepted complete today per dataset; dropped from any later answer the same day. */
  readToday?: { day: string; datasets: Record<string, string[]> };
  /** R0-shope-overview (0.3.44): a manual "Đồng bộ" that met a busy backfill / fill tab / running run: kept (it survives a worker restart) and run after it, once, the same day. */
  manualPending?: { day: string; at: string };
  /** R0.N5: dataset -> days posted before they settled (A4); read again once settled. Local, trimmed. */
  earlyReads?: Record<string, string[]>;
  /** 0.3.38 (contract 8): requests one catch-up day of a reader last cost. */
  dayCost?: Partial<Record<ReaderId, number>>;
  /** 0.3.29 (F4.2, contract C2): the backend's hole list of today (days missing per dataset). */
  holes?: { day: string; datasets: Record<string, string[]>; /** 7b: day -> refs of orders completed with no payment read. */ unsettled?: Record<string, string[]> };
  /** 0.3.29 (F4.4): the items with product views in the last product-table read (most viewed first): item traffic reads these. */
  viewedItems?: { day: string; ids: string[] };
  /** 0.3.29 (F4.9): when a per-order income read last landed (ms): orders completed since then are queued. */
  incomeReadAt?: number;
  /** 0.3.25: re-read starts today (capped, so a dialog that keeps coming back cannot loop). */
  rereadCount?: { day: string; n: number };
  /**
   * 0.3.54 (D706 (5)): soft no-post tries today per "<dataset>:<day>" (a key-metrics answer with GMV but no day points);
   * at SHOP_TOTALS_SOFT_DRIFT_TRIES_PER_DAY that hole day is not asked again until tomorrow.
   */
  softTries?: { day: string; counts: Record<string, number> };
  /** 0.3.31: failed reader runs today (outcome not "done"); at READER_FAIL_ATTEMPTS_PER_DAY the page waits until tomorrow. */
  readerFails?: { day: string; counts: Partial<Record<ReaderId, number>> };
  /** 0.3.27 (contract C): pages a read-back job asked for, read in a run of their own as soon as possible. */
  readback?: { pages: ReaderId[]; at: string; /** 0.3.32: not before this time (ms): Phân tích Nội dung after 13:30. */ notBefore?: number };
  /** 0.3.27: when each page last finished "done" (ms), for the read-back's captured. */
  readAt?: Partial<Record<ReaderId, number>>;
  /** batch 8 (0.3.40, A7): Flash Sale slot ids whose product ranking was read settled (newest last). */
  flashRead?: string[];
  /** batch 8 (0.3.40): the last stall the scheduler healed: the newest read it saw (ms), the GMT+7 day it acted, and whether a run has read since. */
  stall?: { since: number; day: string; at: string; recovered?: boolean };
  /** batch 8 (G6): the current unbroken heartbeat chain (ms): its first and its latest beat. */
  beats?: { first: number; last: number };
  /** A CAPTCHA / login wall stopped the readers: nothing is opened before `until` (ms since epoch). */
  blocked?: { at: string; reason: ReaderBlockReason; page: ReaderId; until: number };
  /** Legacy (≤ 0.3.5): days marked read whether or not their upload landed. No longer read. */
  adsDone: string[];
  /** Ads days whose upload Juli accepted (trimmed to the last 14): a missed, empty or failed day
   * stays in the plan until it posts. Replaces `adsDone`, which also counted failed days. */
  adsPosted?: string[];
  /** Item-traffic days read for every item (trimmed to the last 14). */
  trafficDone?: string[];
  /** Active, visible item ids of the shop, from the last product-list read. */
  itemIds?: string[];
  /** The GMT+7 day the campaign settings were last posted (Connector 0.3.11). */
  adsSettingsDay?: string;
  /** Ongoing / scheduled product campaigns from that list read: the ads_detail work list. */
  adsCampaigns?: { id: string; kind: string; name?: string }[];
  /** R0.N4: the running / paused DVHT Shop+ campaigns from that list read: the ads_keywords work list. */
  adsShopCampaigns?: { id: string; name?: string }[];
  /** Shop totals (0.3.11): the GMT+7 day they last posted, and the shop whose 30-day backfill is done. */
  totalsDay?: string;
  totalsBackfilledShop?: string;
  /** Product table (0.3.12): the day it was last read and posted. */
  productPeriodDay?: string;
  /** Order lines (0.3.11): the day the list was last read and posted. */
  ordersDay?: string;
  /**
   * Per-order income (0.3.11): completed orders waiting for their income read, oldest first. The raw
   * order ids stay in this browser (chrome.storage.local) -- only hashed refs are ever posted.
   */
  incomeQueue?: IncomeQueued[];
  /** 0.3.32: orders whose SKU-less lines were posted without a SKU: never queued for their lines again (newest last, capped). */
  pageFixGivenUp?: string[];
  /**
   * batch-1220-w3 ETL-G2 gap 8 (verifier finding 1): in-transit orders already given their one
   * buyer-block read, with when (ms): never queued for it again; aged out with the orders window
   * (ORDER_INCOME_QUEUE_DAYS) and capped at ORDER_INCOME_QUEUE_MAX (newest last).
   */
  buyerRead?: { id: string; at: number }[];
  /** Orders completing before this time (ms) were queued already: only later ones are added. */
  incomeSince?: number;
  incomeDay?: string;
  /** The shop whose 6-month affiliate conversion history was posted (0.3.17): read once per shop. */
  affiliateHistoryShop?: string;
}

/** The market search run's bookkeeping (P92 B-10), kept apart from the Seller Centre readers'. */
export interface MarketSchedule {
  lastRunDay?: string;
  lastRun?: { day: string; at: string; outcomes: Record<string, string>; blocked?: ReaderBlockReason };
  run?: MarketRun;
  blocked?: { at: string; reason: ReaderBlockReason; until: number };
  /** keyword -> the GMT+7 day it was last read and accepted (trimmed). */
  lastRead: Record<string, string>;
  /** 0.3.56: keyword -> the Connector version that made that read (absent = an older Connector: it holds nothing back). */
  lastReadBy?: Record<string, string>;
  /** 0.3.56 (row iv): search tabs opened on this GMT+7 day, against MARKET_DAILY_CAP. */
  tabs?: { day: string; count: number };
  /** 0.3.56 (row ii): the skip results already told to Juli on this GMT+7 day (once per day each). */
  skipReported?: { day: string; keys: string[] };
  /** 0.3.56: a failed plan or a server last_collected_error: the catch-up asks again after this time (ms). */
  retryAt?: number;
  /** 0.3.56 (item 8): set by the FIRST pairing of a shop on this computer; the first tick after it reads nothing and closes the day. */
  pairedAt?: number;
  /** 0.3.56 (F5): the shops paired on this computer (a re-pair of one of them does not skip the day's run). */
  shops?: string[];
}

export interface MarketRun {
  day: string;
  startedAt: number;
  keywords: string[];
  index: number;
  current?: { tabId: number; openedAt: number };
  nextAt?: number;
  outcomes: Record<string, string>;
  /** What the run read and saved so far, for its report (absent in a run an older version began). */
  tally?: MarketTally;
  /** 0.3.56: per plan index (never the keyword): `cards/tagged/total_ads_count` (-1 = the answer had none). */
  ads?: Record<string, string>;
}

/** Counts only: keywords whose answer was read, their cards, cards Juli accepted, cards queued. */
export interface MarketTally {
  read: number;
  cards: number;
  saved: number;
  queued: number;
}

export interface State {
  token?: TokenInfo;
  stopped: Partial<Record<Dataset, Stop>>;
  lastSync?: { day: string; at: string; status: string };
  lastPosts: Partial<Record<Dataset, { at: string; rows: number; duplicate: boolean }>>;
  pendingSync?: boolean;
  queue: Queued[];
  lastError?: { at: string; code: string };
  backfill?: Backfill;
  /** Juli answered 403 consent_required: nothing is sent until the seller retries or pairs again. */
  consentBlocked?: { at: string };
  readers?: ReaderSchedule;
  market?: MarketSchedule;
  /** Requests sent to Seller Centre today (GMT+7), all readers + sync + backfill together. */
  budget?: RequestBudget;
  /** Fill jobs (P97 D85.6): the page being worked on and the poll bookkeeping. */
  fill?: FillJobsState;
  /** 0.3.55: the VN day the hole-day re-read ran (its reserve is released). */
  holeReread?: { day: string };
  /** 0.3.56 (t2 F2): no daily-sync catch-up before this time (ms), after a sync that sent nothing. */
  syncRetryAt?: number;
}


/**
 * 0.3.42 (R2-4, D417): another computer holds the shop's reads on `day` (the read-days answer's `skip_reads`, kept by
 * the scheduler), and its silence deadline `until` has not passed. The daily sync and the backfill send nothing then.
 */
export function readsSkipped(state: { readers?: Pick<ReaderSchedule, "lease"> }, day: string, nowMs: number): boolean {
  const lease = state.readers?.lease;
  if (lease?.day !== day || !lease.skip) return false;
  return lease.until === undefined || nowMs < lease.until;
}

/** What today's readers may still spend: while a backfill runs, its share is left alone. */
export function readerRequestsLeft(state: Pick<State, "budget">, day: string): number {
  // 0.3.38 (contract 8): the dead backfill share is gone; only the fill reserve is kept back.
  // 0.3.42 (D417): of the shop's one budget: the requests the shop's other computers reported today count too
  return Math.max(0, sharedRequestsLeft(state, day) - FILL_REQUEST_RESERVE);
}

export const MAX_QUEUE = 20;

export async function loadState(storage: Storage): Promise<State> {
  const raw = (await storage.get([
    "token",
    "stopped",
    "lastSync",
    "lastPosts",
    "pendingSync",
    "queue",
    "lastError",
    "backfill",
    "consentBlocked",
    "readers",
    "market",
    "budget",
    "fill",
    "holeReread",
    "syncRetryAt",
  ])) as Partial<State>;
  return {
    token: raw.token,
    stopped: raw.stopped ?? {},
    lastSync: raw.lastSync,
    lastPosts: raw.lastPosts ?? {},
    pendingSync: raw.pendingSync,
    queue: raw.queue ?? [],
    lastError: raw.lastError,
    backfill: raw.backfill,
    consentBlocked: raw.consentBlocked,
    readers: raw.readers,
    market: raw.market,
    budget: raw.budget,
    fill: raw.fill,
    holeReread: raw.holeReread,
    syncRetryAt: raw.syncRetryAt,
  };
}

/** Datasets stopped for THIS extension version (a new version tries again). */
export function stoppedFor(state: State, version: string): Set<Dataset> {
  return new Set(
    (Object.entries(state.stopped) as [Dataset, Stop | undefined][])
      .filter(([, stop]) => stop?.version === version)
      .map(([dataset]) => dataset),
  );
}

export function enqueue(queue: Queued[], item: Queued): Queued[] {
  return [...queue, item].slice(-MAX_QUEUE);
}
