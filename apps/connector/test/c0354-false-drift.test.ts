// Connector 0.3.54 (batch-1226, CONN-0354-false-drift, D706 / Q270): a shop-totals key-metrics answer with GMV but no
// day points is a SOFT no-post (no drift, no stop, nothing posted; reported as one soft drift with names only); the
// catch-up job asks Shopee one day per key-metrics request; a hole day that keeps soft-drifting has a daily retry cap;
// a 0.3.53 local stop does not keep 0.3.54 from reading the shop_overview holes. Synthetic days, ids and values only.
import { describe, expect, it, vi } from "vitest";
import { Connector, type Tabs } from "../src/platforms/shopee/background/connector";
import { parseReadDays, type ReadDays } from "../src/platforms/shopee/background/catchup";
import { ReaderScheduler, type SchedulerAlarms, type SchedulerTabs } from "../src/platforms/shopee/background/scheduler";
import { loadState } from "../src/platforms/shopee/background/state";
import { READER_PAGE_GAP_JITTER_MS, READER_PAGE_GAP_MS, SHOP_TOTALS_SOFT_DRIFT_TRIES_PER_DAY, type ReaderId } from "../src/platforms/shopee/config";
import type { ReaderEndpoint } from "../src/platforms/shopee/endpoints";
import { GatewayClient, type IngestBody, type TokenInfo } from "../src/platforms/shopee/ingest/client";
import type { Drift } from "../src/platforms/shopee/map";
import { mapReaderJob } from "../src/platforms/shopee/reader-map";
import {
  type FetchedReaderResponse,
  pollingWaitFor,
  type ReaderEnv,
  type ReaderJob,
  type ReaderRequest,
  type ReaderResponse,
  runReaderJob,
  type Template,
} from "../src/platforms/shopee/reader";
import { Pacer } from "../src/platforms/shopee/runner";
import { mapShopTotals } from "../src/platforms/shopee/totals-map";
import { gmt7DateStart } from "../src/core/time";

const SC = "https://banhang.shopee.vn";
const NOW = Date.UTC(2026, 11, 29, 3, 0, 0); // 2026-12-29 10:00 GMT+7
const TODAY = "2026-12-29";
const HOLES = ["2026-12-26", "2026-12-27"];
const SHOP = "5b0c1d2e-3f40-4a51-8b62-7c83d94e0a15";
const TOKEN: TokenInfo = { token: "jci_x", token_id: "t1", shop_id: SHOP, platform: "shopee", expires_at: "2027-01-10T00:00:00Z", rotate_after: "2026-12-30T00:00:00Z" };

const ts = (day: string) => gmt7DateStart(day) + 12 * 3600;
const metric = (days: Record<string, number>) => ({ value: Object.values(days).at(-1), chain_ratio: 0.1, points: Object.entries(days).map(([day, value]) => ({ timestamp: ts(day), value })) });

/** GMV headline values, no `points`: the answer that froze shop_overview on 0.3.53. */
const NO_POINTS = { code: 0, msg: "", data: { confirmed_gmv: { value: 4_321_000, chain_ratio: 0.2 }, confirmed_orders: { value: 17 }, place_gmv: { value: 5_000_000 } } };
const NO_GMV = { code: 0, data: { shop_uv: metric({ "2026-12-26": 1 }) } };

function reply(endpoint: ReaderEndpoint, body: unknown, extra: Partial<ReaderResponse> = {}): ReaderResponse {
  return { endpoint, url: "u", status: 200, body, capturedAt: NOW, source: "replay", ...extra };
}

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
  drifts: unknown[][] = [];
  softDrifts: unknown[][] = [];
  async post(_token: string, dataset: string, body: IngestBody) {
    this.posts.push({ dataset, body });
    return { rows: body.rows.length, duplicate: false };
  }
  async reportDrift(...args: unknown[]) {
    this.drifts.push(args);
    return {};
  }
  async reportSoftDrift(...args: unknown[]) {
    this.softDrifts.push(args);
    return {};
  }
}

