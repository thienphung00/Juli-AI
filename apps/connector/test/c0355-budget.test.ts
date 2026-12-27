// Connector 0.3.55 (batch-1227): failed requests are free and short-lived, a dead session is reported, a lane cap has its
// own name, a run in progress is visible. Synthetic days, tokens and numbers only.
import { describe, expect, it } from "vitest";
import { Connector, type Tabs } from "../src/platforms/shopee/background/connector";
import { GatewayClient, type IngestBody, type TokenInfo } from "../src/platforms/shopee/ingest/client";
import type { TickBody } from "../src/core/ingest/client";
import { buildBackfillDayPlan, tallyReplay } from "../src/platforms/shopee/sync";
import type { RequestResult } from "../src/platforms/shopee/runner";
import { HOLE_REREAD_RESERVE, SPENDER_LIFT_MAX_PER_DAY } from "../src/core/config";
import { gmt7Date } from "../src/core/time";
import overview from "./fixtures/traffic_overview.json";

const START = Date.UTC(2026, 11, 27, 3, 0, 0); // 2026-12-27 10:00 GMT+7
const SC = "https://banhang.shopee.vn";
const TOKEN: TokenInfo = { token: "jci_x", token_id: "t1", shop_id: "s1", platform: "shopee", expires_at: "2027-01-10T00:00:00Z", rotate_after: "2027-01-05T00:00:00Z" };
const Y_START = Date.UTC(2026, 11, 25, 17, 0, 0) / 1000;
const URL_OK = `${SC}/api/mydata/v1/product/traffic/overview/?start_time=${Y_START}&end_time=${Y_START + 86399}&period=yesterday&order_type=confirmed`;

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

class FakeClient extends GatewayClient {
  posts: { dataset: string; body: IngestBody }[] = [];
  ticks: TickBody[] = [];
  async post(_token: string, dataset: string, body: IngestBody) {
    this.posts.push({ dataset, body });
    return { rows: body.rows.length, duplicate: false };
  }
  async reportDrift() {
    return {};
  }
  async connectorTick(_token: string, report: TickBody) {
    this.ticks.push(report);
    return {};
  }
}

function setup() {
  const storage = new MemoryStorage();
  const clock = { now: START };
  const client = new FakeClient(async () => new Response("{}"));
  const sent: { type: string; plan?: unknown[]; day?: string }[] = [];
  const tabs: Tabs = {
    sellerCentreTabs: async () => [7],
    send: async (_id, message) => {
      sent.push(message as { type: string });
      return undefined;
    },
  };
  storage.data.token = TOKEN;
  const connector = new Connector({ storage, client, tabs, version: "0.3.55", now: () => clock.now });
  return { storage, client, sent, connector, clock };
}

const today = () => gmt7Date(Math.floor(START / 1000));
const budgetOf = (s: MemoryStorage) => s.data.budget as { day: string; used: number; bySpender?: Record<string, number> } | undefined;
const deadTicks = (c: FakeClient) => c.ticks.filter((t) => t.result === "session_dead");

describe("A1 sync: a replay with no HTTP response is free", () => {
  it("tallies a replay with no response as failed, not sent", () => {
    let t = { sent: 0, failed: 0 };
    t = tallyReplay(t, false);
    t = tallyReplay(t, false);
    t = tallyReplay(t, true);
    expect(t).toEqual({ sent: 1, failed: 2 });
  });

  it("a sync whose every replay failed leaves the budget unchanged", async () => {
    const t = setup();
    await t.connector.dailySync();
    await t.connector.syncResult("done", 0, 40);
    expect(budgetOf(t.storage)?.used ?? 0).toBe(0);
  });

  it("charges only the answered replays, tagged with the spender", async () => {
    const t = setup();
    await t.connector.dailySync();
    await t.connector.syncResult("done", 3, 5);
    expect(budgetOf(t.storage)).toMatchObject({ day: today(), used: 3, bySpender: { sync: 3 } });
  });
});

