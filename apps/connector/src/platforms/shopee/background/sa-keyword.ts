// The ShopeeAnalytics (SA) keyword-page run (ETL-I4 keyword half, Q249, Q236; ADR-126 "Keyword
// half"). Once a day, when the seller granted the optional SA host and Juli's keyword answer says
// `sa_keyword_enabled: true`, the Connector opens SA's keyword page for each keyword of Juli's
// `sa_keyword_due` list in a background tab, one at a time, logged out. The relay reads the page's
// server-rendered `#keyword-summary` card; the hook only watches the page's own keyword_planner
// answer for the wall. The run posts the result and closes the tab. It never calls an endpoint
// itself, never clicks and never logs in.
//
// Each page load spends one of the browser's 5 anonymous daily lookups, so at most
// SA_KEYWORD_MAX_PER_DAY (4) pages are opened per GMT+7 day, counted per page opened and kept
// across a second run the same day. A wall stops the run with a back-off and a `blocked` post; a
// changed page stops the reader for this version (`drift`). Never zero demand. Behind the lookup
// wall (`limit`) a card that still reads is posted `ok` with `data.walled: true` and the run goes
// on: those pages count against the 4 like any other (Q253).
//
// Its OWN alarm and storage key (`saKeyword`): the SA market run (`saMarket`), the Shopee market run
// and the Shopee readers are untouched by it (G-NOBLOCK). Chrome is injected, so it is unit-tested
// with fakes.

import {
  READER_BLOCK_CAPTCHA_MS,
  READER_BLOCK_LOGIN_MS,
  MARKET_RETRY_MINUTES,
  READER_LOAD_GRACE_MS,
  READER_PAGE_GAP_JITTER_MS,
  READER_PAGE_GAP_MS,
  READER_WATCHDOG_ALARM_MINUTES,
  SA_JOB_TIMEOUT_MS,
  SA_KEYWORD_MAX_PER_DAY,
  SA_KEYWORD_PAGE_PATH,
  SA_ORIGIN,
  SA_ORIGIN_PATTERN,
} from "../config";
import { sameKeyword } from "../market";
import { saBlockedPath } from "../sa-market";
import { buildSaKeywordPost, pickSaKeywordDue, saKeywordEnabled, saKeywordPageUrl, type SaKeywordPlan, type SaKeywordPost, saKeywordWallPost } from "../sa-keyword";
import { gmt7Date } from "../../../core/time";
import type { SaMarketDeps, SaScriptingDeps } from "./sa-market";
import { loadState, type Storage } from "./state";

export const SA_KEYWORD_RUN_ALARM = "juli-sa-keyword-run";
export const SA_KEYWORD_WATCHDOG_ALARM = "juli-sa-keyword-watch";
export const SA_KEYWORD_HOOK_SCRIPT_ID = "juli-sa-keyword-hook";
export const SA_KEYWORD_RELAY_SCRIPT_ID = "juli-sa-keyword-relay";
const STORAGE_KEY = "saKeyword";
const RUN_MAX_AGE_MS = 3 * 3_600_000;
const LAST_READ_KEPT = 200;

export interface SaKeywordRun {
  day: string;
  startedAt: number;
  keywords: string[];
  index: number;
  current?: { tabId: number; openedAt: number };
  nextAt?: number;
  outcomes: Record<string, string>;
}

/** The keyword run's bookkeeping, under its own storage key. */
export interface SaKeywordSchedule {
  lastRunDay?: string;
  lastRun?: { day: string; at: string; outcomes: Record<string, string>; blocked?: string };
  run?: SaKeywordRun;
  blocked?: { at: string; reason: string; until: number };
  stopped?: { version: string; at: string; reason: string };
  lastRead: Record<string, string>;
  /** Keyword pages opened on this GMT+7 day (each spends an anonymous lookup). */
  pages?: { day: string; count: number };
  /** 0.3.56 (row ii): the skip results already told to Juli on this GMT+7 day (once per day each). */
  skipReported?: { day: string; keys: string[] };
  /** 0.3.56: a failed plan: the boot / heartbeat catch-up asks again after this time (ms). */
  retryAt?: number;
}

export interface SaKeywordDeps extends Omit<SaMarketDeps, "plan" | "sink"> {
  plan: (token: string) => Promise<SaKeywordPlan | null>;
  sink: { postSaKeyword(token: string, post: SaKeywordPost): Promise<void> };
  storage: Storage;
}

export class SaKeywordScheduler {
  private lock: Promise<unknown> = Promise.resolve();

  constructor(private readonly deps: SaKeywordDeps) {}

  private exclusive<T>(work: () => Promise<T>): Promise<T> {
    const next = this.lock.then(work, work);
    this.lock = next.catch(() => undefined);
    return next;
  }

  private iso(): string {
    return new Date(this.deps.now()).toISOString();
  }

  private today(): string {
    return gmt7Date(Math.floor(this.deps.now() / 1000));
  }

