// K1 (Connector 0.3.38, contract 2 client): read-days v2 client, lanes, run times, standby, second pass,
// unpaid-order rules, v2 tick fields. Written against 2026-12-03/briefs/k0-contract.md sections 2, 5, 6, 8, 9.
import { describe, expect, it } from "vitest";
import { capOutcomes, IngestClient, TICK_OUTCOMES_MAX_V1, TICK_OUTCOMES_MAX_V2 } from "../src/core/ingest/client";
import {
  AFFILIATE_DAYS_PER_TURN,
  CATCHUP_TURN_CAP,
  FRESH_LANE_AFFILIATE_CAP,
  FRESH_LANE_CAPS,
  READER_PAGE_GAP_JITTER_MS,
  READER_PAGE_GAP_MS,
  SECOND_PASS_RESERVE,
  type ReaderId,
} from "../src/platforms/shopee/config";
import { expiryOf, parseReadDays, planCatchupTurns, type ReadDays } from "../src/platforms/shopee/background/catchup";
import {
  jobBudgetOf,
  mainStartAt,
  nextMainAt,
  planJobs,
  EXPIRED_RETRY_KICKS_PER_DAY,
  READER_KICK_ALARM,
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
    version: "0.3.38",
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

describe("client: read-days query and tick body", () => {
  function fakeFetch(calls: { url: string; body?: unknown }[]) {
    return async (url: string | URL | Request, init?: RequestInit) => {
      calls.push({ url: String(url), body: init?.body ? JSON.parse(String(init.body)) : undefined });
      return new Response("{}", { status: 200 });
    };
  }

  it("readDays sends pass / budget_left / blocked only when asked (old backends ignore them)", async () => {
    const calls: { url: string }[] = [];
    const client = new IngestClient("shopee", fakeFetch(calls) as never, "https://api.test");
    await client.readDays("t");
    await client.readDays("t", { pass: "second", budgetLeft: 5000, blocked: ["datacenter", "seller_centre"] });
    expect(calls[0]?.url).toBe("https://api.test/v1/connector/shopee/read-days");
    expect(calls[1]?.url).toBe("https://api.test/v1/connector/shopee/read-days?pass=second&budget_left=800&blocked=datacenter%2Cseller_centre");
  });

  it("the outcome keys are cut in the contract's order: readers, catchup, stopped_*, req_* (40 v1, 96 v2)", () => {
    const outcomes: Record<string, string> = {};
    for (let i = 0; i < 30; i += 1) outcomes[`req_r${i}`] = "1";
    outcomes.catchup = "done";
    for (let i = 0; i < 21; i += 1) outcomes[`reader${i}`] = "done";
    outcomes.stopped_x = "drift";
    const v1 = capOutcomes(outcomes, TICK_OUTCOMES_MAX_V1).map(([k]) => k);
    expect(v1).toHaveLength(40);
    expect(v1.slice(0, 21).every((k) => k.startsWith("reader"))).toBe(true);
    expect(v1[21]).toBe("catchup");
    expect(v1[22]).toBe("stopped_x");
    expect(v1.slice(23).every((k) => k.startsWith("req_"))).toBe(true);
    expect(capOutcomes(outcomes, TICK_OUTCOMES_MAX_V2)).toHaveLength(53);
  });

  it("a v1 tick carries no v2 field; a v2 tick carries pass / budget / unpaid_tries and may hold 96 keys", async () => {
    const calls: { url: string; body?: Record<string, unknown> }[] = [];
    const client = new IngestClient("shopee", fakeFetch(calls) as never, "https://api.test");
    const many = Object.fromEntries(Array.from({ length: 100 }, (_, i) => [`k${i}`, "done"]));
    await client.connectorTick("t", { kind: "run", trigger: "daily", result: "finished", day: "2026-11-03", at: "x", outcomes: many }, "0.3.38");
    await client.connectorTick(
      "t",
      {
        kind: "run",
        trigger: "daily",
        result: "finished",
        day: "2026-11-03",
        at: "x",
        outcomes: many,
        v2: { pass: "main", budget: { used: 1, left: 2, lanes: { fresh: 1 } }, unpaid_tries: [{ ref: "abcdef12", result: "paid" }] },
      },
      "0.3.38",
    );
    const v1 = calls[0]?.body as Record<string, unknown>;
    const v2 = calls[1]?.body as Record<string, unknown>;
    expect(Object.keys(v1.outcomes as object)).toHaveLength(40);
    expect(v1).not.toHaveProperty("pass");
    expect(v1).not.toHaveProperty("budget");
    expect(Object.keys(v2.outcomes as object)).toHaveLength(96);
    expect(v2).toMatchObject({ pass: "main", budget: { used: 1, left: 2 }, unpaid_tries: [{ ref: "abcdef12", result: "paid" }] });
  });
});

describe("parseReadDays: contract gating", () => {
  const today = "2026-12-12";

  it("no contract (an old backend) reads as 0.3.37: 30 days, none of the v2 fields", () => {
    const parsed = parseReadDays({ as_of: today, window_days: 60, role: "standby", already_fresh: ["x"], datasets: { item_traffic_sources: { missing: ["2026-12-01", "2026-10-20"] } } }, today);
    expect(parsed?.datasets).toEqual({ item_traffic_sources: ["2026-12-01"] });
    expect(parsed).not.toHaveProperty("contract");
    expect(parsed).not.toHaveProperty("role");
    expect(parsed).not.toHaveProperty("alreadyFresh");
  });

  it("contract 2: each dataset keeps days inside its own window (default 30), role / takeover / already_fresh / not_available are read", () => {
    const parsed = parseReadDays(
      {
        contract: 2,
        as_of: today,
        windows: { item_traffic_sources: 60 },
        datasets: { item_traffic_sources: { missing: ["2026-10-20", "2026-10-10"] }, shop_overview: { missing: ["2026-10-20", "2026-12-01"] } },
        already_fresh: ["shop_overview"],
        role: "standby",
        takeover_at: "2026-12-12T02:30:00Z",
        not_available: { affiliate_partner_period: { "2026-11-01": "no_replay_path", bad: "x" } },
      },
      today,
    );
    expect(parsed?.contract).toBe(2);
    expect(parsed?.datasets).toEqual({ item_traffic_sources: ["2026-10-20"], shop_overview: ["2026-12-01"] });
    expect(parsed?.alreadyFresh).toEqual(["shop_overview"]);
    expect(parsed?.role).toBe("standby");
    expect(parsed?.takeoverAt).toBe(Date.UTC(2026, 11, 12, 2, 30));
    expect(parsed?.notAvailable).toEqual({ affiliate_partner_period: { "2026-11-01": "no_replay_path" } });
  });
});

describe("planCatchupTurns (contract 8)", () => {
  const readers: ReaderId[] = ["traffic", "ads", "affiliate_dashboard", "shop_totals"];

  it("expiry is day + window + 1", () => {
    expect(expiryOf("2026-10-14", 60)).toBe("2026-12-14");
    expect(expiryOf("2026-10-14", 30)).toBe("2026-11-14");
  });

  it("round robin, the reader with the earliest expiry first, oldest days first, affiliate at most 3 days a turn", () => {
    const jobs = planCatchupTurns({
      holes: {
        shop_traffic: ["2026-11-20", "2026-11-21"],
        ads_campaign_daily: ["2026-10-20", "2026-10-21"], // 60-day window: expires later than a 30-day dataset from 11-20? no: 12-20
        affiliate_shop_period: ["2026-10-01", "2026-10-02", "2026-10-03", "2026-10-04", "2026-10-05"],
      },
      windows: { ads_campaign_daily: 60, affiliate_shop_period: 60 },
      readers,
      room: 10_000,
      measured: { affiliate_dashboard: 1, traffic: 1, ads: 1 },
    });
    // traffic (expires 12-21) is behind affiliate (12-01) and ads (12-20)
    expect(jobs.map((j) => j.reader)).toEqual(["affiliate_dashboard", "ads", "traffic", "affiliate_dashboard"]);
    expect(jobs[0]?.days).toEqual(["2026-10-01", "2026-10-02", "2026-10-03"]);
    expect(jobs.at(-1)?.days).toEqual(["2026-10-04", "2026-10-05"]);
    expect(AFFILIATE_DAYS_PER_TURN).toBe(3);
  });

  it("a turn gives a reader as many of its oldest days as fit CATCHUP_TURN_CAP (at least one)", () => {
    const days = Array.from({ length: 30 }, (_, i) => `2026-11-${String(i + 1).padStart(2, "0")}`);
    const [first, second] = planCatchupTurns({ holes: { shop_traffic: days }, readers: ["traffic"], room: 10_000, measured: { traffic: 8 } });
    expect(first?.days).toHaveLength(Math.floor(CATCHUP_TURN_CAP / 8));
    expect(second?.days[0]).toBe(days[Math.floor(CATCHUP_TURN_CAP / 8)]);
    // a day dearer than the cap is still one day
    expect(planCatchupTurns({ holes: { shop_traffic: days }, readers: ["traffic"], room: 10_000, measured: { traffic: 200 } })[0]?.days).toHaveLength(1);
  });

  it("days skipped (yesterday, read today, not_available) and readers not planned are left out; the room is honoured", () => {
    const jobs = planCatchupTurns({
      holes: { shop_traffic: ["2026-11-01", "2026-11-02", "2026-11-03"], item_performance: ["2026-11-01"], ads_campaign_daily: ["2026-11-01"] },
      readers: ["traffic", "ads"],
      room: 10 + 7, // one page load + one ads day
      skip: (dataset, day) => day === "2026-11-02" || (dataset === "shop_traffic" && day === "2026-11-03"),
      notAvailable: {},
    });
    const taken = jobs.flatMap((j) => j.days.map((d) => `${j.reader}:${d}`));
    expect(taken).not.toContain("traffic:2026-11-02");
    expect(taken).not.toContain("traffic:2026-11-03");
    expect(jobs.every((j) => j.reader !== ("item_lists" as ReaderId))).toBe(true);
    expect(jobs.reduce((n, j) => n + 10 + j.days.length * (j.reader === "ads" ? 7 : 8), 0)).toBeLessThanOrEqual(10 + 7 + 8);
    expect(taken.length).toBeGreaterThan(0);
  });
});

describe("lane budgets (R3)", () => {
  it("a fresh job never passes its cap or the day; catch-up leaves the second pass's hold alone until that pass", () => {
    const spent = (n: number) => (id: string) => (id === "orders" ? n : 0);
    expect(jobBudgetOf({ dayLeft: 700, lane: "fresh", id: "orders", spent: spent(0), secondHold: true })).toBe(FRESH_LANE_CAPS.orders);
    expect(jobBudgetOf({ dayLeft: 700, lane: "fresh", id: "orders", spent: spent(30), secondHold: true })).toBe((FRESH_LANE_CAPS.orders as number) - 30);
    expect(jobBudgetOf({ dayLeft: 5, lane: "fresh", id: "orders", spent: spent(0), secondHold: true })).toBe(5);
    expect(jobBudgetOf({ dayLeft: 300, lane: "catchup", id: "ads", spent: spent(0), secondHold: true })).toBe(300 - SECOND_PASS_RESERVE);
    expect(jobBudgetOf({ dayLeft: 300, lane: "catchup", id: "ads", spent: spent(0), secondHold: false })).toBe(300);
    expect(jobBudgetOf({ dayLeft: 300, lane: "stock", id: "products", spent: () => 0, secondHold: true })).toBe(20);
    expect(jobBudgetOf({ dayLeft: 300, lane: "stock", id: "products", spent: () => 0, secondHold: true, stockCost: 90 })).toBe(50);
    // the affiliate readers share one cap (0.3.42, R2-3: 100)
    expect(jobBudgetOf({ dayLeft: 700, lane: "fresh", id: "affiliate_products", spent: (id) => (id === "affiliate_dashboard" ? 80 : 0), secondHold: false })).toBe(FRESH_LANE_AFFILIATE_CAP - 80);
  });

  it("100 queued orders still let every later fresh reader run (the order pages stop at their cap)", async () => {
    const ctx = setup({ readers: ["order_income", "vouchers"], answer: v2Answer() });
    ctx.storage.data.readers = {
      adsDone: [],
      trafficDone: [],
      incomeQueue: Array.from({ length: 100 }, (_, i) => ({ id: `2611${String(i).padStart(5, "0")}`, completedAt: T0 - 1000 * (100 - i) })),
    };
    await ctx.scheduler.tick();
    await drive(ctx);
    const state = await ctx.read();
    expect(state?.lastRun?.outcomes.vouchers).toMatch(/^done/);
    // the order pages cost 10 each against a cap of 100: at most 10 of them opened
    expect(ctx.tabs.opened.filter((t) => t.url.includes("/portal/sale/order")).length).toBeLessThanOrEqual(10);
    expect(state?.lastRun?.outcomes.order_income).toContain("waiting_budget");
  });
});

describe("run times (contract 9, R15)", () => {
  const day = "2026-11-03";

  it("the main pass starts from 06:35 GMT+7 plus 0-25 minutes of jitter", () => {
    const base = Date.UTC(2026, 10, 2, 23, 35, 0);
    expect(mainStartAt(day, 0)).toBe(base);
    expect(mainStartAt(day, 0.999)).toBe(base + 25 * 60_000);
    expect(nextMainAt(Date.UTC(2026, 10, 2, 22, 0, 0), 0)).toBe(base);
    expect(nextMainAt(base + 1, 0)).toBe(base + 86_400_000);
  });

  it("a wake between 00:00 and the start time runs nothing and arms the start; a wake after it runs the same day", async () => {
    const ctx = setup({ readers: ["vouchers"], answer: v2Answer(), now: Date.UTC(2026, 10, 2, 20, 0, 0) }); // 03:00 GMT+7
    expect(await ctx.scheduler.tick()).toBe("too_early");
    expect(ctx.tabs.opened).toHaveLength(0);
    expect(ctx.alarms.active.get(READER_KICK_ALARM)).toBeDefined();
    expect(await ctx.scheduler.due()).toBe(false);
    ctx.clock.now = T0; // the computer woke at 10:00: today's run starts then
    expect(await ctx.scheduler.due()).toBe(true);
    expect(await ctx.scheduler.tick()).toBe("opened");
  });

  it("a pass that ended on the budget is not done: the next wake starts again; a spent day is not run again", async () => {
    const ctx = setup({ readers: ["vouchers", "health"], answer: v2Answer() });
    ctx.storage.data.budget = { day, used: 800 - 60 - 15 }; // one page load and a bit: the second page finds the day spent
    await ctx.scheduler.tick();
    await finishPage(ctx);
    ctx.clock.now += GAP;
    await ctx.scheduler.tick();
    const state = await ctx.read();
    expect(state?.lastRun?.outcomes.health).toBe("waiting_budget");
    expect(ctx.ticks.at(-1)?.result).toBe("budget_spent");
    expect(state?.lastRunDay).toBeUndefined();
    ctx.clock.now += GAP;
    expect(await ctx.scheduler.tick()).toBe("budget_spent_today");
  });

  it("a finished main pass against a v2 backend arms the second pass at 13:35, which reads the readers that waited", async () => {
    const ctx = setup({ readers: ["vouchers", "health"], answer: v2Answer() });
    ctx.storage.data.budget = { day, used: 800 - 60 - 40 }; // 40 left: vouchers (15) runs, health (10) too
    await ctx.scheduler.tick();
    await drive(ctx);
    const first = await ctx.read();
    expect(first?.lastRunDay).toBe(day);
    expect(first?.second).toMatchObject({ day, at: Date.UTC(2026, 10, 3, 6, 35, 0) });
    expect((ctx.alarms.active.get(READER_KICK_ALARM) as { when: number }).when).toBe(Date.UTC(2026, 10, 3, 6, 35, 0));
    // everything finished: the second pass has nothing to read and is done
    ctx.clock.now = Date.UTC(2026, 10, 3, 6, 36, 0);
    expect(await ctx.scheduler.tick({ trigger: "kick" })).toBe("done_today");
    expect((await ctx.read())?.second?.done).toBe(true);
  });
});

describe("primary and standby (contract 2.4)", () => {
  it("a standby before its takeover time opens no page, tells Juli nothing to read, and kicks at takeover_at; no stock run meanwhile", async () => {
    const takeoverAt = Date.UTC(2026, 10, 3, 2, 30, 0); // 09:30 GMT+7
    const ctx = setup({ readers: ["products", "vouchers"], answer: v2Answer({ role: "standby", takeoverAt }), stockRun: false });
    expect(await ctx.scheduler.tick({ trigger: "kick" })).toBe("standby_idle");
    expect(ctx.tabs.opened).toHaveLength(0);
    const state = await ctx.read();
    expect(state?.role).toMatchObject({ role: "standby", takeoverAt });
    expect(state?.lastRunDay).toBeUndefined();
    expect(ctx.queries[0]).toMatchObject({ pass: "main" });
    // the next morning's 06:30 stock read is skipped while the last known role is standby
    const stock = setup({ readers: ["products", "vouchers"], answer: v2Answer(), stockRun: true, now: Date.UTC(2026, 10, 2, 23, 31, 0) });
    stock.storage.data.readers = { adsDone: [], trafficDone: [], role: { day: "2026-11-02", role: "standby" } };
    expect(await stock.scheduler.tick({ trigger: "stock_alarm" })).not.toMatch(/^stock/);
  });

  it("acting_primary reads like a primary; an old backend (no contract) is a primary reading 30 days with a v1 tick", async () => {
    const acting = setup({ readers: ["vouchers"], answer: v2Answer({ role: "acting_primary" }) });
    expect(await acting.scheduler.tick()).toBe("opened");
    const old = setup({ readers: ["vouchers"], answer: { asOf: "2026-11-03", datasets: { ads_campaign_daily: ["2026-10-10"] } } });
    expect(await old.scheduler.tick()).toBe("opened");
    await drive(old);
    expect(old.ticks.at(-1)?.v2).toBeUndefined();
    expect((await old.read())?.contractDay).toBeUndefined();
    expect((await old.read())?.second).toBeUndefined();
  });
});

describe("already_fresh and what was read today (R9, contract 3.1)", () => {
  it("a reader whose datasets Juli holds for yesterday is not opened; the others are", async () => {
    const ctx = setup({ readers: ["vouchers", "health"], answer: v2Answer({ alreadyFresh: ["voucher_settings"] }) });
    await ctx.scheduler.tick();
    expect(ctx.tabs.opened.map((t) => t.url)).toEqual([`${SC}/portal/accounthealth`]);
  });

  it("planJobs reads yesterday only for the per-day readers with contract 2 (no local catch-up days), and skips what was read today", () => {
    const base = { shopId: SHOP, nowMs: T0, stopped: new Set<never>(), adsDone: ["2026-10-31"], readers: ["ads", "traffic", "item_traffic"] as ReaderId[], v2: true };
    const jobs = planJobs(base);
    expect(jobs.find((j) => j.id === "ads")?.days).toEqual(["2026-11-02"]);
    expect(jobs.find((j) => j.id === "traffic")?.days).toEqual(["2026-11-02"]);
    const read = planJobs({ ...base, readToday: { traffic_overview: ["2026-11-02"], shop_traffic: ["2026-11-02"], product_overview: ["2026-11-02"], promotion_daily: ["2026-11-02"], flash_sale: ["2026-11-02"] } });
    expect(read.map((j) => j.id)).not.toContain("traffic");
  });

  it("catch-up jobs come from the answer only, in the second pass (0.3.42: not the main one), never yesterday, with the v2 tick fields", async () => {
    const ctx = setup({
      readers: ["vouchers", "traffic"],
      answer: v2Answer({ datasets: { shop_traffic: ["2026-11-02", "2026-10-30", "2026-10-29"] } }),
    });
    await ctx.scheduler.tick();
    const run = (await ctx.read())?.run;
    expect(run?.jobs.map((j) => [j.id, j.lane ?? "fresh", j.days])).toEqual([
      ["vouchers", "fresh", undefined],
      ["traffic", "fresh", ["2026-11-02"]],
    ]);
    await drive(ctx);
    const tick = ctx.ticks.find((t) => t.kind === "run");
    expect(tick?.v2).toMatchObject({ pass: "main", budget: { lanes: { fresh: expect.any(Number), catchup: 0 } } });
    expect(Object.keys(tick?.outcomes ?? {})).toContain("req_vouchers");
    ctx.clock.now = Date.UTC(2026, 10, 3, 6, 36, 0);
    await ctx.scheduler.tick({ trigger: "kick" });
    const second = (await ctx.read())?.run;
    expect(second?.jobs.map((j) => [j.id, j.lane ?? "fresh", j.days])).toEqual([["traffic", "catchup", ["2026-10-29", "2026-10-30"]]]);
    await drive(ctx);
    const secondTick = ctx.ticks.filter((t) => t.kind === "run").at(-1);
    expect(secondTick?.v2).toMatchObject({ pass: "second", budget: { lanes: { catchup: expect.any(Number) } } });
    expect(secondTick?.v2?.budget?.lanes.catchup).toBeGreaterThan(0);
  });
});

describe("a budget stop keeps what was read (R5)", () => {
  it("the reader's responses are posted with the cut flag, and the job waits for the second pass", async () => {
    const ctx = setup({ readers: ["vouchers", "health"], answer: v2Answer() });
    await ctx.scheduler.tick();
    const tab = ctx.tabs.current;
    await ctx.scheduler.onTabReady(tab.id, tab.url);
    const reply = { endpoint: "voucher_list", url: "u", status: 200, capturedAt: T0, source: "replay", body: { code: 0, data: {} } };
    await ctx.scheduler.onResult(tab.id, { job: "vouchers", status: "budget_spent", responses: [reply] });
    expect(ctx.posted).toHaveLength(1);
    expect(ctx.posted[0]?.job.budgetCut).toBe(true);
    const state = await ctx.read();
    expect(state?.run?.outcomes.vouchers).toMatch(/^waiting_budget\|done/);
    // the cap of this job was hit, not the day: the run goes on with the next page
    expect(state?.run?.index).toBe(1);
  });
});

describe("a budget stop against a v1 backend (0.3.37 behaviour)", () => {
  const reply = { endpoint: "voucher_list", url: "u", status: 200, capturedAt: T0, source: "replay", body: { code: 0, data: {} } };

  it("without a contract-2 answer the cut responses are dropped, nothing is posted and no budgetCut is set", async () => {
    const ctx = setup({ readers: ["vouchers", "health"], answer: v2Answer({ contract: undefined }) });
    await ctx.scheduler.tick();
    const tab = ctx.tabs.current;
    await ctx.scheduler.onTabReady(tab.id, tab.url);
    await ctx.scheduler.onResult(tab.id, { job: "vouchers", status: "budget_spent", responses: [reply] });
    expect(ctx.posted).toHaveLength(0);
    // 0.3.55: the page stopped on its JOB budget while the day had room: a lane cap, named so (not the day's budget)
    expect(ctx.ticks.at(-1)?.result).toBe("lane_cap");
    expect((await ctx.read())?.run).toBeUndefined();
  });

  it("with no answer at all (backend unreachable) the same: dropped, not posted", async () => {
    const ctx = setup({ readers: ["vouchers", "health"], answer: undefined });
    await ctx.scheduler.tick();
    const tab = ctx.tabs.current;
    await ctx.scheduler.onTabReady(tab.id, tab.url);
    await ctx.scheduler.onResult(tab.id, { job: "vouchers", status: "budget_spent", responses: [reply] });
    expect(ctx.posted.filter((p) => p.job.budgetCut)).toHaveLength(0);
    expect(ctx.posted).toHaveLength(0);
  });

  it("a v2 run still posts the cut with budgetCut true", async () => {
    const ctx = setup({ readers: ["vouchers", "health"], answer: v2Answer() });
    await ctx.scheduler.tick();
    const tab = ctx.tabs.current;
    await ctx.scheduler.onTabReady(tab.id, tab.url);
    await ctx.scheduler.onResult(tab.id, { job: "vouchers", status: "budget_spent", responses: [reply] });
    expect(ctx.posted[0]?.job.budgetCut).toBe(true);
  });
});

describe("verifier warnings", () => {
  it("(a) catch-up spend of a reader is not counted against its fresh cap (freshByReader keeps the fresh part)", async () => {
    const ctx = setup({
      readers: ["vouchers", "traffic"],
      answer: v2Answer({ datasets: { shop_traffic: ["2026-10-30", "2026-10-29"] } }),
    });
    await ctx.scheduler.tick();
    await drive(ctx);
    const lanes = (await ctx.read())?.lanes;
    expect(lanes?.byReader.traffic).toBeGreaterThan(lanes?.freshByReader?.traffic ?? 0);
    // 0.3.39 (D379): the page load sits outside the fresh cap, so the fresh part is the page's own calls only
    expect(lanes?.byLane.fresh).toBeGreaterThan(lanes?.freshByReader?.traffic ?? 0);
  });

  it("(b) an expired run arms the retry kick only while the day's count is under EXPIRED_RETRY_KICKS_PER_DAY", async () => {
    const expireOnce = async (seed: number) => {
      const ctx = setup({ readers: ["vouchers", "health"], answer: v2Answer() });
      if (seed > 0) ctx.storage.data.readers = { adsDone: [], trafficDone: [], expiredKicks: { day: "2026-11-03", n: seed } };
      ctx.alarms.active.clear();
      await ctx.scheduler.tick();
      expect((await ctx.read())?.run).toBeDefined();
      ctx.clock.now += 3 * 3600_000 + 1000;
      await ctx.scheduler.tick();
      return { armed: ctx.alarms.active.has(READER_KICK_ALARM), n: (await ctx.read())?.expiredKicks?.n };
    };
    expect(await expireOnce(0)).toEqual({ armed: true, n: 1 });
    expect(await expireOnce(EXPIRED_RETRY_KICKS_PER_DAY - 1)).toEqual({ armed: true, n: EXPIRED_RETRY_KICKS_PER_DAY });
    expect((await expireOnce(EXPIRED_RETRY_KICKS_PER_DAY)).armed).toBe(false);
  });
});

describe("unpaid orders (D6, #278, R1, R2)", () => {
  const ref = "ab".repeat(8);
  const order = (id: string, extra: object = {}) => ({ id, completedAt: T0 - 5000, income: true, ...extra });

  it("an order queued only because it was named leaves the queue on the first daily answer that does not name it; others stay", async () => {
    const ctx = setup({ readers: ["order_income"], answer: v2Answer({ unsettled: { "2026-11-01": [ref] } }) });
    ctx.storage.data.readers = {
      adsDone: [],
      trafficDone: [],
      incomeQueue: [order("1", { ref }), order("2", { ref: "cd".repeat(8) }), order("3")],
    };
    await ctx.scheduler.tick();
    expect((await ctx.read())?.incomeQueue?.map((o) => o.id)).toEqual(["1", "3"]);
    // a v1 answer never drops
    const old = setup({ readers: ["order_income"], answer: { asOf: "2026-11-03", datasets: {} } });
    old.storage.data.readers = { adsDone: [], trafficDone: [], incomeQueue: [order("2", { ref: "cd".repeat(8) })] };
    await old.scheduler.tick();
    expect((await old.read())?.incomeQueue?.map((o) => o.id)).toEqual(["2"]);
  });

  it("each named order whose page was opened is told in unpaid_tries (paid / not_final / not_read)", async () => {
    const ctx = setup({ readers: ["order_income"], answer: v2Answer({ unsettled: { "2026-11-01": [ref, "cd".repeat(8)] } }) });
    ctx.storage.data.readers = { adsDone: [], trafficDone: [], incomeQueue: [order("1", { ref }), order("2", { ref: "cd".repeat(8) })] };
    await ctx.scheduler.tick();
    const income = (id: string): ReaderResponse => ({
      endpoint: "order_income_components", url: "u", status: 200, capturedAt: T0, source: "page", orderId: id,
      body: { code: 0, data: { items: [{ name: "Số tiền cuối cùng", amount: 90_000 }] } },
    });
    const refused = (id: string): ReaderResponse => ({ endpoint: "order_income_components", url: "u", status: 200, capturedAt: T0, source: "replay", orderId: id, body: { code: 7 } });
    let n = 0;
    for (let i = 0; i < 20; i += 1) {
      const run = (await ctx.read())?.run;
      if (!run) break;
      if (run.current) {
        const job = run.jobs[run.index];
        const id = job?.orderIds?.[0] ?? "";
        await ctx.scheduler.onTabReady(ctx.tabs.current.id, ctx.tabs.current.url);
        await ctx.scheduler.onResult(ctx.tabs.current.id, { job: "order_income", status: "done", responses: [id === "1" ? income(id) : refused(id)] });
        n += 1;
      } else {
        ctx.clock.now += GAP;
        await ctx.scheduler.tick();
      }
    }
    expect(n).toBe(2);
    const tick = ctx.ticks.find((t) => t.kind === "run");
    expect(tick?.v2?.unpaid_tries).toEqual([
      { ref, result: "paid" },
      { ref: "cd".repeat(8), result: "not_final" },
    ]);
  });

  it("the unsettled day list only reads the order list back; it never widens the 'completed since' filter (contract 5.2)", () => {
    const base = { shopId: SHOP, nowMs: T0, stopped: new Set<never>(), adsDone: [], readers: ["orders"] as ReaderId[], holeRoom: 600 };
    const onlyUnsettled = { order_income_unsettled: ["2026-10-15"] };
    const v1 = planJobs({ ...base, holes: onlyUnsettled }).find((j) => j.id === "orders");
    const v2 = planJobs({ ...base, holes: onlyUnsettled, v2: true }).find((j) => j.id === "orders");
    expect(v1?.orderBackfill).toBe(true); // 0.3.37 behaviour kept for an old backend
    expect(v2?.sinceDay).toBe("2026-10-15");
    expect(v2?.orderBackfill).toBeUndefined();
    const lines = planJobs({ ...base, holes: { order_lines_backfill: ["2026-10-15"] }, v2: true }).find((j) => j.id === "orders");
    expect(lines?.orderBackfill).toBe(true);
  });
});