function connectorSetup(version = "0.3.54") {
  const storage = new MemoryStorage();
  storage.data.token = TOKEN;
  const client = new FakeClient(async () => new Response("{}"));
  const tabs: Tabs = { sellerCentreTabs: async () => [], send: async () => undefined };
  const connector = new Connector({ storage, client, tabs, version, now: () => NOW });
  return { storage, client, connector };
}

describe("(1) a key-metrics answer with GMV but no day points is a soft no-post", () => {
  const range = { start: "2026-12-20", end: "2026-12-26" };
  const job: ReaderJob = { id: "shop_totals", days: ["2026-12-20", "2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-25", "2026-12-26"], catchup: true };

  it("raises no drift, saves no stop, posts nothing; the run outcome says soft_drift", async () => {
    const { storage, client, connector } = connectorSetup();
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    const outcomes = await connector.postReader(job, [reply("shop_key_metrics", NO_POINTS, { period: range })]);
    const line = warn.mock.calls.map((c) => String(c[0])).join("\n");
    warn.mockRestore();
    expect(outcomes["shop_overview:confirmed"]).toBe("soft_drift");
    expect(client.drifts).toEqual([]);
    expect(client.posts).toEqual([]);
    const state = await loadState(storage as never);
    expect(state.stopped.shop_overview).toBeUndefined();
    // the console line names fields only, never a value
    expect(line).toContain("soft_drift:shop_overview");
    expect(line).toContain("confirmed_gmv");
    expect(line).not.toContain("4321000");
  });

  it("(2) is reported once as a soft drift: the range, its day count, the job kind and the answer's field names (no values)", async () => {
    const { client, connector } = connectorSetup();
    vi.spyOn(console, "warn").mockImplementation(() => undefined);
    await connector.postReader(job, [reply("shop_key_metrics", NO_POINTS, { period: range })]);
    vi.restoreAllMocks();
    expect(client.softDrifts).toHaveLength(1);
    const [token, dataset, version, endpoint, detail, count] = client.softDrifts[0] as [string, string, string, string, Drift, number];
    expect([token, dataset, version, endpoint, count]).toEqual(["jci_x", "shop_overview", "0.3.54", "dashboard/key-metrics", 1]);
    expect(detail.missing).toEqual(["key_metrics.points"]);
    expect(detail.unexpected.slice(0, 3)).toEqual(["range:2026-12-20..2026-12-26", "days:7", "kind:catchup"]);
    expect(detail.unexpected).toEqual(expect.arrayContaining(["top:code", "top:data", "top:msg", "km:confirmed_gmv", "km:confirmed_orders", "km:place_gmv"]));
    expect(JSON.stringify(detail)).not.toMatch(/4321000|5000000|\b17\b/);
  });

  it("a scheduled (fresh) read without points is the same soft no-post, its kind named scheduled", () => {
    const [mapped] = mapShopTotals([reply("shop_key_metrics", NO_POINTS, { period: range })], NOW, { id: "shop_totals", days: job.days });
    expect(mapped).toMatchObject({ dataset: "shop_overview", rows: [], drift: null });
    expect(mapped!.softDrift?.unexpected).toContain("kind:scheduled");
  });

  it("(3) a missing GMV metric is still a real drift: reported, the dataset stopped, nothing posted", async () => {
    const { storage, client, connector } = connectorSetup();
    const outcomes = await connector.postReader(job, [reply("shop_key_metrics", NO_GMV, { period: range })]);
    expect(outcomes["shop_overview:confirmed"]).toBe("drift");
    expect(client.drifts).toHaveLength(1);
    expect(client.softDrifts).toEqual([]);
    expect(client.posts).toEqual([]);
    expect((await loadState(storage as never)).stopped.shop_overview?.version).toBe("0.3.54");
  });
});

// -- (4) the catch-up job's requests ------------------------------------------------------------------

