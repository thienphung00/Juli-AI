// batch 9 round 2 (Connector 0.3.42, D417): R2-2 the passes' lanes (main = fresh only; second = catch-up; evening
// 20:35 GMT+7 = catch-up + history), R2-3 the re-balanced fresh caps (sum pinned), R2-4 the shop's read lease
// (`skip_reads`: no reader request on this computer, fills still run; `others_used` counts against the one budget).
import { describe, expect, it } from "vitest";
import { DAILY_REQUEST_BUDGET, FILL_REQUEST_RESERVE, READER_PAGE_LOAD_COST } from "../src/core/config";
import {
  CATCHUP_TURN_CAP,
  EVENING_PASS_JITTER_MINUTES,
  EVENING_PASS_MINUTE_GMT7,
  FRESH_LANE_AFFILIATE_CAP,
  FRESH_LANE_CAPS,
  READER_PAGE_GAP_JITTER_MS,
  READER_PAGE_GAP_MS,
  SECOND_PASS_RESERVE,
  STOCK_LANE_MAX_REQUESTS,
  type ReaderId,
} from "../src/platforms/shopee/config";
import { parseReadDays, type ReadDays } from "../src/platforms/shopee/background/catchup";
import {
  eveningStartAt,
  passJobs,
  READER_KICK_ALARM,
  ReaderScheduler,
  type SchedulerAlarms,
  type SchedulerTabs,
  type TickReport,
} from "../src/platforms/shopee/background/scheduler";
import {
  addRequests,
  backfillRequestsLeft,
  loadState,
  noteOthersUsed,
  readerRequestsLeft,
  readsSkipped,
  requestsLeft,
} from "../src/platforms/shopee/background/state";
import { FillJobs } from "../src/platforms/shopee/background/fill-jobs";
import { Connector } from "../src/platforms/shopee/background/connector";
import { GatewayClient } from "../src/platforms/shopee/ingest/client";
import type { PlannedJob } from "../src/platforms/shopee/background/state";
import { gmt7Date } from "../src/core/time";
import { voucherJob } from "./fill-job-helpers";

const SHOP = "5b0c1d2e-3f40-4a51-8b62-7c83d94e0a15";
const SC = "https://banhang.shopee.vn";
const T0 = Date.UTC(2026, 10, 3, 3, 0, 0); // 10:00 GMT+7
const DAY = "2026-11-03";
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

const lanesOf = (jobs: readonly PlannedJob[] | undefined) => (jobs ?? []).map((j) => `${j.id}:${j.lane ?? "fresh"}`);

// -- R2-2 ------------------------------------------------------------------------------------------