describe("A2 sync: one probe, then stopped for the VN day", () => {
  it("answers the first no-response with ONE request, the second stops the sync and reports session_dead once", async () => {
    const t = setup();
    expect(await t.connector.dailySync()).toBe("requested");
    const full = t.sent[0]!.plan!.length;
    expect(full).toBeGreaterThan(1);
    await t.connector.syncResult("done", 0, full);
    // the probe: the same trigger again sends ONE request
    expect(await t.connector.dailySync()).toBe("requested");
    expect(t.sent[1]!.plan).toHaveLength(1);
    await t.connector.syncResult("done", 0, 1);
    // stopped: the next triggers the same VN day send nothing
    t.sent.length = 0;
    expect(await t.connector.dailySync()).toBe("session_dead");
    expect(await t.connector.tabReady()).toBe("idle");
    expect(await t.connector.dailySync()).toBe("session_dead");
    expect(t.sent).toEqual([]);
    expect(budgetOf(t.storage)?.used ?? 0).toBe(0);
    // reported once, with the lane
    const dead = deadTicks(t.client);
    expect(dead).toHaveLength(1);
    expect(dead[0]).toMatchObject({ kind: "skip", trigger: "sync", result: "session_dead", day: today(), outcomes: { req_lane_sync: "0" } });
  });

  it("a new VN day sends again", async () => {
    const t = setup();
    await t.connector.dailySync();
    await t.connector.syncResult("done", 0, 9);
    await t.connector.dailySync();
    await t.connector.syncResult("done", 0, 1);
    expect(await t.connector.dailySync()).toBe("session_dead");
    t.clock.now += 24 * 3600_000;
    expect(await t.connector.dailySync()).toBe("requested");
  });

  it("a data call lifts the stop (at most SPENDER_LIFT_MAX_PER_DAY times a VN day)", async () => {
    const t = setup();
    const stopIt = async () => {
      await t.connector.dailySync();
      await t.connector.syncResult("done", 0, 9);
      await t.connector.dailySync();
      await t.connector.syncResult("done", 0, 1);
    };
    await stopIt();
    expect(await t.connector.dailySync()).toBe("session_dead");
    await t.connector.pageCapture({ url: URL_OK, body: overview, capturedAt: START });
    expect(await t.connector.dailySync()).toBe("requested");
    for (let i = 1; i < SPENDER_LIFT_MAX_PER_DAY; i += 1) {
      await t.connector.syncResult("done", 0, 9);
      await t.connector.dailySync();
      await t.connector.syncResult("done", 0, 1);
      expect(await t.connector.dailySync()).toBe("session_dead");
      await t.connector.pageCapture({ url: URL_OK, body: overview, capturedAt: START });
      expect(await t.connector.dailySync()).toBe("requested");
    }
    // the lift cap is spent: the next stop stays
    await t.connector.syncResult("done", 0, 9);
    await t.connector.dailySync();
    await t.connector.syncResult("done", 0, 1);
    await t.connector.pageCapture({ url: URL_OK, body: overview, capturedAt: START });
    expect(await t.connector.dailySync()).toBe("session_dead");
  });

  it("an answered probe lets the whole plan go out on the next trigger", async () => {
    const t = setup();
    await t.connector.dailySync();
    await t.connector.syncResult("done", 0, 9);
    await t.connector.dailySync();
    await t.connector.syncResult("done", 1, 0);
    expect(t.storage.data.pendingSync).toBe(true);
    t.sent.length = 0;
    expect(await t.connector.tabReady()).toBe("requested");
    expect(t.sent[0]!.plan!.length).toBeGreaterThan(1);
  });
});

