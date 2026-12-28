// Connector 0.3.38, K2 follow-up: end-to-end through the scheduler and the real Connector.postReader (unpaid orders, R5),
// the answered-empty ads day, and the market wall / ad-marker fixes. Every shop, id and figure is invented.
import { describe, expect, it } from "vitest";
import { Connector } from "../src/platforms/shopee/background/connector";
import { ReaderScheduler, type SchedulerAlarms, type SchedulerTabs, type TickReport } from "../src/platforms/shopee/background/scheduler";
import { loadState } from "../src/platforms/shopee/background/state";
import { MarketScheduler } from "../src/platforms/shopee/background/market";
import { READER_PAGE_GAP_JITTER_MS, READER_PAGE_GAP_MS, MARKET_JOB_TIMEOUT_MS, type ReaderId } from "../src/platforms/shopee/config";
import type { ReadDays } from "../src/platforms/shopee/background/catchup";
import { GatewayClient, type IngestBody, type TokenInfo } from "../src/platforms/shopee/ingest/client";
import { mapAdsProducts } from "../src/platforms/shopee/ads-products-map";
import { mapReaderJob } from "../src/platforms/shopee/reader-map";
import { mapMarketSearch, trimSearchBody } from "../src/platforms/shopee/market";
import type { ReaderResponse } from "../src/platforms/shopee/reader";
import { gmt7DateStart } from "../src/core/time";
import trafficFixture from "./fixtures/traffic_overview.json";

const SHOP = "5b0c1d2e-3f40-4a51-8b62-7c83d94e0a15";
const SC = "https://banhang.shopee.vn";
const T0 = Date.UTC(2026, 10, 3, 3, 0, 0); // 2026-11-03 10:00 GMT+7
const GAP = READER_PAGE_GAP_MS + READER_PAGE_GAP_JITTER_MS + 1;
const TOKEN: TokenInfo = { token: "jci_x", token_id: "t1", shop_id: SHOP, platform: "shopee", expires_at: "2027-01-10T00:00:00Z", rotate_after: "2026-12-01T00:00:00Z" };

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

