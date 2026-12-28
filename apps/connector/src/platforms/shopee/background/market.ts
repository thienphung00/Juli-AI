// The market search schedule (P92 B-10): once a day the Connector asks Juli which of the shop's
// product keywords are due (weekly per keyword), opens the PUBLIC Shopee search page for each in a
// background tab, one at a time, lets the page make its own search call, keeps its answer
// (page 1), posts it and closes the tab. No login, never clicks, the paired shop only. It stops, and
// records `blocked`, on a CAPTCHA / verification / login page or an anti-fraud answer. Every run
// that ends tells Juli what it read and saved (`outcomes.market_search` of the Connector tick).
//
// Same shape as ReaderScheduler: a state machine in chrome.storage.local advanced by events
// (alarm, tab ready, page answer, tab closed); Chrome is injected so it is unit-tested with fakes.

import {
  marketActive,
  MARKET_DAILY_CAP,
  MARKET_FIXED_CAPTURE_VERSION,
  MARKET_JOB_TIMEOUT_MS,
  MARKET_OTHER_COMPUTER_MS,
  MARKET_MAX_KEYWORDS_PER_RUN,
  MARKET_ORIGIN,
  MARKET_PAGE_PATH,
  MARKET_RETRY_MINUTES,
  MARKET_START_MINUTE_GMT7,
  READER_BLOCK_CAPTCHA_MS,
  READER_BLOCK_LOGIN_MS,
  READER_LOAD_GRACE_MS,
  READER_PAGE_GAP_JITTER_MS,
  READER_PAGE_GAP_MS,
  READER_WATCHDOG_ALARM_MINUTES,
} from "../config";
import { classifyAnswer, marketAdMismatch, marketAdStats, marketBlockedPath, marketCardCount, type MarketPlan, pickKeywords, sameKeyword, searchPageUrl } from "../market";
import { isBelow } from "../../../core/min-version";
import { gmt7Date, gmt7DateStart } from "../../../core/time";
import { loadState, type MarketRun, type MarketSchedule, type MarketTally, type ReaderBlockReason, readsSkipped, saveState, type State, stoppedFor } from "./state";
import type { CaptureOutcome } from "./connector";
import type { SchedulerAlarms, SchedulerTabs, TickReport } from "./scheduler";

export const MARKET_RUN_ALARM = "juli-market-run";
export const MARKET_WATCHDOG_ALARM = "juli-market-watch";
const RUN_MAX_AGE_MS = 3 * 3_600_000;
const LAST_READ_KEPT = 200;
const NO_TALLY: MarketTally = { read: 0, cards: 0, saved: 0, queued: 0 };
/** Job outcomes of a keyword that gave nothing to keep (not a stop of the whole run). */
const FAILED_JOB = /^(timeout|closed|open_failed|redirected|error_|rejected)/;

/** 0.3.56: the lastRead entries a Connector at or above the fixed-capture version made (older reads hold nothing back). */
export function freshReads(sched: Pick<MarketSchedule, "lastRead" | "lastReadBy">): Record<string, string> {
  const by = sched.lastReadBy ?? {};
  return Object.fromEntries(
    Object.entries(sched.lastRead).filter(([k]) => typeof by[k] === "string" && !isBelow(by[k] as string, MARKET_FIXED_CAPTURE_VERSION)),
  );
}

/** The end (ms) of a GMT+7 day "YYYY-MM-DD". */
function dayEndMs(day: string): number {
  return (gmt7DateStart(day) + 86_400) * 1000;
}

/**
 * 0.3.56 (t2 round 3): the readers' stored lease said another computer held the shop's reads, or the backend made
 * this computer the standby, on a day that ended less than MARKET_OTHER_COMPUTER_MS ago.
 */
export function otherComputerSeen(readers: State["readers"], nowMs: number): boolean {
  const recent = (day: string | undefined) => typeof day === "string" && /^\d{4}-\d{2}-\d{2}$/.test(day) && nowMs - dayEndMs(day) < MARKET_OTHER_COMPUTER_MS;
  return (readers?.lease?.skip === true && recent(readers.lease.day)) || (readers?.role?.role === "standby" && recent(readers.role.day));
}

/** A server error class, cut to a safe note token. */
function errorToken(value: unknown): string {
  const text = typeof value === "string" ? value.replace(/[^A-Za-z0-9_.]/g, "").slice(0, 48) : "";
  return text || "unknown";
}