describe("A3 sync keeps the shared budget and the readers' reserve", () => {
  it("does not eat what the other computers and the fill reserve hold", async () => {
    const t = setup();
    const left = 800 - 60 - HOLE_REREAD_RESERVE; // the room a plan may use
    t.storage.data.budget = { day: today(), used: 0, others: 800 - 60 - HOLE_REREAD_RESERVE - 1 }; // 1 request of room
    expect(await t.connector.dailySync()).toBe("budget_spent");
    expect(left).toBeGreaterThan(1);
    expect(t.sent).toEqual([]);
  });

  it("the hole-day reserve is released once the catch-up ran today", async () => {
    const t = setup();
    const plan = (await (async () => { await t.connector.dailySync(); return t.sent[0]!.plan!.length; })());
    t.sent.length = 0;
    await t.connector.syncResult("needs_data_page"); // back to a fresh trigger
    // room = plan + 5 once the reserve is released, but plan + 5 - reserve while it holds
    t.storage.data.budget = { day: today(), used: 800 - 60 - plan - 5 };
    expect(await t.connector.dailySync()).toBe("budget_spent");
    t.storage.data.holeReread = { day: today() };
    expect(await t.connector.dailySync()).toBe("requested");
  });
});

// -- backfill ---------------------------------------------------------------------------------

const SESSION_DAY_PLAN = (day: string) => buildBackfillDayPlan(day, START, new Set());

function failedDay(plan: unknown[]): RequestResult[] {
  void plan;
  return [{ dataset: "traffic_overview", url: `${SC}/api/mydata/x`, status: 0, body: null, capturedAt: START } as RequestResult];
}

describe("A1/A2 backfill", () => {
  it("a no-response day costs nothing; the second stops the backfill for the day and reports session_dead", async () => {
    const t = setup();
    expect(await t.connector.backfillStep()).toBe("requested");
    const day = t.sent[0]!.day!;
    expect(SESSION_DAY_PLAN(day).length).toBeGreaterThan(0);
    expect(await t.connector.backfillResult(day, "done", failedDay([]))).toBe("probe");
    expect(budgetOf(t.storage)?.used ?? 0).toBe(0);
    // the probe: this day again, immediately
    expect(await t.connector.backfillStep()).toBe("requested");
    expect(await t.connector.backfillResult(day, "done", failedDay([]))).toBe("stopped:session");
    expect(budgetOf(t.storage)?.used ?? 0).toBe(0);
    t.sent.length = 0;
    expect(await t.connector.backfillStep()).toBe("session_dead");
    expect(t.sent).toEqual([]);
    const dead = deadTicks(t.client);
    expect(dead).toHaveLength(1);
    expect(dead[0]).toMatchObject({ kind: "skip", trigger: "backfill", result: "session_dead", outcomes: { req_lane_backfill: "0" } });
    // a new VN day: the backfill is resumed by the page's data call, as before
    t.clock.now += 24 * 3600_000;
    await t.connector.pageCapture({ url: URL_OK, body: overview, capturedAt: t.clock.now });
    expect(await t.connector.backfillStep()).toBe("requested");
  });
});

// -- readers and the stock run -----------------------------------------------------------------

import { READER_JOB_TIMEOUT_MS, READER_PAGE_GAP_JITTER_MS, READER_PAGE_GAP_MS, type ReaderId } from "../src/platforms/shopee/config";
import { ReaderScheduler, type SchedulerAlarms, type SchedulerTabs, type TickReport } from "../src/platforms/shopee/background/scheduler";
import { loadState } from "../src/platforms/shopee/background/state";
import { parseReadDays, type ReadDays } from "../src/platforms/shopee/background/catchup";

const GAP = READER_PAGE_GAP_MS + READER_PAGE_GAP_JITTER_MS + 1;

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
    return undefined;
  }
  async inspect(tabId: number) {
    return { open: true, url: this.opened.find((t) => t.id === tabId)?.url };
  }
  get current() {
    return this.opened[this.opened.length - 1] as { id: number; url: string };
  }
}
class FakeAlarms implements SchedulerAlarms {
  async create() {}
  async clear() {
    return true;
  }
}