class FakeClient extends GatewayClient {
  posts: { dataset: string; body: IngestBody & { complete?: boolean } }[] = [];
  async post(_t: string, dataset: string, body: IngestBody) {
    this.posts.push({ dataset, body });
    return { rows: body.rows.length, duplicate: false };
  }
  async orderRefKey() {
    return { order_ref_key: "a".repeat(64) };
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

const alarms: SchedulerAlarms = { create: async () => undefined, clear: async () => true };

/** A ReaderScheduler whose sink is the real Connector (mapping, hashing, posting), the client a recording fake. */
function setup(readers: readonly ReaderId[], answer: () => ReadDays | undefined) {
  const storage = new MemoryStorage();
  storage.data.token = TOKEN;
  const client = new FakeClient(async () => new Response("{}"));
  const clock = { now: T0 };
  const connector = new Connector({ storage, client, tabs: { sellerCentreTabs: async () => [7], send: async () => undefined }, version: "0.3.38", now: () => clock.now, busy: async () => false });
  const tabs = new FakeTabs();
  const ticks: TickReport[] = [];
  const scheduler = new ReaderScheduler({
    storage,
    tabs,
    alarms,
    readers,
    stockRun: false,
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
      async readDays() {
        return answer();
      },
      postReader: (job, responses) => connector.postReader(job, responses),
      orderRefHasher: () => connector.orderRefHasher(),
    },
  });
  const read = async () => (await loadState(storage)).readers;
  return { scheduler, storage, client, clock, tabs, ticks, read, connector };
}

const v2 = (extra: Partial<ReadDays> = {}): ReadDays => ({ asOf: "2026-11-03", datasets: {}, contract: 2, alreadyFresh: [], role: "primary", ...extra });

describe("R5 end to end: scheduler + reader result + Connector.postReader", () => {
  const trafficAt = (day: string): ReaderResponse => ({
    endpoint: "traffic_overview",
    url: `${SC}/api/mydata/v1/product/traffic/overview/?start_time=${gmt7DateStart(day)}&end_time=${gmt7DateStart(day) + 86400}&period=day&order_type=confirmed`,
    status: 200,
    body: trafficFixture,
    capturedAt: T0,
    source: "replay",
    day,
  });

  async function cut(answer: () => ReadDays | undefined) {
    const ctx = setup(["traffic"], answer);
    await ctx.scheduler.tick();
    const tab = ctx.tabs.current;
    await ctx.scheduler.onTabReady(tab.id, tab.url);
    await ctx.scheduler.onResult(tab.id, { job: "traffic", status: "budget_spent", responses: [trafficAt("2026-10-31"), trafficAt("2026-11-01")] });
    return ctx;
  }

  it("a contract-2 run posts what the reader returned: the finished day whole, the cut day complete:false", async () => {
    const ctx = await cut(() => v2());
    const byDay = Object.fromEntries(ctx.client.posts.map((p) => [p.body.period.end, p.body.complete]));
    expect(byDay).toEqual({ "2026-10-31": undefined, "2026-11-01": false });
    expect("complete" in (ctx.client.posts[0]!.body as object)).toBe(false);
  });

  it("against a v1 answer (or none) nothing is posted and no complete field is sent", async () => {
    const old = await cut(() => ({ asOf: "2026-11-03", datasets: {} }));
    expect(old.client.posts).toEqual([]);
    const none = await cut(() => undefined);
    expect(none.client.posts).toEqual([]);
  });
});

describe("unpaid orders end to end (contract 5, #278)", () => {
  const REF1 = "ab".repeat(8);
  const OLD = Math.floor(T0 / 1000) - 12 * 86_400;
  const card: ReaderResponse = {
    endpoint: "order_cards",
    url: "u",
    status: 200,
    capturedAt: T0,
    source: "page",
    body: { code: 0, data: { list: [{ order_id: "2610010OLD1", order_sn: "2610010OLD1", status: "completed", create_time: OLD - 86_400, complete_time: OLD, items: [{ item_id: 1, quantity: 1, original_price: 10_000, order_price: 10_000 }] }] } },
  } as ReaderResponse;
  const refused: ReaderResponse = { endpoint: "order_income_components", url: "u", status: 200, capturedAt: T0, source: "replay", orderId: "2610010OLD1", body: { code: 7 } } as ReaderResponse;

  it("a named order is queued with its ref, opened, told in unpaid_tries, and leaves the queue when a later daily answer stops naming it", async () => {
    let naming = true;
    const ctx = setup(["orders", "order_income"], () => v2(naming ? { datasets: { order_income_unsettled: ["2026-10-22"] }, unsettled: { "2026-10-22": [REF1] } } : {}));
    // the Connector's own hasher is keyed by the shop's key: take the ref it computes for this order
    const hasher = await ctx.connector.orderRefHasher();
    const ref = await hasher!("2610010OLD1");
    naming = true;
    const ctx2 = setup(["orders", "order_income"], () => v2(naming ? { datasets: { order_income_unsettled: ["2026-10-22"] }, unsettled: { "2026-10-22": [ref] } } : {}));
    await ctx2.scheduler.tick();
    let tab = ctx2.tabs.current;
    await ctx2.scheduler.onTabReady(tab.id, tab.url);
    await ctx2.scheduler.onResult(tab.id, { job: "orders", status: "done", responses: [card] });
    expect((await ctx2.read())?.incomeQueue).toMatchObject([{ id: "2610010OLD1", ref, income: true }]);
    ctx2.clock.now += GAP;
    await ctx2.scheduler.tick();
    expect(ctx2.tabs.current.url).toBe(`${SC}/portal/sale/order/2610010OLD1`);
    tab = ctx2.tabs.current;
    await ctx2.scheduler.onTabReady(tab.id, tab.url);
    await ctx2.scheduler.onResult(tab.id, { job: "order_income", status: "done", responses: [refused] });
    for (let n = 0; n < 10 && (await ctx2.read())?.run; n += 1) {
      ctx2.clock.now += GAP;
      await ctx2.scheduler.tick();
    }
    expect(ctx2.ticks.find((t) => t.kind === "run")?.v2?.unpaid_tries).toEqual([{ ref, result: "not_final" }]);
    expect((await ctx2.read())?.incomeQueue?.map((o) => o.id)).toEqual(["2610010OLD1"]); // still unpaid: stays today
    // next day: Juli does not name it (its pause has not run out, or another computer holds it): it leaves the queue
    naming = false;
    ctx2.clock.now += 24 * 3_600_000;
    ctx2.storage.data.readers = { ...(await ctx2.read())!, run: undefined, lastRunDay: undefined, lastRun: undefined, incomeDay: undefined, ordersDay: undefined, totalsDay: undefined };
    await ctx2.scheduler.tick();
    expect((await ctx2.read())?.incomeQueue ?? []).toEqual([]);
  });
});

describe("ads_campaign_period: an answered-empty day posts 0 rows (contract 4)", () => {
  const day = "2026-11-01";
  const empty = (id: string): ReaderResponse =>
    ({ endpoint: "ads_mpd_products", url: "u", status: 200, body: { code: 0, data: { result_list: [] } }, capturedAt: T0, source: "replay", campaignId: id, campaignName: `C${id}`, period: { start: day, end: day } }) as ReaderResponse;
  const full = (id: string): ReaderResponse =>
    ({ endpoint: "ads_mpd_products", url: "u", status: 200, body: { code: 0, data: { result_list: [{ item_id: 5, name: "x", report: { cost: 100_000 * 10, click: 3 } }] } }, capturedAt: T0, source: "replay", campaignId: id, campaignName: `C${id}`, period: { start: day, end: day } }) as ReaderResponse;
  const job = { id: "ads_products" as const, campaignIds: ["1", "2"], campaignNames: ["C1", "C2"], days: [day], v2: true };

  it("every asked campaign answered an empty table for a 1-day window: one 0-row answeredEmpty post, no drift", () => {
    const posts = mapReaderJob(job, [empty("1"), empty("2")], T0);
    expect(posts).toHaveLength(1);
    expect(posts[0]).toMatchObject({ dataset: "ads_campaign_period", rows: [], drift: null, answeredEmpty: true, periodStart: day, date: day });
  });

  it("a campaign not answered, a v1 run, a cut job, or a multi-day window is not a real zero (nothing posted, no drift)", () => {
    expect(mapReaderJob(job, [empty("1")], T0)[0]).toMatchObject({ rows: [], drift: null });
    expect(mapReaderJob(job, [empty("1")], T0)[0]?.answeredEmpty).toBeUndefined();
    expect(mapReaderJob({ ...job, v2: false }, [empty("1"), empty("2")], T0)[0]?.answeredEmpty).toBeUndefined();
    expect(mapReaderJob({ ...job, budgetCut: true }, [empty("1"), empty("2")], T0)[0]?.answeredEmpty).toBeUndefined();
    const week = (r: ReaderResponse) => ({ ...r, period: { start: "2026-10-26", end: day } }) as ReaderResponse;
    expect(mapReaderJob(job, [week(empty("1")), week(empty("2"))], T0)[0]?.answeredEmpty).toBeUndefined();
    expect(mapAdsProducts([empty("1")], T0)[0]).toMatchObject({ rows: [], drift: null });
  });

  it("an empty campaign next to one with rows keeps the rows and is no drift", () => {
    const posts = mapReaderJob(job, [empty("1"), full("2")], T0);
    expect(posts).toHaveLength(1);
    expect(posts[0]?.drift).toBeNull();
    expect(posts[0]?.rows).toHaveLength(1);
  });

  it("through the Connector the 0-row day is posted (and the outcome says empty)", async () => {
    const ctx = setup(["ads_products"], () => v2());
    const outcomes = await ctx.connector.postReader(job, [empty("1"), empty("2")]);
    expect(Object.values(outcomes)).toEqual(["empty"]);
    expect(ctx.client.posts).toHaveLength(1);
    expect(ctx.client.posts[0]?.body.rows).toEqual([]);
  });

  it("a day older than 30 days that answers empty is unavailable, never a 0-row post", () => {
    const old = (r: ReaderResponse) => ({ ...r, period: { start: "2026-09-01", end: "2026-09-01" } }) as ReaderResponse;
    const posts = mapReaderJob({ ...job, days: ["2026-09-01"] }, [old(empty("1")), old(empty("2"))], T0);
    expect(posts[0]).toMatchObject({ unavailable: "empty_past_30" });
  });
});

describe("market (F1, F4)", () => {
  const PLAN = { enabled: true, max_per_product: 3, products: [{ item_id: "1", keywords: ["gang tay", "hop dung"] }], due_keywords: ["gang tay", "hop dung"] };

  it("F1: a CAPTCHA page seen at a late wake is a wall (cool-down), not a timeout that opens the next page", async () => {
    const storage = new MemoryStorage();
    storage.data.token = TOKEN;
    // 0.3.56 (t2 F4): today's reader pass ran here, so market may run
    storage.data.readers = { lastRunDay: "2026-11-03" };
    const opened: { id: number; url: string }[] = [];
    const inspection = new Map<number, { open: boolean; url?: string }>();
    const clock = { now: T0 };
    const market = new MarketScheduler({
      storage,
      version: "0.3.38",
      now: () => clock.now,
      random: () => 0,
      tabs: {
        open: async (url) => {
          opened.push({ id: 50 + opened.length, url });
          return 50 + opened.length - 1;
        },
        close: async () => undefined,
        send: async () => undefined,
        inspect: async (id) => inspection.get(id) ?? { open: true, url: opened.find((o) => o.id === id)?.url },
      },
      alarms: { create: async () => undefined, clear: async () => undefined },
      plan: async () => PLAN,
      sink: { postMarket: async () => "posted", reportTick: async () => undefined },
      otherBusy: async () => false,
    });
    expect(await market.tick()).toBe("opened");
    inspection.set(50, { open: true, url: "https://shopee.vn/verify/captcha?scene=crawler_item" });
    clock.now += MARKET_JOB_TIMEOUT_MS + 1;
    expect(await market.tick()).toBe("blocked:captcha");
    expect(opened).toHaveLength(1);
    expect((await loadState(storage)).market?.blocked?.reason).toBe("captcha");
  });

  it("F4 (0.3.56): a card marked by a non-zero display_ad_tag (card, item_data or asset) is an ad; deduction_info, adsid and an empty tag are not", () => {
    const card = (extra: Record<string, unknown>, data: Record<string, unknown> = {}) => ({
      itemid: 1,
      shopid: 2,
      item_basic: { itemid: 1, shopid: 2, name: "Gang tay", price: 12_000_000_000 },
      ...extra,
      ...(Object.keys(data).length > 0 ? { item_data: data } : {}),
    });
    const isAdOf = (c: unknown) => mapMarketSearch("k", { error: null, items: [c, card({}), card({})] }, T0).rows[0]?.is_ad;
    expect(isAdOf(card({ display_ad_tag: { text: "Ad" } }))).toBe(true);
    expect(isAdOf(card({}, { display_ad_tag: 1 }))).toBe(true);
    expect(isAdOf(card({ deduction_info: { id: 9 } }))).toBe(false);
    expect(isAdOf(card({}, { adsid: 77 }))).toBe(false);
    expect(isAdOf(card({ display_ad_tag: 0 }))).toBe(false);
    expect(isAdOf(card({}))).toBe(false);
    // the trim carries the tag itself, so the server reads the same verdict
    const trimmed = trimSearchBody({ error: null, items: [card({ display_ad_tag: { text: "Ad" } })] }) as { items: Record<string, unknown>[] };
    expect(trimmed.items[0]?.display_ad_tag).toEqual({ text: "Ad" });
  });
});