/** Why a post ended the run, in the report's words. */
function stopReason(outcome: CaptureOutcome, unexpected: readonly string[]): string {
  if (outcome === "stopped") return "dataset_stopped";
  if (outcome !== "drift") return outcome;
  return unexpected.includes("market:price_scale") ? "price_scale" : "drift";
}

/**
 * The run's note for the Connector tick: how it ended (a head Juli folds into ok / empty / blocked /
 * error), then what it read and saved. Counts and reasons only, never a keyword. The wall reasons
 * carry `market_` so a public-search wall never shows as a blocked Seller Centre section.
 */
function runNote(run: MarketRun, stop: string | undefined, blocked?: ReaderBlockReason): { result: string; note: string; ads: string } {
  const tally = run.tally ?? NO_TALLY;
  const jobs = Object.values(run.outcomes);
  const failed = jobs.filter((job) => FAILED_JOB.test(job)).length;
  const kept = ["posted", "queued", "ignored"].find((job) => jobs.includes(job));
  const wall = blocked ? `blocked:market_${blocked}` : undefined;
  // 0.3.56: the plan indexes whose answer counts ads while no card carries the tag (cards/tagged/total is in `market_ads`)
  const mismatched = Object.entries(run.ads ?? {}).filter(([, v]) => {
    const [cards = 0, tagged = 0, total = -1] = v.split("/").map(Number);
    return marketAdMismatch({ cards, tagged, total });
  }).map(([i]) => i);
  const head = wall ?? (stop ? `error:market:${stop}` : kept ? `done:market_search=${kept}` : "error:market:nothing_saved");
  const counts = [
    `keywords=${tally.read}/${run.keywords.length}`,
    `cards_read=${tally.cards}`,
    `cards_saved=${tally.saved}`,
    `stopped=${stop ?? "none"}`,
    ...(tally.queued ? [`queued=${tally.queued}`] : []),
    ...(failed ? [`failed=${failed}`] : []),
    ...(mismatched.length ? [`ad_mismatch=${mismatched.join("+")}`] : []),
  ];
  return { result: wall ?? stop ?? "finished", note: `${head}|${counts.join(",")}`, ads: Object.entries(run.ads ?? {}).map(([i, v]) => `${i}=${v}`).join(",") };
}

export interface MarketDeps {
  storage: import("./state").Storage;
  tabs: SchedulerTabs;
  alarms: SchedulerAlarms;
  /** The server's keyword list for the paired shop; rejects (or returns null) when unavailable. */
  plan: (token: string) => Promise<MarketPlan | null>;
  sink: {
    postMarket(keyword: string, body: unknown, capturedAt: number): Promise<CaptureOutcome>;
    reportTick(report: TickReport): Promise<void>;
  };
  /** The Seller Centre reader run or the backfill holds the pace budget: do not start. */
  otherBusy: () => Promise<boolean>;
  version: string;
  now: () => number;
  random?: () => number;
  later?: (ms: number, fn: () => void) => void;
}

export class MarketScheduler {
  private lock: Promise<unknown> = Promise.resolve();

  constructor(private readonly deps: MarketDeps) {}

  private exclusive<T>(work: () => Promise<T>): Promise<T> {
    const next = this.lock.then(work, work);
    this.lock = next.catch(() => undefined);
    return next;
  }

  private iso(): string {
    return new Date(this.deps.now()).toISOString();
  }

  private async load(): Promise<{ state: State; sched: MarketSchedule }> {
    const state = await loadState(this.deps.storage);
    return { state, sched: state.market ?? { lastRead: {} } };
  }

  private save(sched: MarketSchedule): Promise<void> {
    return saveState(this.deps.storage, { market: sched });
  }

  private gap(): number {
    return READER_PAGE_GAP_MS + Math.floor((this.deps.random ?? Math.random)() * READER_PAGE_GAP_JITTER_MS);
  }

  async activeTabIds(): Promise<number[]> {
    const { sched } = await this.load();
    const tabId = sched.run?.current?.tabId;
    return tabId === undefined ? [] : [tabId];
  }

  /** A market run is in progress (the Seller Centre readers and the backfill wait). */
  async isBusy(): Promise<boolean> {
    const { sched } = await this.load();
    return !!sched.run && this.deps.now() - sched.run.startedAt < RUN_MAX_AGE_MS;
  }

