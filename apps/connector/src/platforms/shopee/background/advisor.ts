// The Seller Centre advisor run, "Quân Sư Bán Hàng" (SCA-C1, Connector 0.3.53; spec G-1221-sc-advisor v1 §6.3).
// Once a day, on the market run's alarm (the same daily alarm family, after the Seller Centre readers), the Connector
// asks Juli's keyword answer which own products are due (`sc_due_items`) and whether Top Từ Khóa is due this VN week
// (`sc_keywords_due`), then sends the reads one at a time with a paced, jittered gap: Top Từ Khóa first (one call), then
// at most SC_ADVISOR_MAX_PER_RUN Cạnh Tranh calls. Each answer is posted as read (`sc_top_keywords` /
// `sc_competing_products`): rows, or one marker row for a refused or empty read; the next read still goes (C20).
//  - not logged in (no usable Seller Centre page, mydata's "not login"): the run stops quietly, nothing posted, no
//    error; the next alarm tries again (C5);
//  - an answer of another shape (drift): nothing is posted, the reader stops for this Connector version and Juli is
//    told once (C6); the other datasets are untouched.
// The page call (the GET from the seller's /datacenter page with the session params it learned) is injected: the
// run is unit-tested with fakes. Its own storage key (`scAdvisor`); it never opens or closes a tab itself.

import { SC_ADVISOR_GAP_JITTER_MS, SC_ADVISOR_GAP_MS, SC_COMPETING_DATASET, SC_TOP_KEYWORDS_DATASET } from "../config";
import type { ScAdvisorEndpoint } from "../endpoints";
import {
  competingParams,
  competingVerdict,
  keywordsDue,
  pickDueItems,
  type ScAdvisorPlan,
  scAdvisorEnabled,
  type ScDueItem,
  scPostBody,
  type ScVerdict,
  topKeywordsVerdict,
  vnWeekOf,
} from "../advisor";
import type { IngestBody } from "../../../core/ingest/client";
import { gmt7Date } from "../../../core/time";
import { loadState, type Storage } from "./state";
import type { TickReport } from "./scheduler";

const STORAGE_KEY = "scAdvisor";
const LAST_READ_KEPT = 500;

/** The page's answer to one advisor GET, or why it could not be sent (no logged-in Seller Centre page to send it from). */
export type ScCallResult = { status: number; body: unknown } | "not_logged_in";

/** The advisor run's bookkeeping, under its own storage key. */
export interface ScAdvisorSchedule {
  lastRunDay?: string;
  lastRun?: { day: string; at: string; outcomes: Record<string, string> };
  /** Datasets stopped on an answer of another shape, for this Connector version only (reported once); the other goes on. */
  stopped?: { version: string; at: string; datasets: Record<string, string> };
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
    reportTick(report: TickReport): Promise<void>;
  };
  /** The Seller Centre readers, the backfill or another market run hold the pace budget: do not start. */
  otherBusy: () => Promise<boolean>;
  version: string;
  now: () => number;
  random?: () => number;
  /** Waits between two calls (tests pass a no-op that records the pauses). */
  pause: (ms: number) => Promise<void>;
}

