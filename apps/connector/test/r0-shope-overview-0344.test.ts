// R0-shope-overview (Connector 0.3.44): shop totals (shop_overview) of every missing day are read first in the run (C1-C3),
// a manual sync met by a busy backfill is kept and run after it (C2), a manual rerun keeps the order list (C4), the popup
// names the missing days (C5). Made-up days and ids only.
import { describe, expect, it } from "vitest";
import { parseReadDays, shopTotalsDays, totalsFirst, type ReadDays } from "../src/platforms/shopee/background/catchup";
import { ReaderScheduler, type SchedulerAlarms, type SchedulerTabs, type TickReport } from "../src/platforms/shopee/background/scheduler";
import { loadState } from "../src/platforms/shopee/background/state";
import { READER_PAGE_GAP_JITTER_MS, READER_PAGE_GAP_MS, type ReaderId } from "../src/platforms/shopee/config";
import { missingTotalsLine, pageRows, tickResultLabel, syncGuidance } from "../src/platforms/shopee/popup/guide";
import type { ReaderJob, ReaderResponse } from "../src/platforms/shopee/reader";

const SHOP = "5b0c1d2e-3f40-4a51-8b62-7c83d94e0a15";
const SC = "https://banhang.shopee.vn";
const TODAY = "2026-11-03";
const T0 = Date.UTC(2026, 10, 3, 3, 0, 0); // 2026-11-03 10:00 GMT+7
const GAP = READER_PAGE_GAP_MS + READER_PAGE_GAP_JITTER_MS + 1;
const TOKEN = { token: "jci_x", token_id: "t1", shop_id: SHOP, platform: "shopee", expires_at: "2027-01-10T00:00:00Z", rotate_after: "2026-12-01T00:00:00Z" };