  /** Tabs opened today (against MARKET_DAILY_CAP). */
  private tabsToday(sched: MarketSchedule, today: string): number {
    return sched.tabs?.day === today ? sched.tabs.count : 0;
  }

  /**
   * Why no run may start now, from what is stored (no network); undefined when one may.
   * 0.3.56 (row iv): the readers' rules: only the computer that holds the shop's reads today (lease, role), not
   * before the start window, not again on a day a captcha stopped it, never past the lane's own daily cap.
   */
  private gate(state: State, sched: MarketSchedule, now: number, today: string): string | undefined {
    const shopId = state.token?.shop_id;
    if (!state.token) return "unpaired";
    if (!marketActive(shopId)) return "off";
    if (state.consentBlocked) return "consent_required";
    if (stoppedFor(state, this.deps.version).has("market_search")) return "stopped";
    if (sched.pairedAt !== undefined) return "fresh_pairing";
    if (sched.blocked && sched.blocked.until > now) return "blocked";
    if (sched.lastRunDay === today) return "done_today";
    if (sched.lastRun?.day === today && sched.lastRun.blocked === "captcha") return "stopped_today";
    if (this.tabsToday(sched, today) >= MARKET_DAILY_CAP) return "cap_reached";
    if (now < (gmt7DateStart(today) + MARKET_START_MINUTE_GMT7 * 60) * 1000) return "too_early";
    if (readsSkipped(state, today, now)) return "skip_reads";
    const readers = state.readers;
    if (readers?.role?.role === "standby" && readers.role.day === today) return "standby";
    // t2 F4 / round 3: on a shop with recent evidence of ANOTHER computer (a skip lease or a standby role, 36 h), who
    // reads today must be known here first: yesterday's role says nothing about today. One computer never waits
    // (market reads shopee.vn, not Seller Centre: a reader block or a silent read-days answer does not hold it).
    if (!otherComputerSeen(readers, now)) return undefined;
    const known = readers?.lease?.day === today || readers?.role?.day === today || readers?.lastRunDay === today;
    if (known) return undefined;
    // today's readers stopped before the lease / role step (blocked, fill_busy, session_dead): the stored role decides
    if (readers?.lastOutcomeDay === today) return readers.role?.role === "standby" ? "standby" : undefined;
    return "awaiting_readers";
  }

  /** 0.3.56 (row ii): tell Juli a skip once per GMT+7 day per result. Returns the schedule as saved. */
  private async reportSkip(sched: MarketSchedule, today: string, result: string, note: string): Promise<MarketSchedule> {
    const keys = sched.skipReported?.day === today ? sched.skipReported.keys : [];
    if (keys.includes(result)) return sched;
    const next: MarketSchedule = { ...sched, skipReported: { day: today, keys: [...keys, result] } };
    await this.save(next);
    await this.deps.sink
      .reportTick({ kind: "skip", trigger: "market", result, day: today, at: this.iso(), outcomes: { market_search: note } })
      .catch(() => undefined);
    return next;
  }

  private blockedResult(sched: MarketSchedule): string {
    return `blocked:${sched.blocked?.reason ?? "unknown"}`;
  }

  /**
   * 0.3.56 (row i): a run is due now: the boot / heartbeat catch-up ticks then (an update clears every alarm, so
   * the daily alarm alone can miss whole weeks of short Chrome sessions). Also true for a block not told today.
   */
  due(): Promise<boolean> {
    return this.exclusive(async () => {
      const { state, sched } = await this.load();
      if (sched.run) return false;
      const now = this.deps.now();
      const today = gmt7Date(Math.floor(now / 1000));
      const gate = this.gate(state, sched, now, today);
      if (gate === "fresh_pairing") return true;
      if (gate === "blocked") return !(sched.skipReported?.day === today && sched.skipReported.keys.includes(this.blockedResult(sched)));
      if (gate !== undefined) return false;
      return (sched.retryAt ?? 0) <= now;
    });
  }

  /** 0.3.56 (t2 F3): today's run is over (the catch-up then moves the lane's stored due time to the next day). */
  async doneToday(): Promise<boolean> {
    const sched = (await this.load()).sched;
    return !sched.run && sched.lastRunDay === gmt7Date(Math.floor(this.deps.now() / 1000));
  }

