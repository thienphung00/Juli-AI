// 0.3.56 (t2-alarms, row i): the daily lanes' alarms keep their place across an update, and a start catches up.
//
// Chrome clears every alarm when the extension updates (chrome.alarms docs; on Chrome before 150 a browser
// restart can too). Before 0.3.56 a missing daily alarm was re-created with a FRESH random delay
// (market 150-270 min, SA 300-420, SA keyword 420-540, daily sync 30-120), so a seller whose Chrome sessions
// are shorter than that delay never saw the alarm fire, and nothing caught up at the next start.
// Here each lane's next due time is stored: a re-created alarm keeps the REMAINING delay to it (rolled forward by
// whole periods when it passed), and `catchUp`, at every start and heartbeat, runs a lane whose stored time has
// passed and whose day is still open (a missed fire is made up at the next start, never earlier).
// Chrome is injected, so it is unit-tested with fakes.

import type { Storage } from "./state";

/** Storage key: alarm name -> the stored next fire time (ms). */
export const LANE_ALARMS_KEY = "laneAlarms";

export interface LaneAlarmApi {
  get(name: string): Promise<{ scheduledTime: number } | undefined>;
  create(name: string, info: { when?: number; delayInMinutes?: number; periodInMinutes?: number }): Promise<void>;
}

/** A daily alarm: first fire `startMinutes` + up to `jitterMinutes` after it is first created, then every `periodMinutes`. */
export interface DailyAlarm {
  name: string;
  startMinutes: number;
  jitterMinutes: number;
  periodMinutes: number;
}

/**
 * A lane the start / heartbeat catch-up looks at: its daily alarm, whether its day is already closed (by any
 * trigger), its own cheap due check, and the work its alarm does.
 */
export interface CatchUpLane {
  name: string;
  alarm: DailyAlarm;
  done(): Promise<boolean>;
  due(): Promise<boolean>;
  run(): Promise<unknown>;
}

export interface LaneAlarmDeps {
  storage: Storage;
  alarms: LaneAlarmApi;
  now: () => number;
  random?: () => number;
}

export class LaneAlarms {
  private running: Promise<string[]> | undefined;

  constructor(private readonly deps: LaneAlarmDeps) {}

  private async stored(): Promise<Record<string, number>> {
    const raw = (await this.deps.storage.get([LANE_ALARMS_KEY]))[LANE_ALARMS_KEY];
    return raw && typeof raw === "object" ? (raw as Record<string, number>) : {};
  }

  private async store(name: string, at: number): Promise<void> {
    const all = await this.stored();
    if (all[name] === at) return;
    await this.deps.storage.set({ [LANE_ALARMS_KEY]: { ...all, [name]: at } });
  }

  /** The first time of the series `at + k * period` that is after now. */
  private ahead(at: number, periodMinutes: number): number {
    const now = this.deps.now();
    const period = periodMinutes * 60_000;
    return at > now || period <= 0 ? at : at + Math.ceil((now - at + 1) / period) * period;
  }

  /**
   * The alarm exists. The STORED time is the lane's next due time: it is set once (an existing alarm's time, or a
   * fresh start delay) and only `catchUp` moves it on, after the lane closed its day. A missing alarm (an update
   * cleared it) is created at that stored time, or the next one of its series after now. Returns the alarm's time.
   */
  async ensure(alarm: DailyAlarm): Promise<number> {
    const now = this.deps.now();
    const kept = (await this.stored())[alarm.name];
    const known = typeof kept === "number" && Number.isFinite(kept) ? kept : undefined;
    const existing = await this.deps.alarms.get(alarm.name);
    if (existing) {
      if (known === undefined) await this.store(alarm.name, existing.scheduledTime);
      return existing.scheduledTime;
    }
    const base = known ?? now + (alarm.startMinutes + Math.floor((this.deps.random ?? Math.random)() * alarm.jitterMinutes)) * 60_000;
    if (known === undefined) await this.store(alarm.name, base);
    const when = this.ahead(base, alarm.periodMinutes);
    await this.deps.alarms.create(alarm.name, { when, periodInMinutes: alarm.periodMinutes });
    return when;
  }

  /**
   * t2 F3: a lane runs only once its STORED due time has passed (a start before it runs nothing, whatever the lane's
   * own due() says); then only when its day is not closed yet and it is due. Once its day is closed (by this run,
   * its alarm or a manual sync) the stored time moves to the next one of its series. t2 F1: one catch-up at a time;
   * a second caller (two boots at once) shares the one in flight. Returns the names that ran.
   */
  catchUp(lanes: readonly CatchUpLane[]): Promise<string[]> {
    if (this.running) return this.running;
    this.running = this.runCatchUp(lanes).finally(() => {
      this.running = undefined;
    });
    return this.running;
  }

  private async runCatchUp(lanes: readonly CatchUpLane[]): Promise<string[]> {
    const ran: string[] = [];
    for (const lane of lanes) {
      const at = (await this.stored())[lane.alarm.name];
      if (typeof at !== "number" || at > this.deps.now()) continue;
      if (await lane.done().catch(() => false)) {
        await this.store(lane.alarm.name, this.ahead(at, lane.alarm.periodMinutes));
        continue;
      }
      if (!(await lane.due().catch(() => false))) continue;
      await lane.run().catch(() => undefined);
      ran.push(lane.name);
      if (await lane.done().catch(() => false)) await this.store(lane.alarm.name, this.ahead(at, lane.alarm.periodMinutes));
    }
    return ran;
  }
}
