// batch 8 (Connector 0.3.40, A5): the run loop's self-heal on service-worker start / heartbeat poll.
// Harness copied from k1-scheduler-0338.test.ts (FakeAlarms gains `get`, like chrome.alarms.get).
import { describe, expect, it } from "vitest";
import { READER_PAGE_GAP_JITTER_MS, READER_PAGE_GAP_MS, READER_STALL_MS, type ReaderId } from "../src/platforms/shopee/config";
import type { ReadDays } from "../src/platforms/shopee/background/catchup";
import {
  READER_KICK_ALARM,
  READER_WATCHDOG_ALARM,
  ReaderScheduler,
  type SchedulerAlarms,
  type SchedulerTabs,
  type TickReport,
} from "../src/platforms/shopee/background/scheduler";
import { loadState } from "../src/platforms/shopee/background/state";
import type { ReaderJob, ReaderResponse } from "../src/platforms/shopee/reader";

const SHOP = "5b0c1d2e-3f40-4a51-8b62-7c83d94e0a15";
const SC = "https://banhang.shopee.vn";
// 2026-11-03 10:00 GMT+7
const T0 = Date.UTC(2026, 10, 3, 3, 0, 0);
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
  sent: { tabId: number; message: unknown }[] = [];
  async open(url: string) {
    const id = this.nextId++;
    this.opened.push({ id, url });
    return id;
  }
  async close() {}
  async send(tabId: number, message: unknown) {
    this.sent.push({ tabId, message });
  }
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
  async get(name: string) {
    return this.active.get(name);
  }
}

function v2Answer(extra: Partial<ReadDays> = {}): ReadDays {
  return { asOf: "2026-11-03", datasets: {}, contract: 2, alreadyFresh: [], role: "primary", ...extra };
}

function setup(options: { readers: readonly ReaderId[]; answer?: ReadDays | (() => ReadDays | undefined); now?: number; stockRun?: boolean }) {
  const storage = new MemoryStorage();
  const tabs = new FakeTabs();
  const alarms = new FakeAlarms();
  const posted: { job: ReaderJob & { budgetCut?: boolean }; responses: ReaderResponse[] }[] = [];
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
    version: "0.3.40",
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
        return typeof options.answer === "function" ? options.answer() : options.answer;
      },
      async postReader(job, responses) {
        posted.push({ job, responses });
        if (job.id === "order_income") return { order_income: "posted" };
        return { [job.id]: "posted" };
      },
    },
  });
  storage.data.token = TOKEN;
  const read = async () => (await loadState(storage)).readers;
  return { scheduler, storage, tabs, alarms, posted, ticks, queries, clock, read };
}

async function finishPage(ctx: ReturnType<typeof setup>, status = "done", responses: unknown[] = []): Promise<void> {
  const tab = ctx.tabs.current;
  const state = await ctx.read();
  const job = state?.run?.jobs[state.run.index ?? 0];
  await ctx.scheduler.onTabReady(tab.id, tab.url);
  await ctx.scheduler.onResult(tab.id, { job: job?.id, status, responses });
}

async function drive(ctx: ReturnType<typeof setup>): Promise<void> {
  for (let n = 0; n < 60; n += 1) {
    const run = (await ctx.read())?.run;
    if (!run) return;
    if (run.current) await finishPage(ctx);
    else {
      ctx.clock.now += GAP;
      await ctx.scheduler.tick();
    }
  }
}


const HOUR = 3_600_000;
const MINUTE = 60_000;

