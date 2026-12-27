// 0.3.55 (GAP-failed-page-loads-charged): a spender that sends requests to Seller Centre (the daily sync, the backfill, the
// readers, the advisor) meets "no HTTP response" (status 0). Failed requests cost nothing, so the budget is no longer
// the last brake: the FIRST no-response of a spender is answered with ONE probe (the same request again); the SECOND
// stops the spender for the rest of the VN day. The stop is stored (survives a service-worker restart) and keyed by the
// VN day, so a new day starts clean. A data call that proves the session lifts it, at most SPENDER_LIFT_MAX_PER_DAY times.

import { SPENDER_LIFT_MAX_PER_DAY } from "./config";
import type { Storage } from "./state";

export type Spender = "sync" | "backfill" | "readers" | "stock" | "advisor" | "fill";

export interface SpenderStop {
  day: string;
  /** No-responses seen today since the last lift (1 = the probe is out). */
  failures: number;
  /** When the second no-response stopped the spender (ISO). */
  deadAt?: string;
  /** How often a data call lifted the stop today. */
  lifts: number;
  /** The `session_dead` report went out (once per spender and VN day). */
  reported?: boolean;
}

export type SpenderStops = Partial<Record<Spender, SpenderStop>>;

async function load(storage: Storage): Promise<SpenderStops> {
  const raw = (await storage.get(["spenderStops"])) as { spenderStops?: SpenderStops };
  return raw.spenderStops ?? {};
}

async function save(storage: Storage, stops: SpenderStops): Promise<void> {
  await storage.set({ spenderStops: stops });
}

const today = (stop: SpenderStop | undefined, day: string): SpenderStop | undefined => (stop?.day === day ? stop : undefined);

/** True when the spender is stopped for `day` (its second no-response happened and no data call lifted it). */
export async function stoppedToday(storage: Storage, spender: Spender, day: string): Promise<boolean> {
  return today((await load(storage))[spender], day)?.deadAt !== undefined;
}

export type NoResponseVerdict = "probe" | "stopped";

/**
 * A no-response of `spender` (never counted against the budget). The first one is the probe: the caller sends ONE
 * request again. The second stops the spender for `day`.
 */
export async function noteNoResponse(storage: Storage, spender: Spender, day: string, at: string): Promise<NoResponseVerdict> {
  const stops = await load(storage);
  const old = today(stops[spender], day);
  const failures = (old?.failures ?? 0) + 1;
  const stop: SpenderStop = { day, failures, lifts: old?.lifts ?? 0, ...(old?.reported ? { reported: true } : {}) };
  if (failures >= 2) stop.deadAt = at;
  await save(storage, { ...stops, [spender]: stop });
  return failures >= 2 ? "stopped" : "probe";
}

/** A response came back (or the page proved the session): the failure count starts again. */
export async function noteResponse(storage: Storage, spender: Spender, day: string): Promise<void> {
  const stops = await load(storage);
  const old = today(stops[spender], day);
  if (!old || (old.failures === 0 && old.deadAt === undefined)) return;
  if (old.deadAt !== undefined) return; // a stopped spender is lifted only by liftOnSession
  await save(storage, { ...stops, [spender]: { ...old, failures: 0 } });
}

/** A data call proved the session: lift every stopped spender (at most SPENDER_LIFT_MAX_PER_DAY lifts a day each). */
export async function liftOnSession(storage: Storage, day: string): Promise<Spender[]> {
  const stops = await load(storage);
  const lifted: Spender[] = [];
  const next: SpenderStops = { ...stops };
  for (const key of Object.keys(stops) as Spender[]) {
    const stop = today(stops[key], day);
    if (!stop || stop.deadAt === undefined || stop.lifts >= SPENDER_LIFT_MAX_PER_DAY) continue;
    next[key] = { day, failures: 0, lifts: stop.lifts + 1, ...(stop.reported ? { reported: true } : {}) };
    lifted.push(key);
  }
  if (lifted.length > 0) await save(storage, next);
  return lifted;
}

/** The `session_dead` report of a stopped spender goes out once per VN day: true the first time it is asked. */
export async function takeReport(storage: Storage, spender: Spender, day: string): Promise<boolean> {
  const stops = await load(storage);
  const stop = today(stops[spender], day);
  if (!stop || stop.deadAt === undefined || stop.reported) return false;
  await save(storage, { ...stops, [spender]: { ...stop, reported: true } });
  return true;
}

/** How many no-responses of `spender` stand today (1 = the probe is due). */
export async function failuresToday(storage: Storage, spender: Spender, day: string): Promise<number> {
  const stop = today((await load(storage))[spender], day);
  return stop && stop.deadAt === undefined ? stop.failures : 0;
}
