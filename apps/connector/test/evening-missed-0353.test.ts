// Connector 0.3.53 (batch-1222-w4-sca-2 t2, D618): a missed evening pass is not dropped. Until 0.3.53 the evening pass
// (catch-up, then history) ran only if Chrome was open after 20:35 GMT+7 that same day: a start later that evening
// never asked for it (ReaderScheduler.due left it out) and the next day's tick only looked at the new day's evening.
// Now: a start later the same day runs it; the next morning it runs once AFTER that morning's main pass, never before
// it and never stacked (owner D640 b). Every value is synthetic.
import { describe, expect, it } from "vitest";
import { READER_PAGE_GAP_JITTER_MS, READER_PAGE_GAP_MS, type ReaderId } from "../src/platforms/shopee/config";
import type { ReadDays } from "../src/platforms/shopee/background/catchup";
import { READER_KICK_ALARM, ReaderScheduler, type SchedulerAlarms, type SchedulerTabs, type TickReport } from "../src/platforms/shopee/background/scheduler";
import { loadState } from "../src/platforms/shopee/background/state";

const SHOP = "5b0c1d2e-3f40-4a51-8b62-7c83d94e0a15";
const SC = "https://banhang.shopee.vn";
const T0 = Date.UTC(2026, 10, 3, 3, 0, 0); // 10:00 GMT+7
const DAY = "2026-11-03";
const NEXT = "2026-11-04";
const GAP = READER_PAGE_GAP_MS + READER_PAGE_GAP_JITTER_MS + 1;
const TOKEN = { token: "jci_x", token_id: "t1", shop_id: SHOP, platform: "shopee", expires_at: "2027-01-10T00:00:00Z", rotate_after: "2026-12-01T00:00:00Z" };

class MemoryStorage {
  data: Record<string, unknown> = {};
  async get(keys?: string | string[] | null) {
    const list = keys == null ? Object.keys(this.data) : Array.isArray(keys) ? keys : [keys];
    return Object.fromEntries(list.filter((k) => this.data[k] != null).map((k) => [k, this.data[k]]));
  }
  async set(items: Record<string, unknown>) {
    Object.assign(this.data, items);
  }
}

class FakeTabs implements SchedulerTabs {
  nextId = 100;
  opened: { id: number; url: string }[] = [];
  async open(url: string) {
    const id = this.nextId++;
    this.opened.push({ id, url });
    return id;
  }
  async close() {}
  async send() {}
  async inspect(tabId: number) {
    return { open: true, url: this.opened.find((t) => t.id === tabId)?.url };
  }
  get current() {
    return this.opened[this.opened.length - 1] as { id: number; url: string };
  }
}

class FakeAlarms implements SchedulerAlarms {
  active = new Map<string, unknown>();
  async create(name: string, info: unknown) {
    this.active.set(name, info);
  }
  async clear(name: string) {
    return this.active.delete(name);
  }
}

function v2Answer(extra: Partial<ReadDays> = {}): ReadDays {
  return { asOf: DAY, datasets: {}, contract: 2, alreadyFresh: [], role: "primary", ...extra };
}

function setup(options: { readers: readonly ReaderId[]; answer: ReadDays; stockRun?: boolean; now?: number }) {
  const storage = new MemoryStorage();
  const tabs = new FakeTabs();
  const alarms = new FakeAlarms();
  const ticks: TickReport[] = [];
  const queries: unknown[] = [];
  const clock = { now: options.now ?? T0 };
  const scheduler = new ReaderScheduler({
    storage,
    tabs,
    alarms,
    readers: options.readers,
    stockRun: options.stockRun ?? false,
    origin: SC,
    version: "0.3.42",
    now: () => clock.now,
    random: () => 0.5,
    backfillBusy: async () => false,
    sink: {
      async reportBlock() {},
      async reportTick(report) {
        ticks.push(report);
      },
      async readDays(query) {
        queries.push(query);
        return options.answer;
      },
      async postReader(job) {
        return { [job.id]: "posted" };
      },
    },
  });
  storage.data.token = TOKEN;
  const read = async () => (await loadState(storage)).readers;
  return { scheduler, storage, tabs, alarms, ticks, queries, clock, read };
}

async function drive(ctx: ReturnType<typeof setup>): Promise<void> {
  for (let n = 0; n < 60; n += 1) {
    const run = (await ctx.read())?.run;
    if (!run) return;
    if (run.current) {
      const tab = ctx.tabs.current;
      await ctx.scheduler.onTabReady(tab.id, tab.url);
      await ctx.scheduler.onResult(tab.id, { job: run.jobs[run.index]?.id, status: "done", responses: [] });
    } else {
      ctx.clock.now += GAP;
      await ctx.scheduler.tick();
    }
  }
}