  /**
   * 0.3.56 (GAP-update-loses-run-watchdog): on every service-worker start and heartbeat, a run that lost its
   * watchdog (an update clears every alarm) gets it back; a run past its 3 h limit is finished as expired.
   */
  heal(): Promise<string> {
    return this.exclusive(async () => {
      const { sched } = await this.load();
      const run = sched.run;
      if (!run) return "idle";
      if (this.deps.now() - run.startedAt >= RUN_MAX_AGE_MS) return `expired:${await this.finishRun(sched, run, undefined, "expired")}`;
      if (this.deps.alarms.get && !(await this.deps.alarms.get(MARKET_WATCHDOG_ALARM).catch(() => true))) {
        await this.deps.alarms.create(MARKET_WATCHDOG_ALARM, {
          delayInMinutes: READER_WATCHDOG_ALARM_MINUTES,
          periodInMinutes: READER_WATCHDOG_ALARM_MINUTES,
        });
        return "watchdog_restored";
      }
      return "running";
    });
  }

  tick(): Promise<string> {
    return this.exclusive(async () => {
      const { state, sched } = await this.load();
      const now = this.deps.now();
      if (sched.run) {
        if (now - sched.run.startedAt >= RUN_MAX_AGE_MS) return this.finishRun(sched, sched.run, undefined, "expired");
        return this.advance(sched, sched.run);
      }
      const today = gmt7Date(Math.floor(now / 1000));
      const gate = this.gate(state, sched, now, today);
      if (gate === "fresh_pairing") {
        // 0.3.56 (item 8): never a run on the first tick after a pairing (fresh storage knows no block): the day is closed
        const { pairedAt: _paired, ...rest } = sched;
        await this.save({ ...rest, lastRunDay: today });
        return "fresh_pairing";
      }
      if (gate === "blocked") {
        const until = new Date(sched.blocked?.until ?? now).toISOString();
        await this.reportSkip(sched, today, this.blockedResult(sched), `skip:blocked:market_${sched.blocked?.reason ?? "unknown"}|until=${until}`);
        return "blocked";
      }
      if (gate !== undefined) return gate;
      if (await this.deps.otherBusy()) return "busy";
      const token = state.token?.token as string;
      let plan: MarketPlan | null = null;
      try {
        plan = await this.deps.plan(token);
      } catch {
        await this.save({ ...sched, retryAt: now + MARKET_RETRY_MINUTES * 60_000 });
        return "plan_failed"; // tried again at the next alarm / catch-up
      }
      if (!plan || plan.enabled !== true) {
        const told = await this.reportSkip(sched, today, "disabled", "skip:disabled");
        await this.save({ ...told, lastRunDay: today, retryAt: undefined });
        return "disabled";
      }
      if (plan.last_collected_error) {
        // 0.3.56 (7b): the server could not say what is due: no day is closed, the next tick asks again
        const told = await this.reportSkip(sched, today, "server_due_error", `skip:server_due_error|error=${errorToken(plan.last_collected_error)}`);
        await this.save({ ...told, retryAt: now + MARKET_RETRY_MINUTES * 60_000 });
        return "server_due_error";
      }
      const room = Math.min(MARKET_MAX_KEYWORDS_PER_RUN, MARKET_DAILY_CAP - this.tabsToday(sched, today));
      const keywords = pickKeywords(plan, freshReads(sched), today).slice(0, room);
      if (keywords.length === 0) {
        await this.save({ ...sched, lastRunDay: today, retryAt: undefined });
        return "nothing_to_do";
      }
      const run: MarketRun = { day: today, startedAt: now, keywords, index: 0, outcomes: {} };
      const started: MarketSchedule = { ...sched, blocked: undefined, retryAt: undefined, run };
      await this.save(started);
      await this.deps.alarms.create(MARKET_WATCHDOG_ALARM, {
        delayInMinutes: READER_WATCHDOG_ALARM_MINUTES,
        periodInMinutes: READER_WATCHDOG_ALARM_MINUTES,
      });
      return this.startNext(started, run);
    });
  }

