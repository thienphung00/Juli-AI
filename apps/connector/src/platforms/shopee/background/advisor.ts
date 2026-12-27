// The Seller Centre advisor run, "Quân Sư Bán Hàng" (SCA-C1, Connector 0.3.53; spec G-1221-sc-advisor v1 §6.3).
// Once a day, on the market run's alarm (the same daily alarm family, after the Seller Centre readers), the Connector
// asks Juli's keyword answer which own products are due (`sc_due_items`) and whether Top Từ Khóa is due this VN week
// (`sc_keywords_due`), then sends the reads one at a time with a paced, jittered gap: Top Từ Khóa first (one call), then
// Cạnh Tranh calls, at most SC_ADVISOR_MAX_PER_RUN a VN day across the day's runs. Each answer is posted as read
// (`sc_top_keywords` / `sc_competing_products`): rows, or one marker row for a refused or empty read; the next read
// still goes (C20).
//  - not logged in (no usable Seller Centre page, a login redirect, mydata's "not login"): the run stops quietly,
//    nothing posted, no error; the next trigger tries again (C5);
//  - a passing failure (no answer, 429, 5xx, another 4xx, a body that is not JSON): the rest of the run is skipped,
//    nothing stops, the next day's run reads again (verify F2);
//  - a JSON answer of another shape (drift): nothing of it is posted, Juli hears it once through the drift report
//    (POST /v1/ingest/status: the server's `sc_read_log` drift row and drift flag), and that dataset waits until the
//    next VN day (spec C6: "nothing stored, one drift event, other datasets unaffected"; the spec names no stop for
//    the release, so the stop is the day's); the other dataset is untouched.
// The page call (the GET from the seller's /datacenter page with the session params it learned) is injected: the
// run is unit-tested with fakes. Its own storage key (`scAdvisor`); it never opens or closes a tab itself.

import { SC_ADVISOR_GAP_JITTER_MS, SC_ADVISOR_GAP_MS, SC_ADVISOR_MAX_PER_RUN, SC_COMPETING_DATASET, SC_TOP_KEYWORDS_DATASET } from "../config";
import { SC_ADVISOR_ENDPOINTS, type ScAdvisorEndpoint } from "../endpoints";
import {
  competingParams,
  competingVerdict,
  keywordsDue,
  pickDueItems,
  type ScAdvisorPlan,
  scAdvisorEnabled,
  type ScDueItem,
  scDriftDetail,
  scPostBody,
  type ScVerdict,
  topKeywordsVerdict,
  vnWeekOf,
} from "../advisor";
import type { Drift, IngestBody } from "../../../core/ingest/client";
import { gmt7Date } from "../../../core/time";
import { loadState, type Storage } from "./state";
import type { TickReport } from "./scheduler";

const STORAGE_KEY = "scAdvisor";
const LAST_READ_KEPT = 500;

/**
 * The page's answer to one advisor GET (`login`: the page answered with a login redirect), or why it could not be sent
 * (no logged-in Seller Centre page to send it from).
 */
export type ScCallResult = { status: number; body: unknown; login?: boolean } | "not_logged_in";

/** The advisor run's bookkeeping, under its own storage key. */
export interface ScAdvisorSchedule {
  lastRunDay?: string;
  lastRun?: { day: string; at: string; outcomes: Record<string, string> };
  /** Datasets that drifted today (reported once): not read again before the next VN day; the other goes on. */
  halted?: { day: string; datasets: Record<string, string> };
  /** Cạnh Tranh calls sent this VN day, across the day's runs (the per-day cap, verify F5). */
  daily?: { day: string; items: number };
  /** own itemid -> the VN day its read was stored (ok / empty / refused). */
  lastRead: Record<string, string>;
  /** The VN week (its Monday) of the last stored Top Từ Khóa read. */
  lastKeywordsWeek?: string;
}