function harness(templates: Partial<Record<ReaderEndpoint, Template>>, handler: (request: ReaderRequest) => unknown, start = NOW): { env: ReaderEnv; sent: ReaderRequest[] } {
  let clock = start;
  const sent: ReaderRequest[] = [];
  const sleep = async (ms: number) => {
    clock += ms;
  };
  const now = () => clock;
  const env: ReaderEnv = {
    origin: SC,
    pacer: new Pacer({ sleep, now, random: () => 0 }),
    now,
    session: () => ({ SPC_CDS: "s", SPC_CDS_VER: "2" }),
    hasSession: () => true,
    template: (endpoint) => templates[endpoint],
    waitFor: pollingWaitFor(sleep, now),
    fetch: async (request): Promise<FetchedReaderResponse> => {
      sent.push(request);
      return { status: 200, text: async () => JSON.stringify(handler(request)) };
    },
    pathname: () => "/datacenter/overview",
    pause: async () => undefined,
    random: () => 0,
  };
  return { env, sent };
}

const TEMPLATES = { shop_key_metrics: { query: { period: "yesterday" } }, shop_order_performance: { query: { order_type: "confirmed" } } };
const CATCHUP_DAYS = ["2026-12-24", "2026-12-26", "2026-12-25"];

describe("(4) cause: the catch-up shop_totals job asks Shopee one day per key-metrics request", () => {
  it("a catch-up job sends one single-day key-metrics request per hole day (not one multi-day range)", async () => {
    const h = harness(TEMPLATES, (request) => {
      const start = Number(new URL(request.url).searchParams.get("start_time"));
      const day = CATCHUP_DAYS.find((d) => gmt7DateStart(d) === start) ?? "x";
      return request.endpoint === "shop_key_metrics" ? { code: 0, data: { confirmed_gmv: { value: 1000 * (CATCHUP_DAYS.indexOf(day) + 1) }, confirmed_orders: { value: 1 } } } : { code: 0, data: {} };
    });
    const outcome = await runReaderJob({ id: "shop_totals", days: CATCHUP_DAYS, catchup: true }, h.env);
    expect(outcome.status).toBe("done");
    const metrics = h.sent.filter((r) => r.endpoint === "shop_key_metrics").map((r) => new URL(r.url).searchParams);
    expect(metrics).toHaveLength(3);
    // "today" is 12-29: all three are older days (period=day, end = the next midnight)
    expect(metrics.map((q) => [q.get("period"), q.get("start_time"), q.get("end_time")])).toEqual(
      ["2026-12-24", "2026-12-25", "2026-12-26"].map((d) => ["day", String(gmt7DateStart(d)), String(gmt7DateStart(d) + 86_400)]),
    );
    // each answer is mapped on its own day (headline value of a one-day answer): one confirmed post, three days
    const posts = mapReaderJob({ id: "shop_totals", days: CATCHUP_DAYS, catchup: true }, outcome.responses, NOW);
    const confirmed = posts.find((p) => p.orderType === "confirmed");
    expect(confirmed?.drift).toBeNull();
    expect(confirmed?.rows.map((r) => [r.date, r.sales])).toEqual([["2026-12-24", 1000], ["2026-12-25", 3000], ["2026-12-26", 2000]]);
  });

  it("the scheduled (fresh) job keeps its one range request, as 0.3.53 (past7days, picker bounds)", async () => {
    const h = harness(TEMPLATES, () => ({ code: 0, data: {} }));
    await runReaderJob({ id: "shop_totals", days: CATCHUP_DAYS }, h.env);
    const metrics = h.sent.filter((r) => r.endpoint === "shop_key_metrics").map((r) => new URL(r.url).searchParams);
    expect(metrics).toHaveLength(1);
    expect([metrics[0]!.get("period"), metrics[0]!.get("start_time"), metrics[0]!.get("end_time")]).toEqual(["past7days", String(gmt7DateStart("2026-12-24")), String(gmt7DateStart("2026-12-26") + 86_399)]);
  });

  it("each per-day request uses the captured mydata convention: yesterday = period=yesterday (end +86 399), an older day = period=day (end = next midnight)", async () => {
    // "today" is 2026-12-27 (10:00 GMT+7): 12-26 is yesterday, 12-24 and 12-25 are older days
    const h = harness(TEMPLATES, () => ({ code: 0, data: {} }), Date.UTC(2026, 11, 27, 3, 0, 0));
    await runReaderJob({ id: "shop_totals", days: CATCHUP_DAYS, catchup: true }, h.env);
    const metrics = h.sent.filter((r) => r.endpoint === "shop_key_metrics").map((r) => new URL(r.url).searchParams);
    expect(metrics.map((q) => [q.get("period"), q.get("start_time"), q.get("end_time")])).toEqual([
      ["day", String(gmt7DateStart("2026-12-24")), String(gmt7DateStart("2026-12-25"))],
      ["day", String(gmt7DateStart("2026-12-25")), String(gmt7DateStart("2026-12-26"))],
      ["yesterday", String(gmt7DateStart("2026-12-26")), String(gmt7DateStart("2026-12-26") + 86_399)],
    ]);
  });

  it("per-day answers: a day with points posts, a day without is soft (named), never a drift", () => {
    const withPoints = { code: 0, data: { confirmed_gmv: metric({ "2026-12-24": 9 }), confirmed_orders: metric({ "2026-12-24": 1 }) } };
    const multi = { start: "2026-12-25", end: "2026-12-26" };
    const posts = mapShopTotals(
      [reply("shop_key_metrics", withPoints, { period: { start: "2026-12-24", end: "2026-12-24" } }), reply("shop_key_metrics", NO_POINTS, { period: multi })],
      NOW,
      { id: "shop_totals", days: CATCHUP_DAYS, catchup: true },
    );
    const confirmed = posts.find((p) => p.orderType === "confirmed");
    expect(confirmed?.rows.map((r) => r.date)).toEqual(["2026-12-24"]);
    expect(posts.every((p) => p.drift === null)).toBe(true);
    expect(posts.find((p) => p.softDrift)?.softDrift?.unexpected).toContain("range:2026-12-25..2026-12-26");
  });
});

