// The ShopeeAnalytics (SA) market run (ETL-I4, D601; ADR-126). Once a day, when the seller granted
// the optional host and Juli's keyword answer says `sa_enabled: true`, the Connector opens SA's
// PUBLIC market tool page for each due keyword in a background tab, one at a time, logged out; the
// page makes its own /api/market/index.php call, the hook keeps that answer, the run posts it and
// closes the tab. It never calls the endpoint itself, never clicks (not "Xuất CSV" either) and never
// logs in. A wall (challenge, login, 403 / 429 / 503, a non-JSON page, a non-success or empty answer) stops the run with a
// back-off and a `blocked` post, never zero demand; an answer of another shape stops the reader
// for this version (`drift`).
//
// Same shape as MarketScheduler (background/market.ts) but on its OWN alarm and its OWN storage key
// (`saMarket`): a blocked or failed SA run never touches the Shopee readers or the Shopee market
// run (G-NOBLOCK). Chrome is injected, so it is unit-tested with fakes.

import {
  READER_BLOCK_CAPTCHA_MS,
  READER_BLOCK_LOGIN_MS,
  MARKET_RETRY_MINUTES,
  READER_LOAD_GRACE_MS,
  READER_PAGE_GAP_JITTER_MS,
  READER_PAGE_GAP_MS,
  READER_WATCHDOG_ALARM_MINUTES,
  SA_JOB_TIMEOUT_MS,
  SA_MARKET_PAGE_PATH,
  SA_ORIGIN,
  SA_ORIGIN_PATTERN,
} from "../config";
import { sameKeyword } from "../market";
import { buildSaMarketPost, pickSaKeywords, saBlockedPath, type SaMarketPost, saMarketPageUrl, type SaPlan, saEnabled, saWallPost } from "../sa-market";
import { gmt7Date } from "../../../core/time";
import { loadState, type Storage } from "./state";
import type { TickReport } from "./scheduler";

export const SA_RUN_ALARM = "juli-sa-market-run";
export const SA_WATCHDOG_ALARM = "juli-sa-market-watch";
/** The runtime-registered content scripts of the optional host (a manifest match would be a required host). */
export const SA_HOOK_SCRIPT_ID = "juli-sa-market-hook";
export const SA_RELAY_SCRIPT_ID = "juli-sa-market-relay";
const SA_STORAGE_KEY = "saMarket";
const RUN_MAX_AGE_MS = 3 * 3_600_000;
const LAST_READ_KEPT = 200;

type WallReason = "captcha" | "login";

export interface SaMarketRun {
  day: string;
  startedAt: number;
  keywords: string[];
  index: number;
  current?: { tabId: number; openedAt: number };
  nextAt?: number;
  outcomes: Record<string, string>;
}

/** The SA run's bookkeeping, under its own storage key (never the Shopee `market` / `readers`). */
export interface SaMarketSchedule {
  lastRunDay?: string;
  lastRun?: { day: string; at: string; outcomes: Record<string, string>; blocked?: string };
  run?: SaMarketRun;
  blocked?: { at: string; reason: string; until: number };
  /** The reader stopped on an answer of another shape, for this Connector version only. */
  stopped?: { version: string; at: string; reason: string };
  /** keyword -> the GMT+7 day it was last read and posted (trimmed). */
  lastRead: Record<string, string>;
  /** 0.3.56 (row ii): the skip results already told to Juli on this GMT+7 day (once per day each). */
  skipReported?: { day: string; keys: string[] };
  /** 0.3.56: a failed plan: the boot / heartbeat catch-up asks again after this time (ms). */
  retryAt?: number;
}

export interface SaPostSink {
  /** POST the keyword's result; rejects when it could not be sent. */
  postSa(token: string, post: SaMarketPost): Promise<void>;
}