class MemoryStorage {
  data: Record<string, unknown> = {};
  async get(keys?: string | string[] | null) {
    const list = keys == null ? Object.keys(this.data) : Array.isArray(keys) ? keys : [keys];
    return Object.fromEntries(list.filter((k) => this.data[k] != null).map((k) => [k, this.data[k]]));
  }
  async set(items: Record<string, unknown>) {
    Object.assign(this.data, JSON.parse(JSON.stringify(items)));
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

// the answer as the sink hands it over: freshness.reread_days already folded into datasets by parseReadDays
function v2Answer(raw: { missing?: Record<string, string[]>; reread?: Record<string, string[]> }): ReadDays {
  const datasets = Object.fromEntries(Object.entries(raw.missing ?? {}).map(([k, v]) => [k, { missing: v }]));
  const freshness = Object.fromEntries(Object.entries(raw.reread ?? {}).map(([k, v]) => [k, { reread_days: v }]));
  return parseReadDays({ as_of: TODAY, datasets, contract: 2, already_fresh: [], role: "primary", freshness }, TODAY) as ReadDays;
}

function setup(options: { readers: readonly ReaderId[]; answer: ReadDays; busy?: { on: boolean }; used?: number; asks?: { pass?: string; blocked?: readonly string[] }[] }) {
  const storage = new MemoryStorage();
  const tabs = new FakeTabs();
  const alarms = new FakeAlarms();
  const posted: ReaderJob[] = [];
  const ticks: TickReport[] = [];
  const clock = { now: T0 };
  const busy = options.busy ?? { on: false };
  const make = () => new ReaderScheduler({
    storage,
    tabs,
    alarms,
    readers: options.readers,
    stockRun: false,
    origin: SC,
    version: "0.3.44",
    now: () => clock.now,
    random: () => 0.5,
    backfillBusy: async () => busy.on,
    sink: {
      async reportBlock() {},
      async reportTick(report) {
        ticks.push(report);
      },
      async readDays(query) {
        options.asks?.push({ pass: query?.pass, blocked: query?.blocked });
        return options.answer;
      },
      async postReader(job: ReaderJob, _responses: ReaderResponse[]) {
        posted.push(job);
        return { [job.id]: "posted" };
      },
    },
  });
  const scheduler = make();
  storage.data.token = TOKEN;
  if (options.used !== undefined) storage.data.budget = { day: TODAY, used: options.used };
  const read = async () => (await loadState(storage)).readers;
  return { scheduler, make, storage, tabs, alarms, posted, ticks, clock, read, busy };
}
type Ctx = ReturnType<typeof setup>;

async function finishPage(ctx: Ctx): Promise<void> {
  const tab = ctx.tabs.current;
  const job = (await ctx.read())?.run?.jobs[(await ctx.read())?.run?.index ?? 0];
  await ctx.scheduler.onTabReady(tab.id, tab.url);
  await ctx.scheduler.onResult(tab.id, { job: job?.id, status: "done", responses: [] });
}
async function drive(ctx: Ctx): Promise<void> {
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

const HOLES = ["2026-10-30", "2026-11-01"];

describe("C1-C3: one shop_totals job over every missing day, first in the run", () => {
  it("a day the server lists only in freshness.reread_days (zero stored totals, early read) is read by shop_totals in the same sync, before item pages, with a short budget", async () => {
    // 800 - 60 used: only a little room is left, item_lists' 60-request turn would not fit
    const ctx = setup({ readers: ["item_lists", "shop_totals"], answer: v2Answer({ reread: { shop_overview: HOLES }, missing: { item_performance: ["2026-10-20"] } }), used: 0 });
    await ctx.scheduler.tick();
    await drive(ctx);
    // the day's budget is nearly spent: 40 requests above the fill reserve
    ctx.storage.data.budget = { day: TODAY, used: 700 };
    ctx.clock.now += GAP;
    const result = await ctx.scheduler.tick({ manual: true });
    expect(result).not.toBe("done_today");
    const run = (await ctx.read())?.run;
    expect(run?.jobs[0]?.id).toBe("shop_totals");
    const totalsDays = (run?.jobs ?? []).filter((j) => j.id === "shop_totals").flatMap((j) => j.days ?? []);
    expect(totalsDays).toEqual(expect.arrayContaining(HOLES));
  });

  it("C3: the job covers yesterday AND every missing day, not only yesterday", async () => {
    const ctx = setup({ readers: ["shop_totals"], answer: v2Answer({ missing: { shop_overview: HOLES } }) });
    await ctx.scheduler.tick();
    const run = (await ctx.read())?.run;
    const totals = (run?.jobs ?? []).filter((j) => j.id === "shop_totals");
    // yesterday on its fresh lane (as 0.3.43), the missing days on one catch-up job
    expect(totals.flatMap((j) => j.days ?? []).sort()).toEqual(["2026-10-30", "2026-11-01", "2026-11-02"]);
    expect(run?.jobs.every((j) => j.id === "shop_totals")).toBe(true);
  });

  it("short budget (about 45 requests left): the main pass still reads yesterday's shop totals, as 0.3.43 did", async () => {
    const ctx = setup({ readers: ["shop_totals"], answer: v2Answer({ missing: { shop_overview: HOLES } }), used: 695 });
    await ctx.scheduler.tick();
    const run = (await ctx.read())?.run;
    const fresh = (run?.jobs ?? []).filter((j) => j.id === "shop_totals" && j.lane !== "catchup");
    expect(fresh.flatMap((j) => j.days ?? [])).toContain("2026-11-02");
  });

  it("missing days that get no room are recorded as waiting_budget, not dropped quietly", async () => {
    // so little room that not even a page load fits: nothing reads, the day waits
    const ctx = setup({ readers: ["shop_totals"], answer: v2Answer({ missing: { shop_overview: HOLES } }), used: 785 });
    await ctx.scheduler.tick();
    const st = await ctx.read();
    const outcome = st?.run?.outcomes?.shop_totals ?? st?.lastRun?.outcomes?.shop_totals;
    expect(outcome).toBe("waiting_budget");
  });

  it("C2: shop_totals leads the manual rerun, ahead of the item/traffic pages that have days", async () => {
    const ctx = setup({ readers: ["traffic", "shop_totals"], answer: v2Answer({ missing: { shop_overview: HOLES, traffic_overview: ["2026-10-31"] } }) });
    await ctx.scheduler.tick();
    await drive(ctx);
    ctx.clock.now += GAP;
    // second run of the day, the seller's: new holes appear
    await ctx.scheduler.tick({ manual: true });
    const run = (await ctx.read())?.run;
    expect(run?.jobs[0]?.id).toBe("shop_totals");
  });

  it("shopTotalsDays: oldest first, notAvailable and read-today days left out, cut to what the room affords", () => {
    expect(shopTotalsDays({ planned: ["2026-11-02"], holes: ["2026-10-29", "2026-10-30", "2026-10-31"], notAvailable: { "2026-10-29": "refused:x" }, readToday: ["2026-10-31"], room: 100 })).toEqual(["2026-10-30", "2026-11-02"]);
    expect(shopTotalsDays({ holes: ["2026-10-29", "2026-10-30", "2026-10-31"], room: 12 })).toEqual(["2026-10-29", "2026-10-30"]);
    expect(shopTotalsDays({ holes: ["2026-10-29"], room: 10 })).toEqual([]);
    expect(totalsFirst([{ id: "a" }, { id: "shop_totals" }, { id: "b" }]).map((j) => j.id)).toEqual(["shop_totals", "a", "b"]);
  });
});

describe("C2: a manual Đồng bộ met by a busy backfill is queued, not dropped", () => {
  it("is kept in storage (survives a worker restart), then runs once after the backfill, through the normal start", async () => {
    const busy = { on: false };
    const ctx = setup({ readers: ["shop_totals"], answer: v2Answer({ missing: { shop_overview: HOLES } }), busy });
    await ctx.scheduler.tick();
    await drive(ctx);
    expect((await ctx.read())?.lastRunDay).toBe(TODAY);
    // a backfill day is in flight: the seller presses Đồng bộ
    busy.on = true;
    ctx.clock.now += GAP;
    expect(await ctx.scheduler.tick({ manual: true })).toBe("backfill_busy");
    const kept = await ctx.read();
    expect(kept?.manualPending?.day).toBe(TODAY);
    expect(ctx.alarms.active.has("juli-reader-kick")).toBe(true);
    // the worker restarts: a new scheduler on the same storage still knows
    const again = ctx.make();
    busy.on = false;
    ctx.clock.now += GAP;
    const result = await again.tick({ trigger: "kick" });
    expect(result).not.toBe("done_today");
    const run = (await ctx.read())?.run;
    expect(run?.pass).toBe("manual");
    expect(run?.jobs[0]?.id).toBe("shop_totals");
    expect((await ctx.read())?.manualPending).toBeUndefined();
  });

  it("does not bypass the daily budget: with the day's budget spent the queued sync ends and is dropped without a run", async () => {
    const busy = { on: false };
    const ctx = setup({ readers: ["shop_totals"], answer: v2Answer({ missing: { shop_overview: HOLES } }), busy });
    await ctx.scheduler.tick();
    await drive(ctx);
    busy.on = true;
    expect(await ctx.scheduler.tick({ manual: true })).toBe("backfill_busy");
    busy.on = false;
    ctx.storage.data.budget = { day: TODAY, used: 800 };
    expect(await ctx.scheduler.tick({ trigger: "kick" })).toBe("budget_spent_today");
    const s = await ctx.read();
    expect(s?.run).toBeUndefined();
    expect(s?.manualPending).toBeUndefined();
  });

  it("a Đồng bộ pressed while a run is going is queued for after it", async () => {
    const ctx = setup({ readers: ["shop_totals", "vouchers"], answer: v2Answer({ missing: { shop_overview: HOLES } }) });
    await ctx.scheduler.tick();
    expect((await ctx.read())?.run).toBeDefined();
    await ctx.scheduler.tick({ manual: true });
    expect((await ctx.read())?.manualPending?.day).toBe(TODAY);
    await drive(ctx);
    expect(ctx.alarms.active.has("juli-reader-kick")).toBe(true);
  });
});

describe("R0-sync-outcome-visible: every Đồng bộ that reads nothing tells Juli why", () => {
  const skipsOf = (ctx: Ctx) => ctx.ticks.filter((t) => t.kind === "skip" && t.trigger.startsWith("manual"));

  it("a press met by a busy backfill reports the outcome and that it is queued, on every press (no once-a-day cut)", async () => {
    const busy = { on: false };
    const ctx = setup({ readers: ["shop_totals"], answer: v2Answer({ missing: { shop_overview: HOLES } }), busy });
    await ctx.scheduler.tick();
    await drive(ctx);
    busy.on = true;
    ctx.ticks.length = 0;
    expect(await ctx.scheduler.tick({ manual: true })).toBe("backfill_busy");
    ctx.clock.now += GAP;
    expect(await ctx.scheduler.tick({ manual: true })).toBe("backfill_busy");
    const skips = skipsOf(ctx);
    expect(skips).toHaveLength(2);
    expect(skips[0]).toMatchObject({ result: "backfill_busy", outcomes: { manual: "queued" } });
  });

  it("a press whose queued run then ends on the spent budget reports budget_spent_today (not a skip the server never sees)", async () => {
    const busy = { on: false };
    const ctx = setup({ readers: ["shop_totals"], answer: v2Answer({ missing: { shop_overview: HOLES } }), busy });
    await ctx.scheduler.tick();
    await drive(ctx);
    busy.on = true;
    await ctx.scheduler.tick({ manual: true });
    busy.on = false;
    ctx.storage.data.budget = { day: TODAY, used: 800 };
    ctx.ticks.length = 0;
    expect(await ctx.scheduler.tick({ trigger: "kick" })).toBe("budget_spent_today");
    expect(ctx.ticks.filter((t) => t.kind === "skip")).toEqual([
      expect.objectContaining({ result: "budget_spent_today", outcomes: { manual: "not_run" } }),
    ]);
  });

  it("a press while a run is going reports run_running and that it is queued", async () => {
    const ctx = setup({ readers: ["shop_totals", "vouchers"], answer: v2Answer({ missing: { shop_overview: HOLES } }) });
    await ctx.scheduler.tick();
    ctx.ticks.length = 0;
    await ctx.scheduler.tick({ manual: true });
    expect(skipsOf(ctx)).toEqual([expect.objectContaining({ trigger: "manual", result: "run_running", outcomes: { manual: "queued" } })]);
  });

  it("a press that starts a run sends no skip (its run report says how it went)", async () => {
    const ctx = setup({ readers: ["shop_totals"], answer: v2Answer({ missing: { shop_overview: HOLES } }) });
    await ctx.scheduler.tick();
    await drive(ctx);
    ctx.ticks.length = 0;
    ctx.clock.now += GAP;
    await ctx.scheduler.tick({ manual: true });
    await drive(ctx);
    expect(skipsOf(ctx)).toEqual([]);
    expect(ctx.ticks.some((t) => t.kind === "run")).toBe(true);
  });
});

describe("C4: a manual rerun keeps reading the order list", () => {
  it("orders (and order_income) stay in the manual rerun after the day's orders were read", async () => {
    const ctx = setup({ readers: ["orders", "order_income", "shop_totals"], answer: v2Answer({ missing: { shop_overview: HOLES } }) });
    await ctx.scheduler.tick();
    await drive(ctx);
    const s = await ctx.read();
    ctx.storage.data.readers = { ...s, ordersDay: TODAY, incomeDay: TODAY, lastRunDay: TODAY };
    ctx.clock.now += GAP;
    await ctx.scheduler.tick({ manual: true });
    const ids = ((await ctx.read())?.run?.jobs ?? []).map((j) => j.id);
    expect(ids).toContain("orders");
    expect(ids).toContain("order_income");
    expect(ids[0]).toBe("shop_totals");
  });
});

describe("C5: the popup names the days the shop totals still miss", () => {
  const readers = { holes: { day: TODAY, datasets: { shop_overview: ["2026-10-30", "2026-11-01"] } }, adsDone: [] } as never;
  it("Còn thiếu: dd/mm, dd/mm on the shop_totals row only", () => {
    expect(missingTotalsLine(readers)).toBe("Còn thiếu: 30/10, 01/11");
    const rows = pageRows(readers, ["shop_totals", "vouchers"]);
    expect(rows[0]?.missing).toBe("Còn thiếu: 30/10, 01/11");
    expect(rows[1]?.missing).toBeUndefined();
  });
  it("days read today are not listed; nothing missing = no line", () => {
    const done = { holes: { day: TODAY, datasets: { shop_overview: ["2026-10-30", "2026-11-01"] } }, readToday: { day: TODAY, datasets: { shop_overview: ["2026-10-30"] } }, adsDone: [] } as never;
    expect(missingTotalsLine(done)).toBe("Còn thiếu: 01/11");
    expect(missingTotalsLine({ holes: { day: TODAY, datasets: {} }, adsDone: [] } as never)).toBeNull();
    expect(missingTotalsLine(undefined)).toBeNull();
  });
});

describe("a password wall of today's earlier run does not outlive the seller's press (0.3.44)", () => {
  const walled = async (asks: { pass?: string; blocked?: readonly string[] }[], extra: Record<string, unknown> = {}) => {
    const ctx = setup({ readers: ["shop_totals"], answer: v2Answer({ missing: { shop_overview: HOLES } }), asks });
    await ctx.scheduler.tick();
    await drive(ctx);
    // today's run ended on a password re-check; the seller has since cleared it on the PC
    const sched = (await loadState(ctx.storage)).readers;
    ctx.storage.data.readers = { ...sched, blocked: undefined, run: undefined, lastRun: { ...sched?.lastRun, day: TODAY, outcomes: { shop_totals: "blocked:password_recheck" } }, ...extra };
    asks.length = 0;
    return ctx;
  };

  it("a manual press asks without blocked=datacenter", async () => {
    const asks: { pass?: string; blocked?: readonly string[] }[] = [];
    const ctx = await walled(asks);
    ctx.clock.now += GAP;
    await ctx.scheduler.tick({ manual: true });
    const ask = asks.find((a) => a.pass === "manual");
    expect(ask).toBeDefined();
    expect(ask?.blocked ?? []).toEqual([]);
  });

  it("a scheduled pass still sends the wall of today's run", async () => {
    const asks: { pass?: string; blocked?: readonly string[] }[] = [];
    // R0-test-scheduled-stale-block: the second pass is due, so the scheduled pass asks for sure
    const ctx = await walled(asks, { second: { day: TODAY, at: T0, done: false } });
    ctx.clock.now += GAP;
    await ctx.scheduler.tick();
    const ask = asks.find((a) => a.pass === "second");
    expect(ask).toBeDefined();
    expect(ask?.blocked).toEqual(["datacenter"]);
  });

  it("the re-read after the wall cleared asks without blocked=datacenter (R0-stale-blocked-sections)", async () => {
    const asks: { pass?: string; blocked?: readonly string[] }[] = [];
    const ctx = await walled(asks, { reread: { day: TODAY, pages: ["shop_totals"], section: "datacenter" } });
    ctx.clock.now += GAP;
    await ctx.scheduler.tick();
    const ask = asks.find((a) => a.pass === "reread");
    expect(ask).toBeDefined();
    expect(ask?.blocked ?? []).toEqual([]);
  });
});

describe("popup: skip_reads in the seller's words (0.3.44)", () => {
  it("the last tick and the sync guidance say another computer reads today, not the bare code", () => {
    const line = "máy khác đang đọc số liệu hôm nay cho shop này; tiện ích sẽ đọc khi lượt đó kết thúc";
    expect(tickResultLabel("skip_reads")).toBe(line);
    expect(tickResultLabel("stock_skip_reads")).toBe(line);
    expect(syncGuidance("skip_reads").text).not.toContain("skip_reads");
    expect(syncGuidance("skip_reads").text.toLowerCase()).toContain(line);
  });
});