function schedSetup(options: { readers: readonly ReaderId[]; stockRun?: boolean; answer?: ReadDays; storage?: MemoryStorage; start?: number }) {
  const storage = options.storage ?? new MemoryStorage();
  const tabs = new FakeTabs();
  const reports: TickReport[] = [];
  const clock = { now: options.start ?? START };
  const scheduler = new ReaderScheduler({
    storage,
    tabs,
    alarms: new FakeAlarms(),
    readers: options.readers,
    stockRun: options.stockRun ?? false,
    origin: SC,
    version: "0.3.55",
    now: () => clock.now,
    random: () => 0.5,
    backfillBusy: async () => false,
    sink: {
      async postReader() {
        return {};
      },
      async reportTick(report: TickReport) {
        reports.push(report);
      },
      async readDays() {
        return options.answer;
      },
    },
  });
  storage.data.token = { ...TOKEN, shop_id: "5b0c1d2e-3f40-4a51-8b62-7c83d94e0a15" };
  const read = async () => (await loadState(storage as never)).readers;
  return { scheduler, storage, tabs, reports, clock, read };
}

const noResponse = (endpoint: string) => ({ endpoint, url: "u", status: 0, body: null, capturedAt: START, source: "replay" });

/** The current page's reader answers: its one request had no HTTP response (reader.ts: `error:<endpoint>:http_0`). */
async function failCurrentJob(ctx: ReturnType<typeof schedSetup>, endpoint = "product_list") {
  const tab = ctx.tabs.current;
  const run = (await ctx.read())?.run;
  const job = run?.jobs[run.index];
  await ctx.scheduler.onTabReady(tab.id, tab.url);
  await ctx.scheduler.onResult(tab.id, { job: job?.id, status: "error", detail: `${endpoint}:http_0`, responses: [noResponse(endpoint)] });
}

describe("A1 readers: a page load that never answered, or a request with no response, is free", () => {
  it("an http_0 job gives back its page load and does not count its request", async () => {
    const ctx = schedSetup({ readers: ["products"], stockRun: true });
    expect(await ctx.scheduler.tick()).toBe("stock:opened");
    await failCurrentJob(ctx);
    const state = await loadState(ctx.storage as never);
    expect(state.budget?.used ?? 0).toBe(0);
    expect((await ctx.read())?.lanes?.byLane.stock ?? 0).toBe(0);
  });

  it("a timed-out page load is given back too, so a second stock attempt still has its lane room (the 2026-12-27 case)", async () => {
    const ctx = schedSetup({ readers: ["products"], stockRun: true });
    expect(await ctx.scheduler.tick()).toBe("stock:opened");
    ctx.clock.now += READER_JOB_TIMEOUT_MS + 1_000;
    await ctx.scheduler.tick(); // the page timed out
    expect((await loadState(ctx.storage as never)).budget?.used ?? 0).toBe(0);
    ctx.clock.now += GAP;
    expect(await ctx.scheduler.tick()).toBe("stock:opened"); // attempt 2
    const tab = ctx.tabs.current;
    await ctx.scheduler.onTabReady(tab.id, tab.url);
    const job = (ctx.tabs.sent.at(-1)?.message as { job: { budget: number } }).job;
    expect(job.budget).toBeGreaterThan(0); // base: 0, two page loads used the stock lane's 20
  });
});

describe("A8 a lane cap is not reported as the day's budget", () => {
  it("a job stopped by its lane room (the day has room) ends the run lane_cap and gives its page load back", async () => {
    const ctx = schedSetup({ readers: ["products"], stockRun: true });
    await ctx.scheduler.tick();
    const tab = ctx.tabs.current;
    await ctx.scheduler.onTabReady(tab.id, tab.url);
    await ctx.scheduler.onResult(tab.id, { job: "products", status: "budget_spent", responses: [] });
    expect(ctx.reports.at(-1)).toMatchObject({ kind: "run", result: "lane_cap" });
    expect((await loadState(ctx.storage as never)).budget?.used ?? 0).toBe(0);
  });

  it("the day's budget really spent keeps the name budget_spent", async () => {
    const ctx = schedSetup({ readers: ["products"], stockRun: true });
    ctx.storage.data.budget = { day: today(), used: 795 };
    await ctx.scheduler.tick(); // stock run: nothing opens, the day is spent
    expect(ctx.reports.at(-1)).toMatchObject({ result: "budget_spent" });
  });
});

