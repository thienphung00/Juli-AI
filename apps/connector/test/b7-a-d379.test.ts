// B7-A (Connector 0.3.39, D379): same-day open retry, skip_readers, waiting_data, refused:<code>,
// a lane-cap stop that ends one job, the page load outside the per-reader caps.
import { describe, expect, it } from "vitest";
import { READER_PAGE_GAP_JITTER_MS, READER_PAGE_GAP_MS, type ReaderId } from "../src/platforms/shopee/config";
import { parseReadDays, type ReadDays } from "../src/platforms/shopee/background/catchup";
import {
  affiliateDaysRecent,
  READER_KICK_ALARM,
  ReaderScheduler,
  refusedDays,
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
  failOpen = false;
  async open(url: string) {
    if (this.failOpen) return undefined;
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
    version: "0.3.39",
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

describe("skip_readers (0.3.39): pages another computer of the shop reads today are not opened", () => {
  it("parses skip_readers, capped and cleaned", () => {
    const parsed = parseReadDays({ as_of: "2026-11-03", datasets: {}, contract: 2, skip_readers: ["orders", 7, "x".repeat(80)] }, "2026-11-03");
    expect(parsed?.skipReaders).toEqual(["orders", "x".repeat(48)]);
  });

  it("a v2 answer's skip_readers drops those readers from the run", async () => {
    const ctx = setup({ readers: ["orders", "vouchers"], answer: v2Answer({ skipReaders: ["orders"] }) });
    await ctx.scheduler.tick();
    const run = (await ctx.read())?.run;
    expect(run?.jobs.map((j) => j.id)).toEqual(["vouchers"]);
  });

  it("a skipped page is not opened for its hole days either (catch-up)", async () => {
    const holes = { shop_traffic: ["2026-10-30", "2026-10-29"] };
    // 0.3.42 (R2-2): catch-up is read in the second pass (13:35 GMT+7), after the main pass
    const secondPassJobs = async (answer: ReadDays): Promise<string[] | undefined> => {
      const ctx = setup({ readers: ["vouchers", "traffic"], answer });
      await ctx.scheduler.tick();
      await drive(ctx);
      ctx.clock.now = Date.UTC(2026, 10, 3, 6, 36, 0);
      await ctx.scheduler.tick({ trigger: "kick" });
      return (await ctx.read())?.run?.jobs.map((j) => `${j.id}:${j.lane ?? "fresh"}`);
    };
    expect(await secondPassJobs(v2Answer({ datasets: holes }))).toContain("traffic:catchup");
    expect(await secondPassJobs(v2Answer({ datasets: holes, skipReaders: ["traffic"] }))).toBeUndefined();
  });

  it("without a contract-2 answer the list is ignored (older behaviour)", async () => {
    const ctx = setup({ readers: ["orders", "vouchers"], answer: { ...v2Answer({ skipReaders: ["orders"] }), contract: undefined } });
    await ctx.scheduler.tick();
    expect((await ctx.read())?.run?.jobs.map((j) => j.id)).toContain("orders");
  });
});

describe("open_failed (0.3.39): a page that cannot be opened is retried the same day", () => {
  it("is not a failure while it waits; a run whose every page failed to open arms the retry kick", async () => {
    const ctx = setup({ readers: ["vouchers"], answer: v2Answer() });
    ctx.tabs.failOpen = true;
    await ctx.scheduler.tick();
    expect((await ctx.read())?.run?.outcomes.vouchers).toBeUndefined();
    ctx.alarms.active.clear();
    for (let n = 0; n < 10 && (await ctx.read())?.run; n += 1) {
      ctx.clock.now += 31 * 60_000;
      await ctx.scheduler.tick();
    }
    const state = await ctx.read();
    expect(state?.run).toBeUndefined();
    expect(state?.lastRun?.outcomes.vouchers).toMatch(/^open_failed/);
    expect(ctx.alarms.active.has(READER_KICK_ALARM)).toBe(true);
    expect(state?.expiredKicks?.n).toBe(1);
  });

  it("a page that opens on its retry is read normally", async () => {
    const ctx = setup({ readers: ["vouchers"], answer: v2Answer() });
    ctx.tabs.failOpen = true;
    await ctx.scheduler.tick();
    ctx.tabs.failOpen = false;
    ctx.clock.now += 3 * 60_000;
    await ctx.scheduler.tick();
    await drive(ctx);
    expect((await ctx.read())?.lastRun?.outcomes.vouchers).toMatch(/^done/);
  });
});

describe("waiting_data (0.3.39): an affiliate page empty while Juli holds dashboard data", () => {
  it("recent days wait; older days are an error", () => {
    expect(affiliateDaysRecent(["2026-11-02"], T0)).toBe(true);
    expect(affiliateDaysRecent(["2026-11-01"], T0)).toBe(true);
    expect(affiliateDaysRecent(["2026-10-25"], T0)).toBe(false);
    expect(affiliateDaysRecent(["2026-11-02", "2026-10-25"], T0)).toBe(false);
    expect(affiliateDaysRecent(undefined, T0)).toBe(true);
  });
});

describe("refused:<code> (0.3.39): a day every answer of which carries one refusal code", () => {
  const answer = (day: string, code: unknown, status = 200): ReaderResponse =>
    ({ endpoint: "e", url: "u", status, capturedAt: T0, source: "replay", day, body: { code, data: null } }) as unknown as ReaderResponse;

  it("names the job's hole datasets for that day as refused", () => {
    const out = refusedDays({ id: "affiliate_kols", days: ["2026-11-01", "2026-11-02"] }, [answer("2026-11-01", 151), answer("2026-11-01", 151), answer("2026-11-02", 0)]);
    expect(out).toEqual([{ dataset: "affiliate_partner_period", day: "2026-11-01", reason: "refused:151" }]);
  });

  it("not for mixed codes, a 10000 (outside /datacenter/), an HTTP error or a reader with no hole datasets", () => {
    expect(refusedDays({ id: "affiliate_kols", days: ["2026-11-01"] }, [answer("2026-11-01", 151), answer("2026-11-01", 152)])).toEqual([]);
    expect(refusedDays({ id: "affiliate_kols", days: ["2026-11-01"] }, [answer("2026-11-01", 10000)])).toEqual([]);
    expect(refusedDays({ id: "affiliate_kols", days: ["2026-11-01"] }, [answer("2026-11-01", 151, 500)])).toEqual([]);
    expect(refusedDays({ id: "vouchers", days: ["2026-11-01"] }, [answer("2026-11-01", 151)])).toEqual([]);
  });
});

describe("lane caps (0.3.39): a stop on one job's cap ends that job only", () => {
  it("a v2 run goes on with the next page; the stopped job waits for budget", async () => {
    const ctx = setup({ readers: ["vouchers", "health"], answer: v2Answer() });
    await ctx.scheduler.tick();
    const tab = ctx.tabs.current;
    await ctx.scheduler.onTabReady(tab.id, tab.url);
    await ctx.scheduler.onResult(tab.id, { job: "vouchers", status: "budget_spent", responses: [] });
    const run = (await ctx.read())?.run;
    expect(run?.outcomes.vouchers).toBe("waiting_budget");
    expect(run?.index).toBe(1);
    await drive(ctx);
    expect((await ctx.read())?.lastRun?.outcomes.health).toMatch(/^done/);
  });

  it("the page load is charged to the day but not to the reader's fresh cap", async () => {
    const ctx = setup({ readers: ["vouchers"], answer: v2Answer() });
    await ctx.scheduler.tick();
    await drive(ctx);
    const state = await loadState(ctx.storage as never);
    expect(state.budget?.used).toBeGreaterThan(0);
    expect(state.readers?.lanes?.freshByReader?.vouchers ?? 0).toBe(0);
  });
});