describe("R2-2: which lanes each pass reads", () => {
  const fresh: PlannedJob[] = [{ id: "vouchers" }, { id: "traffic", days: ["2026-11-02"] }];
  const catchup: PlannedJob[] = [{ id: "traffic", days: ["2026-10-29"] }];
  const history: PlannedJob[] = [{ id: "ads", historyDays: ["2026-08-01"] }];

  it("main = fresh only; second = the unfinished pages, then catch-up; evening = catch-up, then history", () => {
    expect(lanesOf(passJobs("main", fresh, catchup, history))).toEqual(["vouchers:fresh", "traffic:fresh"]);
    expect(lanesOf(passJobs("second", [{ id: "vouchers" }], catchup, history))).toEqual(["vouchers:second", "traffic:catchup"]);
    expect(lanesOf(passJobs("evening", fresh, catchup, history))).toEqual(["traffic:catchup", "ads:history"]);
  });

  it("the evening pass starts at 20:35 GMT+7 plus 0-25 minutes of jitter", () => {
    expect(EVENING_PASS_MINUTE_GMT7).toBe(20 * 60 + 35);
    expect(eveningStartAt(DAY, 0)).toBe(Date.UTC(2026, 10, 3, 13, 35, 0));
    expect(eveningStartAt(DAY, 0.999)).toBe(Date.UTC(2026, 10, 3, 13, 35 + EVENING_PASS_JITTER_MINUTES, 0));
  });

  it("main (fresh) -> second at 13:35 (catch-up) -> evening at 20:35 (catch-up left); each pass tells Juli its lanes", async () => {
    const holes = { shop_traffic: ["2026-11-02", "2026-10-30", "2026-10-29"] };
    const ctx = setup({ readers: ["vouchers", "traffic"], answer: v2Answer({ datasets: holes }) });
    await ctx.scheduler.tick();
    expect(lanesOf((await ctx.read())?.run?.jobs)).toEqual(["vouchers:fresh", "traffic:fresh"]);
    await drive(ctx);
    expect((await ctx.read())?.second).toMatchObject({ day: DAY, at: Date.UTC(2026, 10, 3, 6, 35, 0) });
    ctx.clock.now = Date.UTC(2026, 10, 3, 6, 36, 0);
    await ctx.scheduler.tick({ trigger: "kick" });
    expect(lanesOf((await ctx.read())?.run?.jobs)).toEqual(["traffic:catchup"]);
    await drive(ctx);
    // the second pass's end arms the evening pass (random 0.5 -> floor(0.5 * 26) = 13 minutes of jitter)
    const evening = (await ctx.read())?.evening;
    expect(evening).toEqual({ day: DAY, at: Date.UTC(2026, 10, 3, 13, 48, 0) });
    expect((ctx.alarms.active.get(READER_KICK_ALARM) as { when: number }).when).toBe(evening?.at);
    ctx.clock.now = (evening?.at ?? 0) + 60_000;
    await ctx.scheduler.tick({ trigger: "kick" });
    const run = (await ctx.read())?.run;
    expect(run?.trigger).toBe("evening_pass");
    expect(run?.jobs.every((j) => j.lane === "catchup" || j.lane === "history")).toBe(true);
    await drive(ctx);
    expect((await ctx.read())?.evening?.done).toBe(true);
    const passes = ctx.ticks.filter((t) => t.kind === "run").map((t) => [t.v2?.pass, t.v2?.budget?.lanes.fresh ?? 0, t.v2?.budget?.lanes.catchup ?? 0]);
    expect(passes.map((p) => p[0])).toEqual(["main", "second", "evening"]);
    // the main pass charged nothing to catch-up; the second pass did
    expect(passes[0]?.[2]).toBe(0);
    expect(Number(passes[1]?.[2])).toBeGreaterThan(0);
    // and the evening one runs once: the next kick finds the day done
    ctx.clock.now += 60 * 60_000;
    expect(await ctx.scheduler.tick({ trigger: "kick" })).toBe("done_today");
  });

  it("a main pass with no fresh page still arms the second pass, so the day's catch-up is read", async () => {
    const ctx = setup({ readers: ["traffic"], answer: v2Answer({ datasets: { shop_traffic: ["2026-10-30"] }, alreadyFresh: ["shop_traffic", "traffic_overview", "product_overview", "promotion_daily", "flash_sale"] }) });
    expect(await ctx.scheduler.tick()).toBe("nothing_to_do");
    expect(ctx.tabs.opened).toEqual([]);
    expect((await ctx.read())?.second).toEqual({ day: DAY, at: Date.UTC(2026, 10, 3, 6, 35, 0) });
    ctx.clock.now = Date.UTC(2026, 10, 3, 6, 36, 0);
    await ctx.scheduler.tick({ trigger: "kick" });
    expect(lanesOf((await ctx.read())?.run?.jobs)).toEqual(["traffic:catchup"]);
  });
});

describe("R2-2: the passes of one day share the one 800 budget", () => {
  async function dayOfPasses(startUsed: number, othersUsed?: number) {
    const holes = { shop_traffic: ["2026-11-02", "2026-10-30", "2026-10-29", "2026-10-28", "2026-10-27"] };
    const ctx = setup({ readers: ["vouchers", "traffic", "ads", "products"], answer: v2Answer({ datasets: holes, ...(othersUsed !== undefined ? { othersUsed } : {}) }) });
    ctx.storage.data.budget = { day: DAY, used: startUsed };
    await ctx.scheduler.tick();
    await drive(ctx);
    for (const at of [Date.UTC(2026, 10, 3, 6, 36, 0), Date.UTC(2026, 10, 3, 14, 5, 0)]) {
      ctx.clock.now = at;
      await ctx.scheduler.tick({ trigger: "kick" });
      await drive(ctx);
    }
    const budget = (await loadState(ctx.storage)).budget;
    const runs = ctx.ticks.filter((t) => t.kind === "run").map((t) => ({ pass: t.v2?.pass, used: t.v2?.budget?.used ?? 0 }));
    return { used: budget?.used ?? 0, others: budget?.others ?? 0, runs, opened: ctx.tabs.opened.length };
  }

  it("main + second + evening never take the day past 800 (each pass reads what the earlier ones left)", async () => {
    const roomy = await dayOfPasses(0);
    expect(roomy.runs.map((r) => r.pass)).toEqual(["main", "second", "evening"]);
    expect(roomy.used).toBeGreaterThan(0);
    expect(roomy.used).toBeLessThanOrEqual(DAILY_REQUEST_BUDGET);
    // a day already 700 in: the readers keep the fill reserve back, so the passes stop before 800 - 60
    const tight = await dayOfPasses(700);
    expect(tight.used).toBeLessThanOrEqual(DAILY_REQUEST_BUDGET - FILL_REQUEST_RESERVE);
    expect(tight.opened).toBeLessThan(roomy.opened);
    expect(Math.max(...tight.runs.map((r) => r.used), tight.used)).toBeLessThanOrEqual(DAILY_REQUEST_BUDGET);
  });

  it("with the shop's other computers' spend: this computer's reads + theirs stay inside 800", async () => {
    const shared = await dayOfPasses(0, 680);
    expect(shared.others).toBe(680);
    expect(shared.used + shared.others).toBeLessThanOrEqual(DAILY_REQUEST_BUDGET);
    // 800 - 680 - 60 = 60 left for reads: at most a few page loads
    expect(shared.used).toBeLessThanOrEqual(DAILY_REQUEST_BUDGET - 680 - FILL_REQUEST_RESERVE + READER_PAGE_LOAD_COST);
  });
});