export interface ScAdvisorDeps {
  storage: Storage;
  /** Juli's keyword answer (GET /v1/ingest/market/keywords) with the advisor fields; rejects or null when unavailable. */
  plan: (token: string) => Promise<ScAdvisorPlan | null>;
  /** One GET from the seller's Phân tích bán hàng page (session params added there). */
  call: (endpoint: ScAdvisorEndpoint, params: Record<string, string>) => Promise<ScCallResult>;
  sink: {
    /** POST /v1/ingest/shopee/<dataset>; rejects when it was not accepted. */
    post(token: string, dataset: string, body: IngestBody): Promise<void>;
    /** POST /v1/ingest/status (the server's report_drift): the drifted dataset, its endpoint and the field. */
    reportDrift(token: string, dataset: string, endpoint: string, drift: Drift): Promise<void>;
    reportTick(report: TickReport): Promise<void>;
  };
  /** Requests left of the shop's daily Seller Centre budget for reads; no call is sent without one. */
  budgetLeft: () => Promise<number>;
  /** 0.3.55: the advisor's second no-response today stopped it for the VN day (a data call lifts it). */
  stopped?: (day: string) => Promise<boolean>;
  /** The Seller Centre readers, the backfill or another market run hold the pace budget: do not start. */
  otherBusy: () => Promise<boolean>;
  version: string;
  now: () => number;
  random?: () => number;
  /** Waits between two calls (tests pass a no-op that records the pauses). */
  pause: (ms: number) => Promise<void>;
}

/** How one read ended. `stop:*` ends the run. */
type ReadEnd = "posted" | "empty" | "refused" | "post_failed" | "drift" | "stop:not_logged_in" | "stop:transient" | "stop:budget";

export class ScAdvisorScheduler {
  private lock: Promise<unknown> = Promise.resolve();

  constructor(private readonly deps: ScAdvisorDeps) {}

  private exclusive<T>(work: () => Promise<T>): Promise<T> {
    const next = this.lock.then(work, work);
    this.lock = next.catch(() => undefined);
    return next;
  }

  private async load(): Promise<ScAdvisorSchedule> {
    const raw = (await this.deps.storage.get([STORAGE_KEY]))[STORAGE_KEY] as ScAdvisorSchedule | undefined;
    return raw ?? { lastRead: {} };
  }

  private save(sched: ScAdvisorSchedule): Promise<void> {
    return this.deps.storage.set({ [STORAGE_KEY]: sched });
  }

  private gap(): number {
    return SC_ADVISOR_GAP_MS + Math.floor((this.deps.random ?? Math.random)() * SC_ADVISOR_GAP_JITTER_MS);
  }