describe("A2 readers: one probe, then stopped for the VN day, and a dead session is reported", () => {
  it("the second job with no response stops the run session_dead; the next trigger opens no tab; a data call lifts it", async () => {
    const ctx = schedSetup({ readers: ["products", "vouchers", "health"] });
    expect(await ctx.scheduler.tick({ trigger: "pair" })).toBe("opened");
    await failCurrentJob(ctx); // the probe: the next page opens
    ctx.clock.now += GAP;
    expect(await ctx.scheduler.tick()).toBe("opened");
    const before = ctx.tabs.opened.length;
    await failCurrentJob(ctx, "voucher_list"); // the second: stopped
    expect(await loadState(ctx.storage as never).then((s) => s.budget?.used ?? 0)).toBe(0);
    expect((await ctx.read())?.run).toBeUndefined();
    const dead = ctx.reports.filter((r) => r.result === "session_dead");
    expect(dead).toHaveLength(1);
    expect(dead[0]!.outcomes).toMatchObject({ req_lane_readers: "0" });
    ctx.clock.now += GAP;
    expect(await ctx.scheduler.tick({ trigger: "kick" })).toBe("session_dead");
    expect(ctx.tabs.opened.length).toBe(before);
    expect(ctx.reports.filter((r) => r.result === "session_dead")).toHaveLength(1); // told once
    // a data call proves the session: the readers may probe again (a kick is armed)
    await ctx.scheduler.sessionSeen("datacenter");
    expect(await ctx.scheduler.tick({ trigger: "kick" })).not.toBe("session_dead");
  });
});

describe("F4 every no-answer kind feeds the stop, not only http_0", () => {
  it("the second timed-out job stops the readers for the VN day: the third page and the next trigger open no tab", async () => {
    const ctx = schedSetup({ readers: ["products", "vouchers", "health"] });
    expect(await ctx.scheduler.tick({ trigger: "pair" })).toBe("opened");
    ctx.clock.now += READER_JOB_TIMEOUT_MS + 1_000;
    await ctx.scheduler.tick(); // the first page timed out: the probe, the next page opens
    ctx.clock.now += GAP;
    expect(await ctx.scheduler.tick()).toBe("opened");
    const before = ctx.tabs.opened.length;
    ctx.clock.now += READER_JOB_TIMEOUT_MS + 1_000;
    await ctx.scheduler.tick(); // the second timed out: stopped
    expect((await ctx.read())?.run).toBeUndefined(); // base: the run goes on to the third page
    expect(ctx.reports.filter((r) => r.result === "session_dead")).toHaveLength(1);
    expect((await loadState(ctx.storage as never)).budget?.used ?? 0).toBe(0); // free
    ctx.clock.now += GAP;
    expect(await ctx.scheduler.tick({ trigger: "kick" })).toBe("session_dead");
    expect(ctx.tabs.opened.length).toBe(before); // no further page opens that day
  });

  it("the first timed-out job is only the probe: it is counted once and the run goes on", async () => {
    const ctx = schedSetup({ readers: ["products", "vouchers", "health"] });
    await ctx.scheduler.tick({ trigger: "pair" });
    ctx.clock.now += READER_JOB_TIMEOUT_MS + 1_000;
    await ctx.scheduler.tick();
    const stops = (await ctx.storage.get(["spenderStops"])) as { spenderStops?: { readers?: { failures: number } } };
    expect(stops.spenderStops?.readers?.failures).toBe(1);
  });
});

// -- the re-read after a password wall, the hole-day reserve, the progress tick --------------------------

const TODAY = "2026-12-27";
const HOLES = ["2026-12-24", "2026-12-25"];
const holesAnswer = (days: string[]): ReadDays =>
  parseReadDays({ as_of: TODAY, datasets: { shop_overview: { missing: days } }, contract: 2, already_fresh: [], role: "primary" }, TODAY) as ReadDays;