// -- R2-3 ------------------------------------------------------------------------------------------

describe("R2-3: the re-balanced lanes keep the one 800 budget", () => {
  const freshTotal = Object.values(FRESH_LANE_CAPS).reduce((a, b) => a + (b ?? 0), 0) + FRESH_LANE_AFFILIATE_CAP;

  it("the fresh caps plus the affiliate cap stay 515: item_traffic and affiliate got what orders / order_income never used", () => {
    expect(freshTotal).toBe(515);
    expect([FRESH_LANE_CAPS.item_traffic, FRESH_LANE_AFFILIATE_CAP, FRESH_LANE_CAPS.orders, FRESH_LANE_CAPS.order_income]).toEqual([70, 100, 40, 85]);
  });

  it("fresh + stock + second-pass hold + fill reserve leave catch-up at least one full turn of the 800", () => {
    expect(DAILY_REQUEST_BUDGET).toBe(800);
    expect([FILL_REQUEST_RESERVE, SECOND_PASS_RESERVE]).toEqual([60, 40]);
    const fixed = freshTotal + STOCK_LANE_MAX_REQUESTS + SECOND_PASS_RESERVE + FILL_REQUEST_RESERVE;
    expect(fixed).toBe(665);
    expect(DAILY_REQUEST_BUDGET - fixed).toBeGreaterThanOrEqual(CATCHUP_TURN_CAP);
  });
});

// -- R2-4 ------------------------------------------------------------------------------------------