describe("heal: the run loop restarts itself (A5)", () => {
  it("the stall threshold is 26 h", () => {
    expect(READER_STALL_MS).toBe(26 * HOUR);
  });

  it("a run whose watchdog alarm was lost (browser restart) gets it back", async () => {
    const ctx = setup({ readers: ["vouchers", "health"], answer: v2Answer() });
    await ctx.scheduler.tick();
    expect((await ctx.read())?.run).toBeDefined();
    ctx.alarms.active.delete(READER_WATCHDOG_ALARM);
    expect(await ctx.scheduler.heal()).toBe("watchdog_restored");
    expect(ctx.alarms.active.has(READER_WATCHDOG_ALARM)).toBe(true);
    expect(await ctx.scheduler.heal()).toBe("running");
  });

  it("a run older than 3 h is finished as expired, so the next pass can start", async () => {
    const ctx = setup({ readers: ["vouchers", "health"], answer: v2Answer() });
    await ctx.scheduler.tick();
    ctx.alarms.active.clear();
    ctx.clock.now += 3 * HOUR + 1000;
    expect(await ctx.scheduler.heal()).toMatch(/^expired:/);
    expect((await ctx.read())?.run).toBeUndefined();
  });

  it("no page read for more than 26 h: today's pass is re-armed, a kick queued, Ops told once", async () => {
    const ctx = setup({ readers: ["vouchers", "health"], answer: v2Answer() });
    const since = T0 - 27 * HOUR;
    // heartbeats kept arriving the whole time (G6): the computer was on
    ctx.storage.data.readers = { adsDone: [], trafficDone: [], lastRunDay: "2026-11-03", readAt: { vouchers: since, health: since - HOUR }, beats: { first: since, last: T0 - 3 * MINUTE } };
    expect(await ctx.scheduler.heal()).toBe("stalled");
    const state = await ctx.read();
    expect(state?.lastRunDay).toBeUndefined();
    expect(state?.stall).toMatchObject({ since, day: "2026-11-03" });
    expect(ctx.alarms.active.has(READER_KICK_ALARM)).toBe(true);
    expect(ctx.ticks).toHaveLength(1);
    expect(ctx.ticks[0]).toMatchObject({ kind: "run", trigger: "stall", result: "blocked:stalled" });
    expect(ctx.ticks[0]?.outcomes?.scheduler).toBe(`blocked:stalled|since=${new Date(since).toISOString()}`);
    // a second heal the same day (the next heartbeat poll) does not report again
    expect(await ctx.scheduler.heal()).toBe("stall_known");
    expect(ctx.ticks).toHaveLength(1);
  });

  it("G6: the first beat after the computer was off for more than 26 h is not a stall; 26 h of live beats without a read is", async () => {
    const ctx = setup({ readers: ["vouchers"], answer: v2Answer() });
    // last read 40 h ago, last heartbeat 30 h ago: the computer was off (a weekend)
    ctx.storage.data.readers = { adsDone: [], trafficDone: [], readAt: { vouchers: T0 - 40 * HOUR }, beats: { first: T0 - 50 * HOUR, last: T0 - 30 * HOUR } };
    expect(await ctx.scheduler.heal()).toBe("ok");
    expect((await ctx.read())?.beats).toEqual({ first: T0, last: T0 });
    expect(ctx.ticks).toHaveLength(0);
    // it stays on, beating every 3 min, and still reads nothing: a stall once 26 h of beats have passed
    for (let i = 0; i < 26 * 20; i += 1) {
      ctx.clock.now += 3 * MINUTE;
      const result = await ctx.scheduler.heal();
      expect(result).toBe("ok");
    }
    ctx.clock.now += 3 * MINUTE;
    expect(await ctx.scheduler.heal()).toBe("stalled");
    expect(ctx.ticks.filter((t) => t.result === "blocked:stalled")).toHaveLength(1);
  });

  it("G8: one Flash Sale pass per run: the fresh traffic job gets it, a catch-up traffic job does not", async () => {
    const ctx = setup({
      readers: ["vouchers", "traffic"],
      answer: v2Answer({ datasets: { shop_traffic: ["2026-11-02", "2026-10-30", "2026-10-29"] } }),
    });
    await ctx.scheduler.tick();
    await drive(ctx);
    // 0.3.42 (R2-2): the catch-up traffic job runs in the second pass (13:35 GMT+7)
    ctx.clock.now = Date.UTC(2026, 10, 3, 6, 36, 0);
    await ctx.scheduler.tick({ trigger: "kick" });
    await drive(ctx);
    const traffic = ctx.tabs.sent
      .map((s) => (s.message as { type?: string; job?: { id?: string; days?: string[]; flash?: boolean } }))
      .filter((m) => m.type === "reader-job" && m.job?.id === "traffic")
      .map((m) => [m.job?.days, m.job?.flash]);
    expect(traffic).toEqual([
      [["2026-11-02"], undefined],
      [["2026-10-29", "2026-10-30"], false],
    ]);
  });

  it("a fresh read, a standby and a never-read install are not stalls", async () => {
    const fresh = setup({ readers: ["vouchers"], answer: v2Answer() });
    fresh.storage.data.readers = { adsDone: [], trafficDone: [], readAt: { vouchers: T0 - 25 * HOUR } };
    expect(await fresh.scheduler.heal()).toBe("ok");
    const standby = setup({ readers: ["vouchers"], answer: v2Answer() });
    standby.storage.data.readers = { adsDone: [], trafficDone: [], readAt: { vouchers: T0 - 40 * HOUR }, role: { day: "2026-11-03", role: "standby" } };
    expect(await standby.scheduler.heal()).toBe("idle");
    const never = setup({ readers: ["vouchers"], answer: v2Answer() });
    expect(await never.scheduler.heal()).toBe("idle");
    for (const ctx of [fresh, standby, never]) expect(ctx.ticks).toHaveLength(0);
  });

  it("the first run that reads a page after a stall reports scheduler done:recovered, once", async () => {
    const ctx = setup({ readers: ["vouchers", "health"], answer: v2Answer() });
    const since = T0 - 30 * HOUR;
    ctx.storage.data.readers = { adsDone: [], trafficDone: [], readAt: { vouchers: since }, beats: { first: since, last: T0 - 3 * MINUTE } };
    expect(await ctx.scheduler.heal()).toBe("stalled");
    await ctx.scheduler.tick();
    await drive(ctx);
    const recovered = ctx.ticks.filter((t) => t.outcomes?.scheduler === "done:recovered");
    expect(recovered).toHaveLength(1);
    expect((await ctx.read())?.stall?.recovered).toBe(true);
  });
});