describe("(i) a password wall that came after a timeout still re-queues the page, WITH its hole days", () => {
  it("shop_totals 'timeout|blocked:password_recheck' is a blocked page; its re-read carries the catch-up days", async () => {
    const ctx = schedSetup({ readers: ["shop_totals"], answer: holesAnswer(HOLES) });
    // the 2026-12-27 shape: the main pass ended with the page timed out and then walled
    ctx.storage.data.readers = {
      lastRunDay: TODAY,
      lastRun: { day: TODAY, at: new Date(START).toISOString(), outcomes: { shop_totals: "timeout|blocked:password_recheck" } },
    };
    await ctx.scheduler.sessionSeen("datacenter"); // the dialog was confirmed
    expect((await ctx.read())?.reread?.pages).toEqual(["shop_totals"]); // base: undefined (the head is "timeout")
    ctx.clock.now += 3 * 60_000;
    expect(await ctx.scheduler.tick({ trigger: "kick" })).toBe("opened");
    const jobs = (await ctx.read())?.run?.jobs ?? [];
    const catchup = jobs.find((j) => j.id === "shop_totals" && j.lane === "catchup");
    expect(catchup?.days).toEqual(expect.arrayContaining(HOLES)); // base: only yesterday's fresh page
  });
});

describe("A4 the hole-day re-read keeps its own reserve", () => {
  it("the stock run leaves the reserve alone until today's re-read ran or has nothing to read", async () => {
    const ctx = schedSetup({ readers: ["products"], stockRun: true });
    ctx.storage.data.budget = { day: today(), used: 800 - HOLE_REREAD_RESERVE - 5 };
    expect(await ctx.scheduler.tick()).toBe("stock:stock_budget_spent"); // 45 left, 40 held back, 5 for a spender: no page load
    expect((await ctx.read())?.run).toBeUndefined();
    ctx.storage.data.holeReread = { day: today() }; // released
    ctx.clock.now += GAP;
    expect(await ctx.scheduler.tick()).toBe("stock:opened");
  });

  it("a main pass with no hole day to re-read releases the reserve; the catch-up job itself never subtracts it", async () => {
    const ctx = schedSetup({ readers: ["shop_totals"], answer: holesAnswer(HOLES) });
    ctx.storage.data.budget = { day: today(), used: 800 - 60 - 55 }; // 55 left for readers: 15 above the second pass hold, below hold + hole reserve
    ctx.clock.now = Date.UTC(2026, 11, 27, 1, 0, 0); // 08:00 VN, after the main window
    await ctx.scheduler.tick({ trigger: "pair" });
    const run = (await ctx.read())?.run;
    // the catch-up job is planned first and got its room (the reserve is for it, not against it)
    expect(run?.jobs.some((j) => j.id === "shop_totals" && j.lane === "catchup")).toBe(true);
    expect(ctx.storage.data.holeReread).toBeUndefined(); // holes exist: held until the job ran
    for (let n = 0; n < 10 && (await ctx.read())?.run; n += 1) {
      const live = (await ctx.read())?.run;
      if (live?.current) {
        const tab = ctx.tabs.current;
        await ctx.scheduler.onTabReady(tab.id, tab.url);
        await ctx.scheduler.onResult(tab.id, { job: live.jobs[live.index]?.id, status: "done", responses: [] });
      } else {
        ctx.clock.now += GAP;
        await ctx.scheduler.tick();
      }
    }
    expect(ctx.storage.data.holeReread).toEqual({ day: today() }); // the catch-up job ran: released
  });
});