const passesOf = (ticks: TickReport[]) => ticks.filter((t) => t.kind === "run").map((t) => t.trigger);

/** Day one: the main pass, then the second pass at 13:35, which arms the evening pass (20:48 with random 0.5). Chrome then closes. */
async function dayOneUntilEveningArmed() {
  const holes = { shop_traffic: ["2026-11-02", "2026-10-30", "2026-10-29", "2026-10-28", "2026-10-27", "2026-10-26", "2026-10-25"] };
  const ctx = setup({ readers: ["vouchers", "traffic"], answer: v2Answer({ datasets: holes }) });
  await ctx.scheduler.tick();
  await drive(ctx);
  ctx.clock.now = Date.UTC(2026, 10, 3, 6, 36, 0);
  await ctx.scheduler.tick({ trigger: "kick" });
  await drive(ctx);
  const evening = (await ctx.read())?.evening;
  expect(evening).toEqual({ day: DAY, at: Date.UTC(2026, 10, 3, 13, 48, 0) });
  // a browser restart clears the alarms: the evening kick is gone
  ctx.alarms.active.clear();
  return ctx;
}

describe("D618: a missed evening pass runs at the next start", () => {
  it("a start later the same evening asks for it and runs it", async () => {
    const ctx = await dayOneUntilEveningArmed();
    ctx.clock.now = Date.UTC(2026, 10, 3, 15, 0, 0); // 22:00 GMT+7, Chrome opened again
    expect(await ctx.scheduler.due()).toBe(true); // boot() kicks only when due() says so
    await ctx.scheduler.tick({ trigger: "kick" });
    expect((await ctx.read())?.run?.trigger).toBe("evening_pass");
    await drive(ctx);
    expect((await ctx.read())?.evening?.done).toBe(true);
    expect(await ctx.scheduler.due()).toBe(false);
  });

  it("the next morning: the main pass first, then the missed evening pass once, then the second pass at 13:35", async () => {
    const ctx = await dayOneUntilEveningArmed();
    ctx.clock.now = Date.UTC(2026, 10, 4, 3, 0, 0); // 10:00 GMT+7 the next day
    await ctx.scheduler.tick({ trigger: "daily_alarm" });
    const main = (await ctx.read())?.run;
    expect(main?.pass).toBe("main");
    expect(main?.day).toBe(NEXT);
    await drive(ctx);
    // the main pass's end kicks the missed evening pass soon, not at 13:35
    expect(await ctx.scheduler.due()).toBe(true);
    const kick = ctx.alarms.active.get(READER_KICK_ALARM) as { delayInMinutes?: number; when?: number };
    expect(kick.when === undefined || kick.when < Date.UTC(2026, 10, 4, 6, 0, 0)).toBe(true);
    ctx.clock.now += 2 * 60_000;
    await ctx.scheduler.tick({ trigger: "kick" });
    const evening = (await ctx.read())?.run;
    expect(evening?.trigger).toBe("evening_pass");
    expect(evening?.jobs.every((j) => j.lane === "catchup" || j.lane === "history")).toBe(true);
    await drive(ctx);
    const after = await ctx.read();
    expect(after?.evening).toMatchObject({ day: DAY, done: true });
    // never stacked: the next kick before 13:35 finds nothing to do, and the second pass's kick is back
    ctx.clock.now += 10 * 60_000;
    expect(await ctx.scheduler.tick({ trigger: "kick" })).toBe("done_today");
    expect((ctx.alarms.active.get(READER_KICK_ALARM) as { when?: number }).when).toBe(Date.UTC(2026, 10, 4, 6, 35, 0));
    ctx.clock.now = Date.UTC(2026, 10, 4, 6, 36, 0);
    await ctx.scheduler.tick({ trigger: "kick" });
    expect((await ctx.read())?.run?.trigger).toBe("second_pass");
    await drive(ctx);
    // today's own evening pass is armed as usual
    expect((await ctx.read())?.evening).toMatchObject({ day: NEXT });
    expect(passesOf(ctx.ticks)).toEqual(["daily", "second_pass", "daily", "evening_pass", "second_pass"]);
  });

  it("the next morning before the main pass: the missed evening pass does not run first", async () => {
    const ctx = await dayOneUntilEveningArmed();
    ctx.clock.now = Date.UTC(2026, 10, 4, 3, 0, 0);
    await ctx.scheduler.tick({ trigger: "kick" });
    expect((await ctx.read())?.run?.pass).toBe("main");
  });
});