  private async advance(sched: MarketSchedule, run: MarketRun): Promise<string> {
    const now = this.deps.now();
    const current = run.current;
    if (current) {
      if (now - current.openedAt > MARKET_JOB_TIMEOUT_MS) {
        // F1: a wall seen only at a late wake is still a wall (a cool-down), not a plain timeout that opens the next page
        const late = await this.deps.tabs.inspect(current.tabId);
        if (late.open && late.url !== undefined && late.url.startsWith(`${MARKET_ORIGIN}/`)) {
          const wall = marketBlockedPath(new URL(late.url).pathname);
          if (wall) return this.block(sched, run, wall);
        }
        return this.finishJob(sched, run, "timeout");
      }
      if (now - current.openedAt > READER_LOAD_GRACE_MS) {
        const info = await this.deps.tabs.inspect(current.tabId);
        if (!info.open) return this.finishJob(sched, run, "closed", false);
        if (info.url === undefined || !info.url.startsWith(`${MARKET_ORIGIN}/`)) return this.block(sched, run, "login");
        const wall = marketBlockedPath(new URL(info.url).pathname);
        if (wall) return this.block(sched, run, wall);
      }
      return "waiting";
    }
    if ((run.nextAt ?? 0) > now) return "gap";
    return this.startNext(sched, run);
  }

  private async startNext(sched: MarketSchedule, run: MarketRun): Promise<string> {
    const keyword = run.keywords[run.index];
    if (keyword === undefined) return this.finishRun(sched, run);
    const tabId = await this.deps.tabs.open(searchPageUrl(keyword));
    if (tabId === undefined) return this.finishJob(sched, run, "open_failed", false);
    // 0.3.56 (row iv): every tab opened counts against the lane's own daily cap
    const day = gmt7Date(Math.floor(this.deps.now() / 1000));
    const tabs = { day, count: this.tabsToday(sched, day) + 1 };
    await this.save({ ...sched, tabs, run: { ...run, current: { tabId, openedAt: this.deps.now() } } });
    return "opened";
  }

  private async finishJob(sched: MarketSchedule, run: MarketRun, outcome: string, close = true): Promise<string> {
    const keyword = run.keywords[run.index];
    if (close && run.current) await this.deps.tabs.close(run.current.tabId).catch(() => undefined);
    const next: MarketRun = {
      ...run,
      outcomes: { ...run.outcomes, ...(keyword ? { [keyword]: outcome } : {}) },
      index: run.index + 1,
      current: undefined,
      nextAt: this.deps.now() + this.gap(),
    };
    if (next.index >= next.keywords.length) return this.finishRun(sched, next);
    await this.save({ ...sched, run: next });
    this.deps.later?.((next.nextAt ?? 0) - this.deps.now() + 1_000, () => void this.tick());
    return outcome;
  }

  private async finishRun(
    sched: MarketSchedule,
    run: MarketRun,
    blocked?: ReaderBlockReason,
    outcome = "finished",
    stop: string | undefined = blocked ?? (outcome === "finished" ? undefined : outcome),
  ): Promise<string> {
    if (run.current) await this.deps.tabs.close(run.current.tabId).catch(() => undefined);
    await this.save({
      ...sched,
      run: undefined,
      lastRunDay: run.day,
      lastRun: { day: run.day, at: this.iso(), outcomes: run.outcomes, ...(blocked ? { blocked } : {}) },
    });
    await this.deps.alarms.clear(MARKET_WATCHDOG_ALARM).catch(() => undefined);
    const { result, note, ads } = runNote(run, stop, blocked);
    // best effort, after the run is saved as ended: a report that cannot be sent changes nothing
    await this.deps.sink
      .reportTick({ kind: "run", trigger: "market", result, day: run.day, at: this.iso(), outcomes: { market_search: note, ...(ads ? { market_ads: ads } : {}) } })
      .catch(() => undefined);
    return blocked ? `blocked:${blocked}` : outcome;
  }

  private async block(sched: MarketSchedule, run: MarketRun, reason: ReaderBlockReason): Promise<string> {
    const keyword = run.keywords[run.index];
    const until = this.deps.now() + (reason === "captcha" ? READER_BLOCK_CAPTCHA_MS : READER_BLOCK_LOGIN_MS);
    return this.finishRun(
      { ...sched, blocked: { at: this.iso(), reason, until } },
      { ...run, outcomes: { ...run.outcomes, ...(keyword ? { [keyword]: `blocked_${reason}` } : {}) } },
      reason,
    );
  }

  /** The relay of a search tab reports ready. True when the tab is the run's own. */
  onTabReady(tabId: number, url: string | undefined): Promise<boolean> {
    return this.exclusive(async () => {
      const { sched } = await this.load();
      const run = sched.run;
      if (!run?.current || run.current.tabId !== tabId) return false;
      let pathname = "";
      try {
        pathname = new URL(url ?? "").pathname;
      } catch {
        pathname = "";
      }
      const wall = marketBlockedPath(pathname);
      if (wall) await this.block(sched, run, wall);
      else if (!pathname.startsWith(MARKET_PAGE_PATH)) await this.finishJob(sched, run, "redirected");
      return true;
    });
  }