describe("R2-4: the shop's read lease", () => {
  it("parses skip_reads / others_used (bounded) only from a v2 answer", () => {
    const parsed = parseReadDays({ as_of: DAY, datasets: {}, contract: 2, skip_reads: true, others_used: 9000, role: "standby", takeover_at: "2026-11-03T06:00:00+00:00" }, DAY);
    expect(parsed).toMatchObject({ skipReads: true, othersUsed: 800, takeoverAt: Date.UTC(2026, 10, 3, 6, 0, 0) });
    const old = parseReadDays({ as_of: DAY, datasets: {}, skip_reads: true, others_used: 5 }, DAY);
    expect(old?.skipReads).toBeUndefined();
    expect(old?.othersUsed).toBeUndefined();
  });

  it("skip_reads: no reader page opens on any pass (main, manual, stock), a kick at takeover_at, fills still run", async () => {
    const until = Date.UTC(2026, 10, 3, 6, 0, 0);
    const answer = v2Answer({ skipReads: true, role: "standby", takeoverAt: until });
    const ctx = setup({ readers: ["vouchers", "products"], answer, stockRun: true });
    expect(await ctx.scheduler.tick()).toBe("skip_reads"); // the stock run asks first
    expect(await ctx.scheduler.tick({ manual: true })).toBe("skip_reads");
    expect(ctx.tabs.opened).toEqual([]);
    expect((await ctx.read())?.lease).toEqual({ day: DAY, skip: true, until });
    expect(ctx.alarms.active.get(READER_KICK_ALARM)).toEqual({ delayInMinutes: 180 });
    expect(ctx.ticks.filter((t) => t.kind === "run")).toEqual([]);
    // the fill-job runner of the same computer opens its page: the lease is about reads only
    const opened: string[] = [];
    const fills = new FillJobs({
      storage: ctx.storage,
      client: { fillJobs: async () => ({ enabled: true, jobs: [voucherJob()], commands: [] }), fillJobReport: async () => ({}) },
      now: () => ctx.clock.now,
      tabs: {
        openPage: async (url) => {
          opened.push(url);
          return 41;
        },
        inspect: async () => ({ open: true }),
      },
      busy: async () => false,
      halt: async () => {},
    });
    expect(await fills.poll()).toBe("opened");
    expect(opened).toHaveLength(1);
  });

  it("the holder reads with what the shop's other computers left; fills keep this computer's own count", async () => {
    const ctx = setup({ readers: ["vouchers"], answer: v2Answer({ othersUsed: 300 }) });
    await ctx.scheduler.tick();
    const state = await loadState(ctx.storage);
    const opened = READER_PAGE_LOAD_COST; // the run's first page is open
    expect(state.budget).toEqual({ day: DAY, used: opened, others: 300, bySpender: { readers: opened } }); // 0.3.55: the spender is tallied
    expect(requestsLeft(state, DAY)).toBe(800 - opened); // fills
    expect(readerRequestsLeft(state, DAY)).toBe(800 - opened - 300 - FILL_REQUEST_RESERVE);
    expect(backfillRequestsLeft(state, DAY)).toBe(800 - opened - 300 - 250);
    // a request charged later keeps the others' count; the run report says this computer's own spend only
    await addRequests(ctx.storage, DAY, 15);
    expect((await loadState(ctx.storage)).budget).toEqual({ day: DAY, used: opened + 15, others: 300, bySpender: { readers: opened } });
    await drive(ctx);
    const tick = ctx.ticks.find((t) => t.kind === "run");
    expect(tick?.v2?.budget?.used).toBe((await loadState(ctx.storage)).budget?.used);
    expect(tick?.v2?.budget?.used).toBeLessThan(300);
  });

  it("noteOthersUsed bounds the count and a new day starts at 0", async () => {
    const storage = new MemoryStorage();
    await noteOthersUsed(storage, DAY, 5000);
    expect((await loadState(storage)).budget).toEqual({ day: DAY, used: 0, others: 800 });
    const tomorrow = gmt7Date(Math.floor(T0 / 1000) + 86_400);
    expect(readerRequestsLeft(await loadState(storage), tomorrow)).toBe(800 - FILL_REQUEST_RESERVE);
  });

  it("readsSkipped: only today's skip, and only until the holder's silence deadline", () => {
    const until = T0 + 60_000;
    const readers = { lease: { day: DAY, skip: true, until } };
    expect(readsSkipped({ readers }, DAY, T0)).toBe(true);
    expect(readsSkipped({ readers }, DAY, until)).toBe(false);
    expect(readsSkipped({ readers }, "2026-11-04", T0)).toBe(false);
    expect(readsSkipped({ readers: { lease: { day: DAY, skip: false } } }, DAY, T0)).toBe(false);
    expect(readsSkipped({ readers: { lease: { day: DAY, skip: true } } }, DAY, T0)).toBe(true);
    expect(readsSkipped({}, DAY, T0)).toBe(false);
  });

  it("skip_reads also holds the daily sync and the 30-day backfill: no Seller Centre request leaves this computer", async () => {
    const run = async (lease: { day: string; skip: boolean; until?: number } | undefined) => {
      const storage = new MemoryStorage();
      storage.data.token = TOKEN;
      if (lease) storage.data.readers = { lease };
      const sent: unknown[] = [];
      const connector = new Connector({
        storage,
        client: new GatewayClient(async () => new Response("{}")),
        tabs: { sellerCentreTabs: async () => [7], send: async (_id, message) => void sent.push(message) },
        version: "0.3.42",
        now: () => T0,
      });
      return { sync: await connector.dailySync(), backfill: await connector.backfillStep(), sent: sent.length };
    };
    expect(await run({ day: DAY, skip: true, until: T0 + 3 * 3_600_000 })).toEqual({ sync: "skip_reads", backfill: "skip_reads", sent: 0 });
    // the holder (or a computer whose holder went silent) syncs and backfills as before
    expect(await run({ day: DAY, skip: false })).toEqual({ sync: "requested", backfill: "requested", sent: 2 });
    expect(await run({ day: DAY, skip: true, until: T0 - 1 })).toEqual({ sync: "requested", backfill: "requested", sent: 2 });
  });
});