  /** The daily run (the market alarm, a proven /datacenter session). Returns what happened, in a word. */
  tick(): Promise<string> {
    return this.exclusive(async () => {
      let sched = await this.load();
      const state = await loadState(this.deps.storage);
      if (!state.token) return "unpaired";
      if (state.consentBlocked) return "consent_required";
      const now = this.deps.now();
      const today = gmt7Date(Math.floor(now / 1000));
      if (sched.lastRunDay === today) return "done_today";
      const halted = sched.halted?.day === today ? sched.halted.datasets : {};
      if (halted[SC_TOP_KEYWORDS_DATASET] && halted[SC_COMPETING_DATASET]) return "stopped_today";
      if (await this.deps.stopped?.(today)) return "session_dead";
      if (await this.deps.otherBusy()) return "busy";
      if ((await this.deps.budgetLeft()) < 1) return "budget_spent"; // before the plan: no call to Juli for nothing
      let plan: ScAdvisorPlan | null = null;
      try {
        plan = await this.deps.plan(state.token.token);
      } catch {
        return "plan_failed"; // tried again at the next trigger
      }
      if (!plan || !scAdvisorEnabled(plan)) {
        await this.save({ ...sched, lastRunDay: today });
        return "disabled";
      }
      const usedToday = sched.daily?.day === today ? sched.daily.items : 0;
      const readKeywords = !halted[SC_TOP_KEYWORDS_DATASET] && keywordsDue(plan, sched.lastKeywordsWeek, today);
      const items = halted[SC_COMPETING_DATASET] ? [] : pickDueItems(plan, sched.lastRead, today, SC_ADVISOR_MAX_PER_RUN - usedToday);
      if (!readKeywords && items.length === 0) {
        await this.save({ ...sched, lastRunDay: today });
        return "nothing_to_do";
      }
      const token = state.token.token;
      const outcomes: Record<string, string> = {};
      let calls = 0;
      /** One read: budget, gap, the page call, then its post or report. The schedule is saved after every read. */
      const read = async (key: string, dataset: string, endpoint: ScAdvisorEndpoint, params: Record<string, string>, verdictOf: (status: number, body: unknown) => ScVerdict): Promise<ReadEnd> => {
        if ((await this.deps.budgetLeft()) < 1) return "stop:budget";
        if (calls > 0) await this.deps.pause(this.gap());
        calls += 1;
        if (endpoint === "competing") sched = { ...sched, daily: { day: today, items: (sched.daily?.day === today ? sched.daily.items : 0) + 1 } };
        const result = await this.deps.call(endpoint, params);
        const verdict: ScVerdict = result === "not_logged_in" || result.login ? { kind: "not_logged_in" } : verdictOf(result.status, result.body);
        const end = await this.handle(token, dataset, endpoint, verdict);
        outcomes[key] = verdict.kind === "drift" || verdict.kind === "transient" ? `${verdict.kind}:${verdict.reason}` : end;
        if (verdict.kind === "drift") {
          sched = { ...sched, halted: { day: today, datasets: { ...(sched.halted?.day === today ? sched.halted.datasets : {}), [dataset]: verdict.reason } } };
        }
        await this.save(sched);
        return end;
      };
      if (readKeywords) {
        const end = await read("top_keywords", SC_TOP_KEYWORDS_DATASET, "top_keywords", {}, topKeywordsVerdict);
        if (end.startsWith("stop:")) return this.stopRun(sched, today, outcomes, end);
        // stored (ok or empty): not again this VN week; a refused read is tried again on a later day (the server still lists it)
        if (end === "posted" || end === "empty") {
          sched = { ...sched, lastKeywordsWeek: vnWeekOf(today) };
          await this.save(sched);
        }
      }
      for (const [index, item] of items.entries()) {
        const end = await read(`competing_${index + 1}`, SC_COMPETING_DATASET, "competing", competingParams(item), (status, body) => competingVerdict(item, status, body));
        if (end.startsWith("stop:")) return this.stopRun(sched, today, outcomes, end);
        if (end === "drift") break; // the next answers are the same shape: no further Cạnh Tranh call today
        if (end === "posted" || end === "empty" || end === "refused") {
          sched = { ...sched, lastRead: trim({ ...sched.lastRead, [item.itemid]: today }) };
          await this.save(sched); // a worker that stops mid-run never reads an item twice
        }
      }
      const drifted = Object.values(outcomes).find((word) => word.startsWith("drift:"));
      return this.finish(sched, today, outcomes, drifted ? "drift" : "finished", drifted ? `error:sc_advisor:${drifted}` : undefined);
    });
  }

  /** Post a verdict's rows (ok, empty or refused marker), or report a drift; not logged in and transient post nothing. */
  private async handle(token: string, dataset: string, endpoint: ScAdvisorEndpoint, verdict: ScVerdict): Promise<ReadEnd> {
    if (verdict.kind === "not_logged_in") return "stop:not_logged_in";
    if (verdict.kind === "transient") return "stop:transient";
    if (verdict.kind === "drift") {
      // once per dataset per drift: the dataset is halted for the day right after this report
      await this.deps.sink.reportDrift(token, dataset, SC_ADVISOR_ENDPOINTS[endpoint], scDriftDetail(verdict)).catch(() => undefined);
      return "drift";
    }
    try {
      await this.deps.sink.post(token, dataset, scPostBody(verdict.rows, this.deps.now(), this.deps.version));
      return verdict.kind === "ok" ? "posted" : verdict.kind;
    } catch {
      return "post_failed"; // counted; the item stays due and is read on a later day
    }
  }

  /**
   * A run that cannot go on. Not logged in or no budget: nothing stored, no report, the next trigger tries again (no
   * lastRunDay; the day's cap still holds). A passing failure: the day's run ends here and the next day's run reads again.
   */
  private async stopRun(sched: ScAdvisorSchedule, today: string, outcomes: Record<string, string>, end: ReadEnd): Promise<string> {
    if (end === "stop:transient") return this.finish(sched, today, outcomes, "transient", "error:sc_advisor:transient");
    await this.save({ ...sched, lastRun: { day: today, at: new Date(this.deps.now()).toISOString(), outcomes } });
    return end === "stop:budget" ? "budget_spent" : "not_logged_in";
  }