  /** A wall noticed by the relay (overlay / late redirect). */
  onBlocked(tabId: number, reason: string): Promise<boolean> {
    return this.exclusive(async () => {
      const { sched } = await this.load();
      const run = sched.run;
      if (!run?.current || run.current.tabId !== tabId) return false;
      await this.block(sched, run, reason === "login" ? "login" : "captcha");
      return true;
    });
  }

  /** The page's own search answer. True when the tab is the run's own. */
  onResult(tabId: number, message: { keyword?: unknown; status?: unknown; body?: unknown; capturedAt?: unknown }): Promise<boolean> {
    return this.exclusive(async () => {
      const { sched } = await this.load();
      const run = sched.run;
      if (!run?.current || run.current.tabId !== tabId) return false;
      const keyword = run.keywords[run.index] as string;
      if (typeof message.keyword !== "string" || !sameKeyword(message.keyword, keyword)) return true; // stale / other call
      const verdict = classifyAnswer(Number(message.status ?? 0), message.body);
      if (verdict === "captcha") {
        await this.block(sched, run, "captcha");
        return true;
      }
      if (verdict === "error") {
        await this.finishJob(sched, run, `error_${Number(message.status ?? 0)}`);
        return true;
      }
      const capturedAt = typeof message.capturedAt === "number" ? message.capturedAt : this.deps.now();
      const outcome = await this.deps.sink.postMarket(keyword, message.body, capturedAt);
      const { state } = await this.load(); // after the post: what Juli accepted, or why it stopped
      const cards = marketCardCount(message.body);
      const before = run.tally ?? NO_TALLY;
      const counted: MarketRun = {
        ...run,
        tally: {
          read: before.read + 1,
          cards: before.cards + cards,
          saved: before.saved + (outcome === "posted" ? (state.lastPosts.market_search?.rows ?? 0) : 0),
          queued: before.queued + (outcome === "queued" ? cards : 0),
        },
        ads: { ...(run.ads ?? {}), [String(run.index)]: ((s) => `${s.cards}/${s.tagged}/${s.total}`)(marketAdStats(message.body)) },
      };
      // The dataset was paused (drift), the shop is unpaired or refused: the rest of the run is pointless.
      if (outcome === "drift" || outcome === "stopped" || outcome === "unpaired" || outcome === "refused") {
        const why = stopReason(outcome, state.stopped.market_search?.unexpected ?? []);
        await this.finishRun(sched, { ...counted, outcomes: { ...run.outcomes, [keyword]: outcome } }, undefined, outcome, why);
        return true;
      }
      const read = outcome === "posted" || outcome === "queued" || outcome === "ignored";
      const lastRead = read ? { ...sched.lastRead, [keyword]: run.day } : sched.lastRead;
      const trimmed = Object.fromEntries(Object.entries(lastRead).slice(-LAST_READ_KEPT));
      // 0.3.56: which Connector made each read (a pre-0.3.56 read holds nothing back locally)
      const by = read ? { ...(sched.lastReadBy ?? {}), [keyword]: this.deps.version } : (sched.lastReadBy ?? {});
      const lastReadBy = Object.fromEntries(Object.entries(by).filter(([k]) => k in trimmed));
      await this.finishJob({ ...sched, lastRead: trimmed, lastReadBy }, counted, outcome);
      return true;
    });
  }

  onTabRemoved(tabId: number): Promise<void> {
    return this.exclusive(async () => {
      const { sched } = await this.load();
      if (sched.run?.current?.tabId === tabId) await this.finishJob(sched, sched.run, "closed", false);
    });
  }

  /**
   * "Đồng bộ" pressed: lift a login block (they may have logged in). 0.3.56 (item 5): a CAPTCHA block stays until
   * its time is up: a press must not reopen 12 search tabs on the page that just showed a CAPTCHA.
   */
  clearBlock(): Promise<void> {
    return this.exclusive(async () => {
      const { sched } = await this.load();
      if (!sched.blocked) return;
      if (sched.blocked.reason === "captcha" && sched.blocked.until > this.deps.now()) return;
      await this.save({ ...sched, blocked: undefined, lastRunDay: sched.lastRun?.blocked ? undefined : sched.lastRunDay });
    });
  }
}
