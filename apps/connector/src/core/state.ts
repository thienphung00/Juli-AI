// What the Connector core keeps in chrome.storage.local, whatever the platform: the storage
// shape, the shared daily request budget and the fill-job runner's bookkeeping. A platform's own
// bookkeeping (its readers, backfill, ...) is the platform pack's (platforms/<id>/background/state).

import { DAILY_REQUEST_BUDGET, HOLE_REREAD_RESERVE, TODAY_REQUEST_RESERVE } from "./config";
import type { TokenInfo } from "./ingest/client";

export interface Storage {
  get(keys?: string | string[] | null): Promise<Record<string, unknown>>;
  set(items: Record<string, unknown>): Promise<void>;
}

/** The fill-job runner's bookkeeping. At most one page is open for a job at a time. */
export interface FillJobsState {
  active?: { id: string; tabId?: number; openedAt: number; counted: boolean; closeWhenDone?: boolean };
  /** Jobs this browser already opened by itself (never again by the poll; the person re-opens). */
  autoOpened: string[];
  lastPoll?: { at: string; status: string };
  /** The last Juli command this browser ran ("Đối chiếu ngay"), and the one still to acknowledge. */
  lastCommand?: string;
  doneCommand?: string;
  /** 0.3.27: the platform's anti-bot page showed on a job tab: no job page opens before this (ms). */
  pausedUntil?: number;
  /** 0.3.27 (contract C): read-backs handed to the readers, by job id, and when (ms). */
  readbacks?: Record<string, number>;
  /** batch-1123-a2 C-K1: served jobs that did not parse, already reported failed (last 50). */
  malformed?: string[];
}

/** The shared daily request budget's counter. */
export interface RequestBudget {
  day: string;
  used: number;
  /**
   * 0.3.42 (R2-4, D417): the requests the shop's OTHER computers reported today (the read-days answer's
   * `others_used`). Reads (readers, backfill) count it against the one shop budget; fills never do.
   */
  others?: number;
  /** 0.3.55: what each spender charged today (sync, backfill, readers, stock, advisor, fill): a burn is attributable. */
  bySpender?: Record<string, number>;
}

/** Requests this computer may still send today (the budget resets with the GMT+7 day). Fills use this one. */
export function requestsLeft(state: Pick<CoreState, "budget">, day: string): number {
  const used = state.budget?.day === day ? state.budget.used : 0;
  return Math.max(0, DAILY_REQUEST_BUDGET - used);
}

/** 0.3.42 (D417): what is left of the shop's one daily budget for reads: this computer's left minus the others' spend. */
export function sharedRequestsLeft(state: Pick<CoreState, "budget">, day: string): number {
  const others = state.budget?.day === day ? (state.budget.others ?? 0) : 0;
  return Math.max(0, requestsLeft(state, day) - others);
}

/**
 * 0.3.55: the hole-day re-read's own reserve. Held back from the lower-value spenders until today's catch-up
 * `shop_totals` job has run (`holeReread.day === day`); the catch-up job itself never subtracts it.
 */
export function holeRereadHold(state: Pick<CoreState, "holeReread">, day: string): number {
  return state.holeReread?.day === day ? 0 : HOLE_REREAD_RESERVE;
}

/** What a lower-value spender (sync, stock, advisor, fills) may still spend: its left minus the hole-day reserve. */
export function spenderRequestsLeft(state: Pick<CoreState, "budget" | "holeReread">, day: string): number {
  return Math.max(0, requestsLeft(state, day) - holeRereadHold(state, day));
}

/** What the 30-day backfill may still spend today: the budget minus the share reserved for today's readers. */
export function backfillRequestsLeft(state: Pick<CoreState, "budget">, day: string): number {
  return Math.max(0, sharedRequestsLeft(state, day) - TODAY_REQUEST_RESERVE);
}

/** Count `count` more requests today. Read-modify-write: sync, backfill and the scheduler never overlap. */
export async function addRequests(storage: Storage, day: string, count: number, spender?: string): Promise<void> {
  if (count <= 0) return;
  const raw = (await storage.get(["budget"])) as Partial<CoreState>;
  const same = raw.budget?.day === day;
  const used = same ? (raw.budget as RequestBudget).used : 0;
  const others = same ? raw.budget?.others : undefined;
  const by = { ...(same ? raw.budget?.bySpender : undefined) };
  if (spender) by[spender] = (by[spender] ?? 0) + count;
  await saveState(storage, { budget: { day, used: used + count, ...(others ? { others } : {}), ...(Object.keys(by).length > 0 ? { bySpender: by } : {}) } });
}

/**
 * 0.3.55: give back requests charged before their answer was known (a page load that never answered, a request with no
 * HTTP response). Never below 0; the spender's tally goes down with it.
 */
export async function refundRequests(storage: Storage, day: string, count: number, spender?: string): Promise<void> {
  if (count <= 0) return;
  const raw = (await storage.get(["budget"])) as Partial<CoreState>;
  if (raw.budget?.day !== day) return;
  const used = Math.max(0, raw.budget.used - count);
  const by = { ...raw.budget.bySpender };
  if (spender && by[spender] !== undefined) by[spender] = Math.max(0, (by[spender] as number) - count);
  await saveState(storage, {
    budget: { day, used, ...(raw.budget.others ? { others: raw.budget.others } : {}), ...(Object.keys(by).length > 0 ? { bySpender: by } : {}) },
  });
}

/** 0.3.42 (D417): keep the others' spend the read-days answer named for `day` (0..DAILY_REQUEST_BUDGET). */
export async function noteOthersUsed(storage: Storage, day: string, others: number): Promise<void> {
  const raw = (await storage.get(["budget"])) as Partial<CoreState>;
  const used = raw.budget?.day === day ? raw.budget.used : 0;
  const clean = Math.max(0, Math.min(DAILY_REQUEST_BUDGET, Math.floor(others)));
  const by = raw.budget?.day === day ? raw.budget.bySpender : undefined;
  await saveState(storage, { budget: { day, used, ...(clean > 0 ? { others: clean } : {}), ...(by ? { bySpender: by } : {}) } });
}

export async function saveState(storage: Storage, patch: Record<string, unknown>): Promise<void> {
  const clean: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(patch)) clean[key] = value ?? null;
  await storage.set(clean);
}

/** The keys the core reads (a platform's own state carries more). */
export interface CoreState {
  token?: TokenInfo;
  /** Juli answered 403 consent_required: nothing is sent until the seller retries or pairs again. */
  consentBlocked?: { at: string };
  /** A CAPTCHA / login wall / rate-limit stop of the shop's readers: nothing opens before `until`. */
  readers?: { blocked?: { until: number } };
  budget?: RequestBudget;
  fill?: FillJobsState;
  /** 0.3.55: the VN day on which the hole-day re-read ran (or had nothing to read): its reserve is released. */
  holeReread?: { day: string };
}

export async function loadCoreState(storage: Storage): Promise<CoreState> {
  const raw = (await storage.get(["token", "consentBlocked", "readers", "budget", "fill", "holeReread"])) as Partial<CoreState>;
  return { token: raw.token, consentBlocked: raw.consentBlocked, readers: raw.readers, budget: raw.budget, fill: raw.fill, holeReread: raw.holeReread };
}