  private async finish(sched: ScAdvisorSchedule, today: string, outcomes: Record<string, string>, result: string, head?: string): Promise<string> {
    const at = new Date(this.deps.now()).toISOString();
    await this.save({ ...sched, lastRunDay: today, lastRun: { day: today, at, outcomes } });
    const words = Object.values(outcomes);
    const counts = ["posted", "empty", "refused", "post_failed"].map((w) => `${w}=${words.filter((x) => x === w).length}`);
    const note = `${head ?? "done:sc_advisor"}|${counts.join(",")}`;
    // best effort, after the run is saved as ended: counts and reasons only, never an id or a keyword
    await this.deps.sink.reportTick({ kind: "run", trigger: "sc_advisor", result, day: today, at, outcomes: { sc_advisor: note } }).catch(() => undefined);
    return result;
  }
}

function trim(lastRead: Record<string, string>): Record<string, string> {
  return Object.fromEntries(Object.entries(lastRead).slice(-LAST_READ_KEPT));
}

export type { ScDueItem };

// -- the page call: the service worker asks an open Seller Centre tab's hook for one GET -----------------------

/** How long a page gets to answer one advisor read before the run treats the session as unusable. */
export const SC_ADVISOR_REPLY_TIMEOUT_MS = 45_000;

/** The page hook's reply, relayed by the content script as `{type: "advisor-result", ...}`. */
export interface ScAdvisorReply {
  id?: unknown;
  status?: unknown;
  http?: unknown;
  body?: unknown;
  /** The hook saw a login redirect (the answer came from a non-/api/ page). */
  login?: unknown;
}

export interface ScAdvisorRelayDeps {
  /** Ids of the open Seller Centre tabs (the hook answers only from Phân tích bán hàng with a learned session). */
  sellerCentreTabs: () => Promise<number[]>;
  send: (tabId: number, message: unknown) => Promise<unknown>;
  /** Counts one request against the shop's daily Seller Centre budget. */
  charge: () => Promise<void>;
  /** 0.3.55: a call that got no HTTP response is free; this tells the session stop (first = probe, second = stopped). */
  noResponse?: () => Promise<void>;
  later: (ms: number, fn: () => void) => void;
  newId: () => string;
}

/**
 * The advisor run's page call, like the backfill's day: sent to an open Seller Centre tab (`{type: "advisor"}`), answered
 * by the hook through the content script (`advisor-result`, matched by id). No tab, a tab that is not on a data page
 * with a session (`needs_data_page`), a send that fails or no answer in time: "not_logged_in" (the run skips quietly).
 */
export class ScAdvisorRelay {
  private readonly waiting = new Map<string, (reply: ScAdvisorReply | null) => void>();

  constructor(private readonly deps: ScAdvisorRelayDeps) {}

  async call(endpoint: ScAdvisorEndpoint, params: Record<string, string>): Promise<ScCallResult> {
    const tabs = await this.deps.sellerCentreTabs().catch(() => [] as number[]);
    for (const tabId of tabs) {
      const id = this.deps.newId();
      const answer = new Promise<ScAdvisorReply | null>((resolve) => {
        this.waiting.set(id, resolve);
        this.deps.later(SC_ADVISOR_REPLY_TIMEOUT_MS, () => this.settle(id, null));
      });
      try {
        await this.deps.send(tabId, { type: "advisor", request: { id, endpoint, params } });
      } catch {
        this.settle(id, null);
      }
      const reply = await answer;
      if (!reply || reply.status !== "done") continue; // this tab cannot read (not a data page, no session): try the next
      const http = typeof reply.http === "number" ? reply.http : 0;
      // 0.3.55: a call with no HTTP response (status 0) is free
      if (http === 0) await this.deps.noResponse?.().catch(() => undefined);
      else await this.deps.charge().catch(() => undefined);
      return { status: http, body: reply.body ?? null, ...(reply.login === true ? { login: true } : {}) };
    }
    return "not_logged_in";
  }

  /** The content script relayed the hook's reply. True when it answered a waiting call. */
  onResult(reply: ScAdvisorReply): boolean {
    return typeof reply.id === "string" && this.settle(reply.id, reply);
  }

  private settle(id: string, reply: ScAdvisorReply | null): boolean {
    const resolve = this.waiting.get(id);
    if (!resolve) return false;
    this.waiting.delete(id);
    resolve(reply);
    return true;
  }
}