// -- scheduler: the job kind reaches the page, the retry cap, the 0.3.54 backfill -------------------------

class FakeTabs implements SchedulerTabs {
  nextId = 100;
  opened: { id: number; url: string }[] = [];
  messages: { type: string; job?: ReaderJob }[] = [];
  async open(url: string) {
    const id = this.nextId++;
    this.opened.push({ id, url });
    return id;
  }
  async close() {}
  async send(_tabId: number, message: unknown) {
    this.messages.push(message as { type: string; job?: ReaderJob });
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

function holesAnswer(days: string[]): ReadDays {
  return parseReadDays({ as_of: TODAY, datasets: { shop_overview: { missing: days } }, contract: 2, already_fresh: [], role: "primary" }, TODAY) as ReadDays;
}

const GAP = READER_PAGE_GAP_MS + READER_PAGE_GAP_JITTER_MS + 1;

function schedSetup(options: { version: string; answer: ReadDays; responses: (job: ReaderJob) => ReaderResponse[]; readers?: readonly ReaderId[] }) {
  const storage = new MemoryStorage();
  const tabs = new FakeTabs();
  const clock = { now: NOW };
  const posted: { job: ReaderJob; responses: ReaderResponse[] }[] = [];
  const scheduler = new ReaderScheduler({
    storage,
    tabs,
    alarms: new FakeAlarms(),
    readers: options.readers ?? ["shop_totals"],
    stockRun: false,
    origin: SC,
    version: options.version,
    now: () => clock.now,
    random: () => 0.5,
    backfillBusy: async () => false,
    sink: {
      async reportBlock() {},
      async reportTick() {},
      async readDays() {
        return options.answer;
      },
      async postReader(job: ReaderJob, responses: ReaderResponse[]) {
        posted.push({ job, responses });
        return { "shop_overview:confirmed": responses.length > 0 ? "soft_drift" : "posted" };
      },
    },
  });
  storage.data.token = TOKEN;
  const read = async () => (await loadState(storage as never)).readers;
  const drive = async () => {
    for (let n = 0; n < 60; n += 1) {
      const run = (await read())?.run;
      if (!run) return;
      if (run.current) {
        const tab = tabs.current;
        const job = run.jobs[run.index] as ReaderJob & { lane?: string };
        await scheduler.onTabReady(tab.id, tab.url);
        await scheduler.onResult(tab.id, { job: job?.id, status: "done", responses: job ? options.responses(job) : [] });
      } else {
        clock.now += GAP;
        await scheduler.tick();
      }
    }
  };
  return { storage, tabs, clock, scheduler, read, drive, posted };
}

/** A one-day answer that names GMV but carries neither day points nor a headline value (a one-day soft no-post). */
const NO_DAY_VALUE = { code: 0, data: { confirmed_gmv: { chain_ratio: 0 }, confirmed_orders: { chain_ratio: 0 } } };

/** The soft answers of a catch-up job, one per day as the 0.3.54 reader asks them. */
const softAnswers = (job: ReaderJob): ReaderResponse[] =>
  job.catchup || (job as { lane?: string }).lane === "catchup" ? (job.days ?? []).map((day) => reply("shop_key_metrics", NO_DAY_VALUE, { period: { start: day, end: day } })) : [];

describe("(4) the scheduler tells the page which shop_totals job is the catch-up", () => {
  it("the hole days' job is sent with catchup: true, yesterday's fresh job without it", async () => {
    const ctx = schedSetup({ version: "0.3.54", answer: holesAnswer(HOLES), responses: () => [] });
    await ctx.scheduler.tick();
    await ctx.drive();
    const jobs = ctx.tabs.messages.filter((m) => m.type === "reader-job" && m.job?.id === "shop_totals").map((m) => m.job as ReaderJob);
    expect(jobs.find((j) => (j.days ?? []).includes("2026-12-26"))?.catchup).toBe(true);
    expect(jobs.filter((j) => !j.catchup).flatMap((j) => j.days ?? [])).not.toContain("2026-12-26");
  });
});

describe("(5) retry cap: a hole day that keeps soft-drifting is asked at most SHOP_TOTALS_SOFT_DRIFT_TRIES_PER_DAY times a day", () => {
  it("is a small named cap", () => {
    expect(SHOP_TOTALS_SOFT_DRIFT_TRIES_PER_DAY).toBe(2);
  });

  it("counts each soft try per dataset/day; past the cap the day is not asked again that day; the next day starts again", async () => {
    const ctx = schedSetup({ version: "0.3.54", answer: holesAnswer(HOLES), responses: softAnswers });
    const asked = () => ctx.posted.filter((p) => p.job.id === "shop_totals" && p.job.catchup).flatMap((p) => p.job.days ?? []);
    await ctx.scheduler.tick();
    await ctx.drive();
    expect(asked()).toEqual(expect.arrayContaining(HOLES));
    expect((await ctx.read())?.softTries).toEqual({ day: TODAY, counts: { "shop_overview:2026-12-26": 1, "shop_overview:2026-12-27": 1 } });
    // the seller's second sync: tried again (2 of 2)
    ctx.clock.now += GAP;
    await ctx.scheduler.tick({ manual: true });
    await ctx.drive();
    expect(asked().filter((d) => d === "2026-12-26")).toHaveLength(2);
    expect((await ctx.read())?.softTries?.counts["shop_overview:2026-12-26"]).toBe(2);
    // a third sync the same day: the capped days are not asked
    ctx.clock.now += GAP;
    await ctx.scheduler.tick({ manual: true });
    await ctx.drive();
    expect(asked().filter((d) => d === "2026-12-26")).toHaveLength(2);
    // the next day the count starts again
    ctx.clock.now += 86_400_000;
    await ctx.scheduler.tick();
    await ctx.drive();
    expect(asked().filter((d) => d === "2026-12-26")).toHaveLength(3);
  });
});

describe("(7) backfill: on 0.3.54 the frozen shop_overview days are read again, despite the 0.3.53 local stop", () => {
  const stop = { shop_overview: { version: "0.3.53", at: "2026-12-26T02:15:08Z", unexpected: [], missing: ["key_metrics.points"] } };

  it("the server's holes 12-26+ are planned on the catch-up job and their posts are not refused locally", async () => {
    const ctx = schedSetup({ version: "0.3.54", answer: holesAnswer(HOLES), responses: () => [] });
    ctx.storage.data.stopped = stop;
    await ctx.scheduler.tick();
    const run = (await ctx.read())?.run;
    const days = (run?.jobs ?? []).filter((j) => j.id === "shop_totals").flatMap((j) => j.days ?? []);
    expect(days).toEqual(expect.arrayContaining(HOLES));
    // the Connector on 0.3.54 posts the read days although a 0.3.53 stop is stored
    const { storage, client, connector } = connectorSetup("0.3.54");
    storage.data.stopped = stop;
    const answer = { code: 0, data: { confirmed_gmv: metric({ "2026-12-26": 10, "2026-12-27": 20 }), confirmed_orders: metric({ "2026-12-26": 1, "2026-12-27": 2 }) } };
    const outcomes = await connector.postReader({ id: "shop_totals", days: HOLES, catchup: true }, [reply("shop_key_metrics", answer, { period: { start: "2026-12-26", end: "2026-12-27" } })]);
    expect(outcomes["shop_overview:confirmed"]).toBe("posted");
    expect(client.posts.find((p) => p.dataset === "shop_overview" && p.body.order_type === "confirmed")?.body.rows.map((r) => r.date)).toEqual(HOLES);
  });

  it("contrast: on 0.3.53 the same stop keeps shop_totals out of the plan", async () => {
    const ctx = schedSetup({ version: "0.3.53", answer: holesAnswer(HOLES), responses: () => [] });
    ctx.storage.data.stopped = stop;
    await ctx.scheduler.tick();
    const run = (await ctx.read())?.run;
    expect((run?.jobs ?? []).some((j) => j.id === "shop_totals")).toBe(false);
  });
});

// -- round 3 (verify H1): a one-day answer posts its headline value, never an intra-day point --------------

/** 24 hourly points of one GMT+7 day (the shape of the captured flash-sale key-metrics answer), the 23:00 one = `last`. */
const hourly = (day: string, last: number) =>
  Array.from({ length: 24 }, (_, h) => ({ timestamp: gmt7DateStart(day) + h * 3600, value: h === 23 ? last : h + 100 }));

describe("H1: a one-day range uses each metric's headline value; points only for a multi-day range", () => {
  const oneDay = (day: string) => ({
    code: 0,
    data: {
      confirmed_gmv: { value: 2307, chain_ratio: 0.1, points: hourly(day, 7) },
      confirmed_orders: { value: 3, points: hourly(day, 1) },
      shop_uv: { value: 40, points: hourly(day, 2) },
    },
  });

  it("a one-day period=day answer (catch-up) with 24 hourly points posts the headline 2307, not the 23:00 point", async () => {
    const h = harness(TEMPLATES, (request) => (request.endpoint === "shop_key_metrics" ? oneDay("2026-12-24") : { code: 0, data: {} }), Date.UTC(2026, 11, 27, 3, 0, 0));
    const job: ReaderJob = { id: "shop_totals", days: ["2026-12-24"], catchup: true };
    const outcome = await runReaderJob(job, h.env);
    expect(new URL(h.sent[0]!.url).searchParams.get("period")).toBe("day");
    const confirmed = mapReaderJob(job, outcome.responses, NOW).find((p) => p.orderType === "confirmed");
    expect(confirmed?.rows).toEqual([{ date: "2026-12-24", sales: 2307, orders: 3, sales_per_order: 769, visitors: 40 }]);
  });

  it("the same for a one-day period=yesterday answer (the fresh one-day read)", async () => {
    const h = harness(TEMPLATES, (request) => (request.endpoint === "shop_key_metrics" ? oneDay("2026-12-26") : { code: 0, data: {} }), Date.UTC(2026, 11, 27, 3, 0, 0));
    const job: ReaderJob = { id: "shop_totals", days: ["2026-12-26"] };
    const outcome = await runReaderJob(job, h.env);
    expect(new URL(h.sent[0]!.url).searchParams.get("period")).toBe("yesterday");
    const confirmed = mapReaderJob(job, outcome.responses, NOW).find((p) => p.orderType === "confirmed");
    expect(confirmed?.rows).toEqual([{ date: "2026-12-26", sales: 2307, orders: 3, sales_per_order: 769, visitors: 40 }]);
  });

  it("a one-day answer whose headline is missing or '-' is soft even with points (a point is never used)", () => {
    for (const value of [undefined, "-"]) {
      const body = { code: 0, data: { confirmed_gmv: { ...(value !== undefined ? { value } : {}), points: hourly("2026-12-24", 7) } } };
      const [mapped] = mapShopTotals([reply("shop_key_metrics", body, { period: { start: "2026-12-24", end: "2026-12-24" } })], NOW, { id: "shop_totals", days: ["2026-12-24"], catchup: true });
      expect(mapped).toMatchObject({ rows: [], drift: null });
      expect(mapped!.softDrift?.missing).toEqual(["key_metrics.points"]);
    }
  });

  it("a 7-day fresh answer with daily points is unchanged (one row per day from the points)", () => {
    const days = ["2026-12-20", "2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-25", "2026-12-26"];
    const daily = (base: number) => metric(Object.fromEntries(days.map((d, i) => [d, base + i])));
    const body = { code: 0, data: { confirmed_gmv: daily(1000), confirmed_orders: daily(1) } };
    const [confirmed] = mapShopTotals([reply("shop_key_metrics", body, { period: { start: days[0]!, end: days[6]! } })], NOW, { id: "shop_totals", days });
    expect(confirmed?.rows.map((r) => [r.date, r.sales, r.orders])).toEqual(days.map((d, i) => [d, 1000 + i, 1 + i]));
  });
});

// -- round 5 (verify-r2 M2): the per-day order-performance request uses the same day convention --------------

describe("M2: each per-day order-performance request is sent as its own day (yesterday / period=day)", () => {
  it("a hole of 12-25 with today 12-29 sends order-performance as period=day, end = the next midnight", async () => {
    const h = harness(TEMPLATES, () => ({ code: 0, data: {} }), Date.UTC(2026, 11, 29, 3, 0, 0));
    await runReaderJob({ id: "shop_totals", days: ["2026-12-25"], catchup: true }, h.env);
    const perf = h.sent.filter((r) => r.endpoint === "shop_order_performance").map((r) => new URL(r.url).searchParams);
    expect(perf.map((q) => [q.get("period"), q.get("start_time"), q.get("end_time"), q.get("order_type")])).toEqual([
      ["day", String(gmt7DateStart("2026-12-25")), String(gmt7DateStart("2026-12-26")), "confirmed"],
    ]);
  });

  it("a catch-up over 12-25 and 12-28 (yesterday) sends one order-performance per day, each mapped on its own day", async () => {
    const perfBody = (day: string) => ({ code: 0, data: { cancelled_orders: { value: day === "2026-12-25" ? 2 : 5, points: hourly(day, 9) } } });
    const h = harness(
      TEMPLATES,
      (request) => {
        const start = Number(new URL(request.url).searchParams.get("start_time"));
        const day = ["2026-12-25", "2026-12-28"].find((d) => gmt7DateStart(d) === start) ?? "x";
        return request.endpoint === "shop_key_metrics"
          ? { code: 0, data: { confirmed_gmv: { value: 100 }, confirmed_orders: { value: 1 } } }
          : perfBody(day);
      },
      Date.UTC(2026, 11, 29, 3, 0, 0),
    );
    const job: ReaderJob = { id: "shop_totals", days: ["2026-12-25", "2026-12-28"], catchup: true };
    const outcome = await runReaderJob(job, h.env);
    const perf = h.sent.filter((r) => r.endpoint === "shop_order_performance").map((r) => new URL(r.url).searchParams.get("period"));
    expect(perf).toEqual(["day", "yesterday"]);
    const confirmed = mapReaderJob(job, outcome.responses, NOW).find((p) => p.orderType === "confirmed");
    expect(confirmed?.rows.map((r) => [r.date, r.cancelled_orders])).toEqual([["2026-12-25", 2], ["2026-12-28", 5]]);
  });

  it("the fresh multi-day job keeps one order-performance range request", async () => {
    const h = harness(TEMPLATES, () => ({ code: 0, data: {} }));
    await runReaderJob({ id: "shop_totals", days: CATCHUP_DAYS }, h.env);
    const perf = h.sent.filter((r) => r.endpoint === "shop_order_performance").map((r) => new URL(r.url).searchParams.get("period"));
    expect(perf).toEqual(["past7days"]);
  });
});