export interface SaMarketDeps {
  storage: Storage;
  tabs: {
    open(url: string): Promise<number | undefined>;
    close(tabId: number): Promise<void>;
    inspect(tabId: number): Promise<{ open: boolean; url?: string }>;
  };
  alarms: {
    create(name: string, info: { delayInMinutes?: number; periodInMinutes?: number }): Promise<void>;
    clear(name: string): Promise<unknown>;
    /** 0.3.56: whether the alarm exists (chrome.alarms.get); absent = heal never checks. */
    get?(name: string): Promise<unknown>;
  };
  /** Juli's keyword answer for the paired shop; rejects (or returns null) when unavailable. */
  plan: (token: string) => Promise<SaPlan | null>;
  /** The seller granted the optional SA host. */
  granted: () => Promise<boolean>;
  sink: SaPostSink;
  /** 0.3.56 (row ii): the Connector tick (a blocked / disabled lane is told once per GMT+7 day); absent = never told. */
  reportTick?: (report: TickReport) => Promise<void>;
  /** The Shopee readers, the backfill or the Shopee market run hold the tab budget: do not start. */
  otherBusy: () => Promise<boolean>;
  version: string;
  now: () => number;
  random?: () => number;
  later?: (ms: number, fn: () => void) => void;
}

export class SaMarketScheduler {
  private lock: Promise<unknown> = Promise.resolve();

  constructor(private readonly deps: SaMarketDeps) {}

  private exclusive<T>(work: () => Promise<T>): Promise<T> {
    const next = this.lock.then(work, work);
    this.lock = next.catch(() => undefined);
    return next;
  }

  private iso(): string {
    return new Date(this.deps.now()).toISOString();
  }

  private async load(): Promise<SaMarketSchedule> {
    const raw = (await this.deps.storage.get([SA_STORAGE_KEY]))[SA_STORAGE_KEY] as SaMarketSchedule | undefined;
    return raw ?? { lastRead: {} };
  }

  private save(sched: SaMarketSchedule): Promise<void> {
    return this.deps.storage.set({ [SA_STORAGE_KEY]: sched });
  }

  private gap(): number {
    return READER_PAGE_GAP_MS + Math.floor((this.deps.random ?? Math.random)() * READER_PAGE_GAP_JITTER_MS);
  }

  /** Best effort: a post that cannot be sent is counted, never retried in a loop. */
  private async post(post: SaMarketPost): Promise<boolean> {
    const token = (await loadState(this.deps.storage)).token?.token;
    if (!token) return false;
    try {
      await this.deps.sink.postSa(token, post);
      return true;
    } catch {
      return false;
    }
  }

  async activeTabIds(): Promise<number[]> {
    const tabId = (await this.load()).run?.current?.tabId;
    return tabId === undefined ? [] : [tabId];
  }

  async isBusy(): Promise<boolean> {
    const run = (await this.load()).run;
    return !!run && this.deps.now() - run.startedAt < RUN_MAX_AGE_MS;
  }

  /** 0.3.56 (row ii): tell Juli a skip once per GMT+7 day per result. Returns the schedule as saved. */
  private async reportSkip(sched: SaMarketSchedule, today: string, result: string): Promise<SaMarketSchedule> {
    const keys = sched.skipReported?.day === today ? sched.skipReported.keys : [];
    if (keys.includes(result) || !this.deps.reportTick) return sched;
    const next: SaMarketSchedule = { ...sched, skipReported: { day: today, keys: [...keys, result] } };
    await this.save(next);
    await this.deps.reportTick({ kind: "skip", trigger: "sa_market", result, day: today, at: this.iso() }).catch(() => undefined);
    return next;
  }

  /**
   * 0.3.56 (row i): a run is due now (the boot / heartbeat catch-up ticks then; an update clears every alarm).
   * Also true for a block not yet told today. No network beyond the permission check.
   */
  due(): Promise<boolean> {
    return this.exclusive(async () => {
      const sched = await this.load();
      if (sched.run) return false;
      const now = this.deps.now();
      const state = await loadState(this.deps.storage);
      if (!state.token || state.consentBlocked || sched.stopped?.version === this.deps.version) return false;
      if (!(await this.deps.granted().catch(() => false))) return false;
      const today = gmt7Date(Math.floor(now / 1000));
      if (sched.blocked && sched.blocked.until > now) {
        return !(sched.skipReported?.day === today && sched.skipReported.keys.includes(`blocked:${sched.blocked.reason}`));
      }
      if (sched.lastRunDay === today) return false;
      return (sched.retryAt ?? 0) <= now;
    });
  }