  private async load(): Promise<SaKeywordSchedule> {
    const raw = (await this.deps.storage.get([STORAGE_KEY]))[STORAGE_KEY] as SaKeywordSchedule | undefined;
    return raw ?? { lastRead: {} };
  }

  private save(sched: SaKeywordSchedule): Promise<void> {
    return this.deps.storage.set({ [STORAGE_KEY]: sched });
  }

  private pagesToday(sched: SaKeywordSchedule): number {
    return sched.pages?.day === this.today() ? sched.pages.count : 0;
  }

  private gap(): number {
    return READER_PAGE_GAP_MS + Math.floor((this.deps.random ?? Math.random)() * READER_PAGE_GAP_JITTER_MS);
  }

  /** Best effort: a post that cannot be sent is counted, never retried in a loop. */
  private async post(post: SaKeywordPost): Promise<boolean> {
    const token = (await loadState(this.deps.storage)).token?.token;
    if (!token) return false;
    try {
      await this.deps.sink.postSaKeyword(token, post);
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
  private async reportSkip(sched: SaKeywordSchedule, today: string, result: string): Promise<SaKeywordSchedule> {
    const keys = sched.skipReported?.day === today ? sched.skipReported.keys : [];
    if (keys.includes(result) || !this.deps.reportTick) return sched;
    const next: SaKeywordSchedule = { ...sched, skipReported: { day: today, keys: [...keys, result] } };
    await this.save(next);
    await this.deps.reportTick({ kind: "skip", trigger: "sa_keyword", result, day: today, at: this.iso() }).catch(() => undefined);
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
      if (this.deps.alarms.get && !(await this.deps.alarms.get(SA_KEYWORD_WATCHDOG_ALARM).catch(() => true))) {
        await this.deps.alarms.create(SA_KEYWORD_WATCHDOG_ALARM, {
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
      const today = this.today();
      if (sched.lastRunDay === today) return "done_today";
      const room = SA_KEYWORD_MAX_PER_DAY - this.pagesToday(sched);
      if (room <= 0) {
        await this.save({ ...sched, lastRunDay: today });
        return "cap_reached";
      }
      if (await this.deps.otherBusy()) return "busy";
      let plan: SaKeywordPlan | null = null;
      try {
        plan = await this.deps.plan(state.token.token);
      } catch {
        await this.save({ ...sched, retryAt: now + MARKET_RETRY_MINUTES * 60_000 });
        return "plan_failed";
      }
      if (!plan || !saKeywordEnabled(plan)) {
        const told = await this.reportSkip(sched, today, "disabled");
        await this.save({ ...told, lastRunDay: today, retryAt: undefined });
        return "disabled";
      }
      const keywords = pickSaKeywordDue(plan, room);
      if (keywords.length === 0) {
        await this.save({ ...sched, lastRunDay: today });
        return "nothing_to_do";
      }
      const run: SaKeywordRun = { day: today, startedAt: now, keywords, index: 0, outcomes: {} };
      const started: SaKeywordSchedule = { ...sched, blocked: undefined, retryAt: undefined, run };
      await this.save(started);
      await this.deps.alarms.create(SA_KEYWORD_WATCHDOG_ALARM, {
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

  private async advance(sched: SaKeywordSchedule, run: SaKeywordRun): Promise<string> {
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

  private async startNext(sched: SaKeywordSchedule, run: SaKeywordRun): Promise<string> {
    const keyword = run.keywords[run.index];
    if (keyword === undefined || this.pagesToday(sched) >= SA_KEYWORD_MAX_PER_DAY) return this.finishRun(sched, run);
    const tabId = await this.deps.tabs.open(saKeywordPageUrl(keyword));
    if (tabId === undefined) return this.finishJob(sched, run, "open_failed", false);
    // the page load spends a lookup whatever happens next
    const pages = { day: this.today(), count: this.pagesToday(sched) + 1 };
    await this.save({ ...sched, pages, run: { ...run, current: { tabId, openedAt: this.deps.now() } } });
    return "opened";
  }

  private async finishJob(sched: SaKeywordSchedule, run: SaKeywordRun, outcome: string, close = true): Promise<string> {
    const keyword = run.keywords[run.index];
    if (close && run.current) await this.deps.tabs.close(run.current.tabId).catch(() => undefined);
    const next: SaKeywordRun = {
      ...run,
      outcomes: { ...run.outcomes, ...(keyword ? { [keyword]: outcome } : {}) },
      index: run.index + 1,
      current: undefined,
      nextAt: this.deps.now() + this.gap(),
    };
    if (next.index >= next.keywords.length) return this.finishRun(sched, next, undefined, outcome);
    await this.save({ ...sched, run: next });
    this.deps.later?.((next.nextAt ?? 0) - this.deps.now() + 1_000, () => void this.tick());
    return outcome;
  }

  private async finishRun(sched: SaKeywordSchedule, run: SaKeywordRun, blocked?: string, outcome = "finished"): Promise<string> {
    if (run.current) await this.deps.tabs.close(run.current.tabId).catch(() => undefined);
    await this.save({
      ...sched,
      run: undefined,
      lastRunDay: run.day,
      lastRun: { day: run.day, at: this.iso(), outcomes: run.outcomes, ...(blocked ? { blocked } : {}) },
    });
    await this.deps.alarms.clear(SA_KEYWORD_WATCHDOG_ALARM).catch(() => undefined);
    return blocked ? `blocked:${blocked}` : outcome;
  }

  /** A wall: back off (72 h for a challenge / rate limit / 503, 6 h otherwise), say `blocked`, end the run. */
  private async block(sched: SaKeywordSchedule, run: SaKeywordRun, reason: string, posted = false): Promise<string> {
    const keyword = run.keywords[run.index];
    if (!posted && keyword) await this.post(saKeywordWallPost(keyword, this.deps.now(), this.deps.version, reason));
    const long = reason === "captcha" || reason === "rate" || reason === "unavailable";
    const until = this.deps.now() + (long ? READER_BLOCK_CAPTCHA_MS : READER_BLOCK_LOGIN_MS);
    return this.finishRun(
      { ...sched, blocked: { at: this.iso(), reason, until } },
      { ...run, outcomes: { ...run.outcomes, ...(keyword ? { [keyword]: `blocked_${reason}` } : {}) } },
      reason,
    );
  }

  /** The relay of a keyword tab reports ready. True when the tab is the run's own. */
  onTabReady(tabId: number, url: string | undefined): Promise<boolean> {
    return this.exclusive(async () => {
      const sched = await this.load();
      const run = sched.run;
      if (!run?.current || run.current.tabId !== tabId) return false;
      const page = this.ownPage(url);
      const wall = page ? saBlockedPath(page.pathname) : null;
      if (wall) await this.block(sched, run, wall);
      else if (!page || !page.pathname.startsWith(SA_KEYWORD_PAGE_PATH)) await this.finishJob(sched, run, "redirected");
      return true;
    });
  }

  /** A wall noticed on the tab (challenge frame, login redirect). */
  onBlocked(tabId: number, reason: string): Promise<boolean> {
    return this.exclusive(async () => {
      const sched = await this.load();
      const run = sched.run;
      if (!run?.current || run.current.tabId !== tabId) return false;
      await this.block(sched, run, reason === "login" ? "login" : "captcha");
      return true;
    });
  }

  /** The relay's verdict on the page. True when the tab is the run's own. */
  onResult(tabId: number, message: { keyword?: unknown; wall?: unknown; card?: unknown; capturedAt?: unknown }): Promise<boolean> {
    return this.exclusive(async () => {
      const sched = await this.load();
      const run = sched.run;
      if (!run?.current || run.current.tabId !== tabId) return false;
      const keyword = run.keywords[run.index] as string;
      if (typeof message.keyword !== "string" || !sameKeyword(message.keyword, keyword)) return true; // stale / another page
      const capturedAt = typeof message.capturedAt === "number" ? message.capturedAt : this.deps.now();
      const post = buildSaKeywordPost({ keyword, wall: message.wall, card: message.card, capturedAt, version: this.deps.version });
      const sent = await this.post(post);
      if (post.outcome === "blocked") {
        await this.block(sched, run, post.reason ?? "limit", true);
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

  /** "Đồng bộ" pressed: lift a block. The day's page count stays. */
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

const SA_KEYWORD_MATCHES = [`${SA_ORIGIN}${SA_KEYWORD_PAGE_PATH}*`];

/**
 * The keyword hook (MAIN world, document_start, to see the page's planner call) and its relay,
 * registered only once the seller granted the optional SA host (no manifest match: Q234, Q239).
 */
export async function registerSaKeywordContentScripts(deps: SaScriptingDeps): Promise<"registered" | "not_granted" | "already"> {
  if (!(await deps.contains([SA_ORIGIN_PATTERN]))) return "not_granted";
  const existing = await deps.registeredIds([SA_KEYWORD_HOOK_SCRIPT_ID, SA_KEYWORD_RELAY_SCRIPT_ID]);
  const missing: chrome.scripting.RegisteredContentScript[] = [];
  if (!existing.includes(SA_KEYWORD_HOOK_SCRIPT_ID)) {
    missing.push({ id: SA_KEYWORD_HOOK_SCRIPT_ID, matches: SA_KEYWORD_MATCHES, js: ["sakeywordhook.js"], runAt: "document_start", world: "MAIN", persistAcrossSessions: true });
  }
  if (!existing.includes(SA_KEYWORD_RELAY_SCRIPT_ID)) {
    missing.push({ id: SA_KEYWORD_RELAY_SCRIPT_ID, matches: SA_KEYWORD_MATCHES, js: ["sakeywordcontent.js"], runAt: "document_start", persistAcrossSessions: true });
  }
  if (missing.length === 0) return "already";
  await deps.register(missing);
  return "registered";
}