type ReadOutcome = "posted" | "post_failed" | "not_logged_in" | "drift";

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

  /** The daily run (the market alarm). Returns what happened, in a word (the tick's result). */
  tick(): Promise<string> {
    return this.exclusive(async () => {
      let sched = await this.load();
      const state = await loadState(this.deps.storage);
      if (!state.token) return "unpaired";
      if (state.consentBlocked) return "consent_required";
      const halted = sched.stopped?.version === this.deps.version ? sched.stopped.datasets : {};
      if (halted[SC_TOP_KEYWORDS_DATASET] && halted[SC_COMPETING_DATASET]) return "stopped";
      const now = this.deps.now();
      const today = gmt7Date(Math.floor(now / 1000));
      if (sched.lastRunDay === today) return "done_today";
      if (await this.deps.otherBusy()) return "busy";
      let plan: ScAdvisorPlan | null = null;
      try {
        plan = await this.deps.plan(state.token.token);
      } catch {
        return "plan_failed"; // tried again at the next alarm
      }
      if (!plan || !scAdvisorEnabled(plan)) {
        await this.save({ ...sched, lastRunDay: today });
        return "disabled";
      }
      const readKeywords = !halted[SC_TOP_KEYWORDS_DATASET] && keywordsDue(plan, sched.lastKeywordsWeek, today);
      const items = halted[SC_COMPETING_DATASET] ? [] : pickDueItems(plan, sched.lastRead, today);
      if (!readKeywords && items.length === 0) {
        await this.save({ ...sched, lastRunDay: today });
        return "nothing_to_do";
      }
      const token = state.token.token;
      const outcomes: Record<string, string> = {};
      let calls = 0;
      const beforeCall = async () => {
        if (calls > 0) await this.deps.pause(this.gap());
        calls += 1;
      };
      if (readKeywords) {
        await beforeCall();
        const result = await this.deps.call("top_keywords", {});
        const verdict = result === "not_logged_in" ? ({ kind: "not_logged_in" } as const) : topKeywordsVerdict(result.status, result.body);
        const outcome = await this.handle(token, SC_TOP_KEYWORDS_DATASET, verdict);
        outcomes.top_keywords = verdict.kind === "drift" ? `drift:${verdict.reason}` : outcomeWord(verdict, outcome);
        if (outcome === "not_logged_in") return this.quietStop(sched, today, outcomes);
        if (verdict.kind === "drift") sched = this.stopDataset(sched, SC_TOP_KEYWORDS_DATASET, verdict.reason);
        // stored (ok or empty): not again this VN week; a refused read is tried again on a later day (the server still lists it)
        if (outcome === "posted" && verdict.kind !== "refused") sched = { ...sched, lastKeywordsWeek: vnWeekOf(today) };
        await this.save(sched);
      }
      for (const [index, item] of items.entries()) {
        await beforeCall();
        const result = await this.deps.call("competing", competingParams(item));
        const verdict = result === "not_logged_in" ? ({ kind: "not_logged_in" } as const) : competingVerdict(item, result.status, result.body);
        const outcome = await this.handle(token, SC_COMPETING_DATASET, verdict);
        outcomes[`competing_${index + 1}`] = verdict.kind === "drift" ? `drift:${verdict.reason}` : outcomeWord(verdict, outcome);
        if (outcome === "not_logged_in") return this.quietStop(sched, today, outcomes);
        if (verdict.kind === "drift") {
          // the next answers are the same shape: no further Cạnh Tranh call this version
          sched = this.stopDataset(sched, SC_COMPETING_DATASET, verdict.reason);
          await this.save(sched);
          break;
        }
        if (outcome === "posted") sched = { ...sched, lastRead: trim({ ...sched.lastRead, [item.itemid]: today }) };
        await this.save(sched); // progress kept per read: a worker that stops mid-run never reads an item twice
      }
      const drifted = Object.values(outcomes).find((word) => word.startsWith("drift:"));
      return drifted ? this.finish(sched, today, outcomes, "drift", `error:sc_advisor:${drifted}`) : this.finish(sched, today, outcomes, "finished");
    });
  }

  /** Post a verdict's rows (ok, empty or refused marker); drift and not-logged-in post nothing. */
  private async handle(token: string, dataset: string, verdict: ScVerdict): Promise<ReadOutcome> {
    if (verdict.kind === "not_logged_in") return "not_logged_in";
    if (verdict.kind === "drift") return "drift";
    try {
      await this.deps.sink.post(token, dataset, scPostBody(verdict.rows, this.deps.now(), this.deps.version));
      return "posted";
    } catch {
      return "post_failed"; // counted; the item stays due and is read on a later day
    }
  }

  /** Not logged in: nothing stored, no error to the seller; the next alarm tries again (no lastRunDay). */
  private async quietStop(sched: ScAdvisorSchedule, today: string, outcomes: Record<string, string>): Promise<string> {
    await this.save({ ...sched, lastRun: { day: today, at: new Date(this.deps.now()).toISOString(), outcomes } });
    return "not_logged_in";
  }

  /** Drift: that dataset stops for this version (Juli hears it once, in this run's report); nothing of the answer is posted. */
  private stopDataset(sched: ScAdvisorSchedule, dataset: string, reason: string): ScAdvisorSchedule {
    const before = sched.stopped?.version === this.deps.version ? sched.stopped.datasets : {};
    return { ...sched, stopped: { version: this.deps.version, at: new Date(this.deps.now()).toISOString(), datasets: { ...before, [dataset]: reason } } };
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

function outcomeWord(verdict: ScVerdict, outcome: ReadOutcome): string {
  if (outcome !== "posted") return outcome;
  return verdict.kind === "ok" ? "posted" : verdict.kind; // empty | refused (their marker row was posted)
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
}

export interface ScAdvisorRelayDeps {
  /** Ids of the open Seller Centre tabs (the hook answers only from Phân tích bán hàng with a learned session). */
  sellerCentreTabs: () => Promise<number[]>;
  send: (tabId: number, message: unknown) => Promise<unknown>;
  /** Counts one request against the shop's daily Seller Centre budget. */
  charge: () => Promise<void>;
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
      await this.deps.charge().catch(() => undefined);
      return { status: typeof reply.http === "number" ? reply.http : 0, body: reply.body ?? null };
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