  /** 0.3.56 (t2 F3): today's run is over (the catch-up then moves the lane's stored due time to the next day). */
  async doneToday(): Promise<boolean> {
    const sched = await this.load();
    return !sched.run && sched.lastRunDay === gmt7Date(Math.floor(this.deps.now() / 1000));
  }

  /** 0.3.56 (GAP-update-loses-run-watchdog): a run that lost its watchdog gets it back; one past 3 h is finished as expired. */
  heal(): Promise<string> {
    return this.exclusive(async () => {
      const sched = await this.load();
      const run = sched.run;
      if (!run) return "idle";
      if (this.deps.now() - run.startedAt >= RUN_MAX_AGE_MS) return `expired:${await this.finishRun(sched, run, undefined, "expired")}`;
      if (this.deps.alarms.get && !(await this.deps.alarms.get(SA_WATCHDOG_ALARM).catch(() => true))) {
        await this.deps.alarms.create(SA_WATCHDOG_ALARM, {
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
      const sched = await this.load();
      const now = this.deps.now();
      if (sched.run) {
        if (now - sched.run.startedAt >= RUN_MAX_AGE_MS) return this.finishRun(sched, sched.run, undefined, "expired");
        return this.advance(sched, sched.run);
      }
      const state = await loadState(this.deps.storage);
      if (!state.token) return "unpaired";
      if (!(await this.deps.granted().catch(() => false))) return "no_permission";
      if (state.consentBlocked) return "consent_required";
      if (sched.stopped?.version === this.deps.version) return "stopped";
      if (sched.blocked && sched.blocked.until > now) {
        await this.reportSkip(sched, gmt7Date(Math.floor(now / 1000)), `blocked:${sched.blocked.reason}`);
        return "blocked";
      }
      const today = gmt7Date(Math.floor(now / 1000));
      if (sched.lastRunDay === today) return "done_today";
      if (await this.deps.otherBusy()) return "busy";
      let plan: SaPlan | null = null;
      try {
        plan = await this.deps.plan(state.token.token);
      } catch {
        await this.save({ ...sched, retryAt: now + MARKET_RETRY_MINUTES * 60_000 });
        return "plan_failed"; // tried again at the next alarm
      }
      if (!plan || !saEnabled(plan)) {
        const told = await this.reportSkip(sched, today, "disabled");
        await this.save({ ...told, lastRunDay: today, retryAt: undefined });
        return "disabled";
      }
      const keywords = pickSaKeywords(plan);
      if (keywords.length === 0) {
        await this.save({ ...sched, lastRunDay: today });
        return "nothing_to_do";
      }
      const run: SaMarketRun = { day: today, startedAt: now, keywords, index: 0, outcomes: {} };
      const started: SaMarketSchedule = { ...sched, blocked: undefined, retryAt: undefined, run };
      await this.save(started);
      await this.deps.alarms.create(SA_WATCHDOG_ALARM, {
        delayInMinutes: READER_WATCHDOG_ALARM_MINUTES,
        periodInMinutes: READER_WATCHDOG_ALARM_MINUTES,
      });
      return this.startNext(started, run);
    });
  }

  private ownPage(url: string | undefined): URL | null {
    try {
      const parsed = new URL(url ?? "");
      return parsed.origin === SA_ORIGIN ? parsed : null;
    } catch {
      return null;
    }
  }

  private async advance(sched: SaMarketSchedule, run: SaMarketRun): Promise<string> {
    const now = this.deps.now();
    const current = run.current;
    if (current) {
      const late = now - current.openedAt > SA_JOB_TIMEOUT_MS;
      if (late || now - current.openedAt > READER_LOAD_GRACE_MS) {
        const info = await this.deps.tabs.inspect(current.tabId);
        if (!info.open) return this.finishJob(sched, run, "closed", false);
        const page = this.ownPage(info.url);
        const wall = page ? saBlockedPath(page.pathname) : null;
        if (wall) return this.block(sched, run, wall);
        if (late) return this.finishJob(sched, run, "timeout");
        if (!page) return this.finishJob(sched, run, "redirected");
      }
      return "waiting";
    }
    if ((run.nextAt ?? 0) > now) return "gap";
    return this.startNext(sched, run);
  }

  private async startNext(sched: SaMarketSchedule, run: SaMarketRun): Promise<string> {
    const keyword = run.keywords[run.index];
    if (keyword === undefined) return this.finishRun(sched, run);
    const tabId = await this.deps.tabs.open(saMarketPageUrl(keyword));
    if (tabId === undefined) return this.finishJob(sched, run, "open_failed", false);
    await this.save({ ...sched, run: { ...run, current: { tabId, openedAt: this.deps.now() } } });
    return "opened";
  }

  private async finishJob(sched: SaMarketSchedule, run: SaMarketRun, outcome: string, close = true): Promise<string> {
    const keyword = run.keywords[run.index];
    if (close && run.current) await this.deps.tabs.close(run.current.tabId).catch(() => undefined);
    const next: SaMarketRun = {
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

  private async finishRun(sched: SaMarketSchedule, run: SaMarketRun, blocked?: string, outcome = "finished"): Promise<string> {
    if (run.current) await this.deps.tabs.close(run.current.tabId).catch(() => undefined);
    await this.save({
      ...sched,
      run: undefined,
      lastRunDay: run.day,
      lastRun: { day: run.day, at: this.iso(), outcomes: run.outcomes, ...(blocked ? { blocked } : {}) },
    });
    await this.deps.alarms.clear(SA_WATCHDOG_ALARM).catch(() => undefined);
    return blocked ? `blocked:${blocked}` : outcome;
  }

  /** A wall: back off (72 h for a challenge / rate limit / 503, 6 h otherwise), say `blocked`, end the run. */
  private async block(sched: SaMarketSchedule, run: SaMarketRun, reason: string, posted = false): Promise<string> {
    const keyword = run.keywords[run.index];
    if (!posted && keyword) await this.post(saWallPost(keyword, this.deps.now(), this.deps.version, reason));
    const long = reason === "captcha" || reason === "rate" || reason === "unavailable";
    const until = this.deps.now() + (long ? READER_BLOCK_CAPTCHA_MS : READER_BLOCK_LOGIN_MS);
    return this.finishRun(
      { ...sched, blocked: { at: this.iso(), reason, until } },
      { ...run, outcomes: { ...run.outcomes, ...(keyword ? { [keyword]: `blocked_${reason}` } : {}) } },
      reason,
    );
  }

  /** The relay of a market tool tab reports ready. True when the tab is the run's own. */
  onTabReady(tabId: number, url: string | undefined): Promise<boolean> {
    return this.exclusive(async () => {
      const sched = await this.load();
      const run = sched.run;
      if (!run?.current || run.current.tabId !== tabId) return false;
      const page = this.ownPage(url);
      const wall = page ? saBlockedPath(page.pathname) : null;
      if (wall) await this.block(sched, run, wall);
      else if (!page || !page.pathname.startsWith(SA_MARKET_PAGE_PATH)) await this.finishJob(sched, run, "redirected");
      return true;
    });
  }

  /** A wall noticed by the relay (challenge frame, login box, late redirect). */
  onBlocked(tabId: number, reason: string): Promise<boolean> {
    return this.exclusive(async () => {
      const sched = await this.load();
      const run = sched.run;
      if (!run?.current || run.current.tabId !== tabId) return false;
      await this.block(sched, run, reason === "login" ? "login" : "captcha");
      return true;
    });
  }

  /** The page's own market answer. True when the tab is the run's own. */
  onResult(tabId: number, message: { keyword?: unknown; status?: unknown; body?: unknown; capturedAt?: unknown }): Promise<boolean> {
    return this.exclusive(async () => {
      const sched = await this.load();
      const run = sched.run;
      if (!run?.current || run.current.tabId !== tabId) return false;
      const keyword = run.keywords[run.index] as string;
      if (typeof message.keyword !== "string" || !sameKeyword(message.keyword, keyword)) return true; // stale / other call
      const capturedAt = typeof message.capturedAt === "number" ? message.capturedAt : this.deps.now();
      const post = buildSaMarketPost({ keyword, httpStatus: Number(message.status ?? 0), body: message.body, capturedAt, version: this.deps.version });
      const sent = await this.post(post);
      if (post.outcome === "blocked") {
        await this.block(sched, run, post.reason ?? "status", true);
        return true;
      }
      if (post.outcome === "drift") {
        const stopped = { version: this.deps.version, at: this.iso(), reason: post.reason ?? "drift" };
        await this.finishRun({ ...sched, stopped }, { ...run, outcomes: { ...run.outcomes, [keyword]: "drift" } }, undefined, "drift");
        return true;
      }
      if (post.outcome === "error") {
        await this.finishJob(sched, run, post.reason ?? "error");
        return true;
      }
      if (!sent) {
        await this.finishJob(sched, run, "post_failed");
        return true;
      }
      const lastRead = Object.fromEntries(Object.entries({ ...sched.lastRead, [keyword]: run.day }).slice(-LAST_READ_KEPT));
      await this.finishJob({ ...sched, lastRead }, run, "posted");
      return true;
    });
  }

  onTabRemoved(tabId: number): Promise<void> {
    return this.exclusive(async () => {
      const sched = await this.load();
      if (sched.run?.current?.tabId === tabId) await this.finishJob(sched, sched.run, "closed", false);
    });
  }

  /** "Đồng bộ" pressed: lift a block. */
  clearBlock(): Promise<void> {
    return this.exclusive(async () => {
      const sched = await this.load();
      if (!sched.blocked) return;
      // 0.3.56 (item 5): a manual sync leaves a CAPTCHA block until its time is up (a login block is lifted)
      if (sched.blocked.reason === "captcha" && sched.blocked.until > this.deps.now()) return;
      await this.save({ ...sched, blocked: undefined, lastRunDay: sched.lastRun?.blocked ? undefined : sched.lastRunDay });
    });
  }
}

/** What registering the SA content scripts needs of chrome.permissions / chrome.scripting. */
export interface SaScriptingDeps {
  contains(origins: string[]): Promise<boolean>;
  registeredIds(ids: string[]): Promise<string[]>;
  register(scripts: chrome.scripting.RegisteredContentScript[]): Promise<void>;
}

const SA_MATCHES = [`${SA_ORIGIN}${SA_MARKET_PAGE_PATH}*`];

/**
 * The SA hook (MAIN world, document_start, to see the page's first call) and its relay, registered
 * only once the seller granted the optional host. A static manifest match would make the origin a
 * required host and bring back the install-time warning (Q234, Q239).
 */
export async function registerSaContentScripts(deps: SaScriptingDeps): Promise<"registered" | "not_granted" | "already"> {
  if (!(await deps.contains([SA_ORIGIN_PATTERN]))) return "not_granted";
  const ids = [SA_HOOK_SCRIPT_ID, SA_RELAY_SCRIPT_ID];
  const existing = await deps.registeredIds(ids);
  const missing: chrome.scripting.RegisteredContentScript[] = [];
  if (!existing.includes(SA_HOOK_SCRIPT_ID)) {
    missing.push({ id: SA_HOOK_SCRIPT_ID, matches: SA_MATCHES, js: ["samarkethook.js"], runAt: "document_start", world: "MAIN", persistAcrossSessions: true });
  }
  if (!existing.includes(SA_RELAY_SCRIPT_ID)) {
    missing.push({ id: SA_RELAY_SCRIPT_ID, matches: SA_MATCHES, js: ["samarketcontent.js"], runAt: "document_start", persistAcrossSessions: true });
  }
  if (missing.length === 0) return "already";
  await deps.register(missing);
  return "registered";
}