describe("(1b) a run in progress is visible: one throttled tick after a finished job, with the lane spend", () => {
  it("tells Juli after the first job, not again within the throttle", async () => {
    const ctx = schedSetup({ readers: ["products", "vouchers", "health", "returns"] });
    expect(await ctx.scheduler.tick({ trigger: "pair" })).toBe("opened");
    const ok = async () => {
      const tab = ctx.tabs.current;
      const run = (await ctx.read())?.run;
      const job = run?.jobs[run.index];
      await ctx.scheduler.onTabReady(tab.id, tab.url);
      await ctx.scheduler.onResult(tab.id, { job: job?.id, status: "done", responses: [] });
    };
    await ok();
    const progress = ctx.reports.filter((r) => r.trigger === "progress");
    expect(progress).toHaveLength(1);
    expect(progress[0]).toMatchObject({ kind: "skip", result: "job_done", day: today() });
    expect(Object.keys(progress[0]!.outcomes ?? {}).some((k) => /^req_lane_[a-z]+$/.test(k))).toBe(true);
    ctx.clock.now += GAP;
    await ctx.scheduler.tick();
    await ok();
    expect(ctx.reports.filter((r) => r.trigger === "progress")).toHaveLength(1); // throttled
    ctx.clock.now += 11 * 60_000;
    await ctx.scheduler.tick();
    await ok();
    expect(ctx.reports.filter((r) => r.trigger === "progress").length).toBeGreaterThanOrEqual(2);
  });
});

describe("A6 the 2026-12-27 case replayed: a failed night, then a live session the same VN day", () => {
  it("nothing was charged overnight, and the first run with a live session does the hole-day re-read first, with its budget intact", async () => {
    const storage = new MemoryStorage();
    const midnight = Date.UTC(2026, 11, 26, 17, 10, 0); // 2026-12-27 00:10 GMT+7
    const sc = schedSetup({ readers: ["shop_totals"], answer: holesAnswer(HOLES), storage, start: midnight });
    const clock = { now: midnight };
    const client = new FakeClient(async () => new Response("{}"));
    const sentToTab: { type: string; day?: string }[] = [];
    const connector = new Connector({
      storage,
      client,
      tabs: { sellerCentreTabs: async () => [7], send: async (_id, message) => void sentToTab.push(message as { type: string }) },
      version: "0.3.55",
      now: () => clock.now,
    });
    // the night: the sync and the backfill meet no HTTP response at all, twice each
    await connector.dailySync();
    await connector.syncResult("done", 0, 30);
    await connector.dailySync();
    await connector.syncResult("done", 0, 1);
    const day = (await connector.backfillStep(), sentToTab.find((m) => m.type === "backfill")?.day as string);
    const dead = [{ dataset: "traffic_overview", url: `${SC}/x`, status: 0, body: null, capturedAt: midnight }] as RequestResult[];
    await connector.backfillResult(day, "done", dead);
    await connector.backfillStep();
    await connector.backfillResult(day, "done", dead);
    expect((storage.data.budget as { used?: number } | undefined)?.used ?? 0).toBe(0); // base: the sync alone charged its plan
    expect(deadTicks(client).map((t) => t.trigger).sort()).toEqual(["backfill", "sync"]);
    // 07:00 GMT+7: the session is alive again (a data call), then the main pass
    clock.now = Date.UTC(2026, 11, 27, 0, 0, 0); // 07:00 GMT+7, after the main window
    sc.clock.now = clock.now;
    await connector.pageCapture({ url: URL_OK, body: overview, capturedAt: clock.now });
    expect(await sc.scheduler.tick({ trigger: "kick" })).toBe("opened");
    const run = (await sc.read())?.run;
    const catchup = run?.jobs.slice(0, 2).find((j) => j.id === "shop_totals" && j.lane === "catchup"); // first in the run (after yesterday's totals)
    expect(catchup?.days).toEqual(expect.arrayContaining(HOLES));
    expect(storage.data.holeReread).toBeUndefined(); // the reserve is still held for it
    const tab = sc.tabs.current;
    await sc.scheduler.onTabReady(tab.id, tab.url);
    const sentJob = (sc.tabs.sent.at(-1)?.message as { job: { budget: number } }).job;
    expect(sentJob.budget).toBeGreaterThanOrEqual(HOLES.length); // its budget is intact
    expect(((await loadState(storage as never)).budget?.used ?? 0)).toBeLessThan(HOLE_REREAD_RESERVE); // only the page load
  });
});
