// 0.3.56 (t2-alarms, row i): the daily lanes' alarms keep their place across an update, and a start catches up.
//
// Chrome clears every alarm when the extension updates (chrome.alarms docs; on Chrome before 150 a browser
// restart can too). Before 0.3.56 a missing daily alarm was re-created with a FRESH random delay
// (market 150-270 min, SA 300-420, SA keyword 420-540, daily sync 30-120), so a seller whose Chrome sessions
// are shorter than that delay never saw the alarm fire, and nothing caught up at the next start.
// Here each lane's next fire time is stored: a re-created alarm keeps the REMAINING delay to it (rolled forward by
// whole periods when it passed), and `catchUp` runs every lane whose own `due()` says it is due, at every start
// and heartbeat. Chrome is injected, so it is unit-tested with fakes.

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

/** A lane the start / heartbeat catch-up looks at: its own cheap due check and the work its alarm does. */
export interface CatchUpLane {
  name: string;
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

  /**
   * The alarm exists. An existing one is kept (its time is stored); a missing one is created at the stored next
   * time, rolled forward by whole periods past now; with nothing stored, at a fresh start delay. Returns its time.
   */
  async ensure(alarm: DailyAlarm): Promise<number> {
    const now = this.deps.now();
    const existing = await this.deps.alarms.get(alarm.name);
    if (existing) {
      await this.store(alarm.name, existing.scheduledTime);
      return existing.scheduledTime;
    }
    const period = alarm.periodMinutes * 60_000;
    const kept = (await this.stored())[alarm.name];
    let when: number;
    if (typeof kept === "number" && Number.isFinite(kept) && period > 0) {
      when = kept;
      if (when <= now) when += Math.ceil((now - when + 1) / period) * period;
    } else {
      when = now + (alarm.startMinutes + Math.floor((this.deps.random ?? Math.random)() * alarm.jitterMinutes)) * 60_000;
    }
    await this.store(alarm.name, when);
    await this.deps.alarms.create(alarm.name, { when, periodInMinutes: alarm.periodMinutes });
    return when;
  }

  /** Every lane that is due runs its alarm's work, one after the other. Returns the names that ran. */
  async catchUp(lanes: readonly CatchUpLane[]): Promise<string[]> {
    const ran: string[] = [];
    for (const lane of lanes) {
      const due = await lane.due().catch(() => false);
      if (!due) continue;
      await lane.run().catch(() => undefined);
      ran.push(lane.name);
    }
    return ran;
  }
}
