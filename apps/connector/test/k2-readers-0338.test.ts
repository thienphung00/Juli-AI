// Connector 0.3.38, K2 (readers): the contract-2 wiring on the reader side. Every shop, id and figure is invented.
import { describe, expect, it } from "vitest";
import { Connector, type Tabs } from "../src/platforms/shopee/background/connector";
import { unavailableDays } from "../src/platforms/shopee/background/scheduler";
import { AFFILIATE_DAYS_PER_TURN, READER_IDS, READER_DATASETS } from "../src/platforms/shopee/config";
import { GatewayClient, type IngestBody, type TokenInfo } from "../src/platforms/shopee/ingest/client";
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
  withGqlRange,
} from "../src/platforms/shopee/reader";
import type { ReaderEndpoint } from "../src/platforms/shopee/endpoints";
import { gmt7DateStart } from "../src/core/time";
import { Pacer } from "../src/platforms/shopee/runner";
import trafficFixture from "./fixtures/traffic_overview.json";
import type { ReadDaysQuery } from "../src/core/ingest/client";

const SC = "https://banhang.shopee.vn";
// 03/12/2026 10:00 GMT+7: yesterday = 2026-12-02; 2026-11-03 is 30 days old, 2026-11-02 is 31
const NOW = Date.UTC(2026, 11, 3, 3, 0, 0);
const TOKEN: TokenInfo = { token: "jci_x", token_id: "t1", shop_id: "s1", platform: "shopee", expires_at: "2027-03-10T00:00:00Z", rotate_after: "2027-02-01T00:00:00Z" };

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
  queries: (ReadDaysQuery | undefined)[] = [];
  async post(_token: string, dataset: string, body: IngestBody) {
    this.posts.push({ dataset, body });
    return { rows: body.rows.length, duplicate: false };
  }
  async readDays(_token: string, query?: ReadDaysQuery) {
    this.queries.push(query);
    return { as_of: "2026-12-03", datasets: {} };
  }
}

function setup() {
  const storage = new MemoryStorage();
  storage.data.token = TOKEN;
  const client = new FakeClient(async () => new Response("{}"));
  const tabs: Tabs = { sellerCentreTabs: async () => [7], send: async () => undefined };
  const connector = new Connector({ storage, client, tabs, version: "0.3.38", now: () => NOW, busy: async () => false });
  return { client, connector };
}

type Handler = (request: ReaderRequest, index: number) => { status?: number; body?: unknown };

function harness(templates: Partial<Record<ReaderEndpoint, Template>>, handler: Handler, options: { budget?: number } = {}) {
  let clock = NOW;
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
    mydataHeaders: () => ({ "x-sample": "1" }),
    fetch: async (request): Promise<FetchedReaderResponse> => {
      const index = sent.length;
      sent.push(request);
      const answer = handler(request, index);
      return { status: answer.status ?? 200, text: async () => JSON.stringify(answer.body ?? null) };
    },
    pathname: () => "/datacenter/product/traffic",
    ...(options.budget !== undefined ? { budget: { left: options.budget } } : {}),
  };
  return { env, sent };
}

const q = (request: ReaderRequest) => Object.fromEntries(new URL(request.url).searchParams);
const item = (id: number, sales: number) => ({ item_id: id, item_name: `Mau ${id}`, sales, orders: sales ? 1 : 0, product_impressions: 10 + id, product_clicks: 2 });
const perfItem = (id: number, sales: number) => ({ item_id: id, name: `Mau ${id}`, confirmed_sales: sales, confirmed_orders: sales ? 1 : 0, impressions: 10 + id, clicks: 2 });

/** Item lists: every source / the table has `n` rows on page 1 (a short page), nothing after. */
function listAnswers(n: number): Handler {
  return (request) => {
    const params = q(request);
    if (request.endpoint === "item_by_source") {
      const rows = Number(params.page_num) === 1 ? Array.from({ length: n }, (_, i) => item(100 + i, 5000 * (i + 1))) : [];
      return { body: { code: 0, msg: "ok", result: { total: n, item: rows } } };
    }
    const rows = Number(params.page_num) === 1 ? Array.from({ length: n }, (_, i) => perfItem(100 + i, 7000 * (i + 1))) : [];
    return { body: { code: 0, msg: "ok", result: { total: n, items: rows } } };
  };
}

async function readAndMap(job: ReaderJob, env: ReaderEnv) {
  const outcome = await runReaderJob(job, env);
  return { outcome, posts: mapReaderJob(job, outcome.responses, NOW) };
}

describe("K2 wiring", () => {
  it("item_lists is a planned reader with its two datasets, right before item_traffic", () => {
    const ids = [...READER_IDS];
    expect(ids.indexOf("item_lists")).toBe(ids.indexOf("item_traffic") - 1);
    expect(READER_DATASETS.item_lists).toEqual(["item_performance", "item_by_source"]);
  });

  it("Connector.readDays hands the query to the client", async () => {
    const { client, connector } = setup();
    await connector.readDays({ pass: "second", budgetLeft: 120, blocked: ["datacenter"] });
    expect(client.queries).toEqual([{ pass: "second", budgetLeft: 120, blocked: ["datacenter"] }]);
  });

  it("a budget-cut job posts what it read: the cut (last) day incomplete, the finished day whole", async () => {
    const { client, connector } = setup();
    const responses: ReaderResponse[] = [
      { endpoint: "traffic_overview", url: `${SC}/api/mydata/v1/product/traffic/overview/?start_time=${gmt7DateStart("2026-12-01")}&end_time=${gmt7DateStart("2026-12-01") + 86400}&period=day&order_type=confirmed`, status: 200, body: trafficFixture, capturedAt: NOW, source: "replay", day: "2026-12-01" },
      { endpoint: "traffic_overview", url: `${SC}/api/mydata/v1/product/traffic/overview/?start_time=${gmt7DateStart("2026-12-02")}&end_time=${gmt7DateStart("2026-12-02") + 86400}&period=day&order_type=confirmed`, status: 200, body: trafficFixture, capturedAt: NOW, source: "replay", day: "2026-12-02" },
    ];
    const outcomes = await connector.postReader({ id: "traffic", days: ["2026-12-01", "2026-12-02"], budgetCut: true }, responses);
    expect(Object.values(outcomes)).toEqual(["posted", "posted"]);
    const byDay = Object.fromEntries(client.posts.map((p) => [p.body.period.end, p.body.complete]));
    expect(byDay).toEqual({ "2026-12-01": undefined, "2026-12-02": false });
    // a whole post never carries the field
    expect("complete" in (client.posts[0]!.body as object)).toBe(false);
  });
});

describe("item_lists reader (contract 3.3, 3.4)", () => {
  it("reads yesterday with period=yesterday and an older day with period=day, no seller tab, one post per dataset and day", async () => {
    const { env, sent } = harness({}, listAnswers(3));
    const job: ReaderJob = { id: "item_lists", days: ["2026-12-02", "2026-11-20"], v2: true };
    const { outcome, posts } = await readAndMap(job, env);
    expect(outcome.status).toBe("done");
    const yesterday = sent.filter((r) => q(r).start_time === String(gmt7DateStart("2026-12-02")));
    const older = sent.filter((r) => q(r).start_time === String(gmt7DateStart("2026-11-20")));
    expect(yesterday.every((r) => q(r).period === "yesterday" && q(r).end_time === String(gmt7DateStart("2026-12-02") + 86399))).toBe(true);
    expect(older.every((r) => q(r).period === "day" && q(r).end_time === String(gmt7DateStart("2026-11-20") + 86400))).toBe(true);
    // a short page ends each list: 1 performance page + 5 sources, per day
    expect(yesterday.length).toBe(6);
    expect(older.length).toBe(6);
    expect(posts.map((p) => `${p.dataset}:${p.date}`)).toEqual([
      "item_performance:2026-11-20",
      "item_by_source:2026-11-20",
      "item_performance:2026-12-02",
      "item_by_source:2026-12-02",
    ]);
    const bySource = posts.find((p) => p.dataset === "item_by_source" && p.date === "2026-12-02")!;
    expect(new Set(bySource.rows.map((r) => r.source)).size).toBe(5);
    expect(bySource.rows.length).toBe(15);
    expect(posts.every((p) => p.complete === undefined && !p.unavailable)).toBe(true);
  });

  it("pages a long list until a short page or its total", async () => {
    const { env, sent } = harness({}, (request) => {
      const params = q(request);
      const page = Number(params.page_num);
      if (request.endpoint === "item_by_source") return { body: { code: 0, result: { total: 12, item: page === 1 ? Array.from({ length: 10 }, (_, i) => item(i + 1, 100)) : [item(11, 100), item(12, 100)] } } };
      return { body: { code: 0, result: { total: 0, items: [] } } };
    });
    await runReaderJob({ id: "item_lists", days: ["2026-12-02"] }, env);
    const card = sent.filter((r) => r.endpoint === "item_by_source" && q(r).l1_source === "psd_label_product_card");
    expect(card.map((r) => q(r).page_num)).toEqual(["1", "2"]);
  });

  it("no days = yesterday", async () => {
    const { env, sent } = harness({}, listAnswers(1));
    await runReaderJob({ id: "item_lists" }, env);
    expect(new Set(sent.map((r) => q(r).start_time))).toEqual(new Set([String(gmt7DateStart("2026-12-02"))]));
  });

  it("an empty answer for a day <= 30 days old is a real zero: a 0-row post marks it read", async () => {
    const { env } = harness({}, listAnswers(0));
    const { posts } = await readAndMap({ id: "item_lists", days: ["2026-11-03"], v2: true }, env);
    expect(posts.map((p) => [p.dataset, p.rows.length, p.answeredEmpty, p.unavailable, p.complete])).toEqual([
      ["item_performance", 0, true, undefined, undefined],
      ["item_by_source", 0, true, undefined, undefined],
    ]);
    const { client, connector } = setup();
    const outcomes = await connector.postReader({ id: "item_lists", days: ["2026-11-03"], v2: true }, (await runReaderJob({ id: "item_lists", days: ["2026-11-03"] }, harness({}, listAnswers(0)).env)).responses);
    expect(outcomes).toEqual({ "item_performance:2026-11-03": "empty", "item_by_source:2026-11-03": "empty" });
    expect(client.posts.map((p) => [p.dataset, p.body.rows.length])).toEqual([["item_performance", 0], ["item_by_source", 0]]);
  });

  it("an empty (or all-zero) answer for a day older than 30 days is unavailable, never posted", async () => {
    const { client, connector } = setup();
    const done = await runReaderJob({ id: "item_lists", days: ["2026-11-02"] }, harness({}, listAnswers(0)).env);
    const outcomes = await connector.postReader({ id: "item_lists", days: ["2026-11-02"], v2: true }, done.responses);
    expect(outcomes).toEqual({ "item_performance:2026-11-02": "unavailable:empty_past_30", "item_by_source:2026-11-02": "unavailable:empty_past_30" });
    expect(client.posts).toEqual([]);
    expect(unavailableDays(outcomes as Record<string, string>)).toEqual([
      { dataset: "item_performance", day: "2026-11-02", reason: "empty_past_30" },
      { dataset: "item_by_source", day: "2026-11-02", reason: "empty_past_30" },
    ]);
    // zeros everywhere past 30 days read the same as empty
    const zeros = await runReaderJob(
      { id: "item_lists", days: ["2026-11-02"] },
      harness({}, (request) => (request.endpoint === "item_by_source" ? { body: { code: 0, result: { total: 1, item: [{ item_id: 5, item_name: "Z", sales: 0, orders: 0, product_impressions: 0, product_clicks: 0 }] } } } : { body: { code: 0, result: { total: 1, items: [{ item_id: 5, name: "Z", confirmed_sales: 0, impressions: 0, clicks: 0 }] } } })).env,
    );
    const zeroPosts = mapReaderJob({ id: "item_lists", days: ["2026-11-02"] }, zeros.responses, NOW);
    expect(zeroPosts.every((p) => p.unavailable === "empty_past_30" && p.rows.length === 0)).toBe(true);
    // but the same data 31 days old that is not zero is posted
    const real = await readAndMap({ id: "item_lists", days: ["2026-11-02"] }, harness({}, listAnswers(2)).env);
    expect(real.posts.every((p) => !p.unavailable && p.rows.length > 0)).toBe(true);
  });

  it("a budget stop keeps what was read and the cut day posts incomplete (v2 only)", async () => {
    // the budget covers the performance table and 2 of the 5 sources
    const { env } = harness({}, listAnswers(2), { budget: 3 });
    const outcome = await runReaderJob({ id: "item_lists", days: ["2026-12-02"] }, env);
    expect(outcome.status).toBe("budget_spent");
    expect(outcome.responses.length).toBe(3);
    const cut = mapReaderJob({ id: "item_lists", days: ["2026-12-02"], v2: true, budgetCut: true }, outcome.responses, NOW);
    expect(cut.find((p) => p.dataset === "item_by_source")?.complete).toBe(false);
    expect(cut.find((p) => p.dataset === "item_performance")?.complete).toBeUndefined();
    // against a v1 backend nothing carries the flag
    const v1 = mapReaderJob({ id: "item_lists", days: ["2026-12-02"] }, outcome.responses, NOW);
    expect(v1.every((p) => p.complete === undefined)).toBe(true);
  });

  it("an error answer is not a day read (no post)", async () => {
    const { env } = harness({}, () => ({ body: { code: 10006, msg: "bad" } }));
    const { posts } = await readAndMap({ id: "item_lists", days: ["2026-12-02"], v2: true }, env);
    expect(posts).toEqual([]);
  });
});

describe("item_traffic completeness and past-30 zeros (contract 3.4, 4)", () => {
  const detail = (impr: number) => ({ code: 0, result: { product_card: { total: { product_impressions: impr, product_clicks: 0, sales: 0, orders: 0, units: 0, buyers: 0 } } } });

  it("a day where an item was not read posts incomplete (v2); a day of zeros past 30 days is unavailable", async () => {
    const day = "2026-12-02";
    const responses: ReaderResponse[] = [
      { endpoint: "traffic_details", url: "u", status: 200, body: detail(5), capturedAt: NOW, source: "replay", day, itemId: "1001" },
      { endpoint: "traffic_details", url: "u", status: 200, body: detail(5), capturedAt: NOW, source: "replay", day: "2026-10-01", itemId: "1001" },
      { endpoint: "traffic_details", url: "u", status: 200, body: detail(0), capturedAt: NOW, source: "replay", day: "2026-10-01", itemId: "1002" },
    ];
    const job: ReaderJob = { id: "item_traffic", days: [day, "2026-10-01"], itemIds: ["1001", "1002"], v2: true };
    const posts = mapReaderJob(job, responses, NOW);
    const byDay = Object.fromEntries(posts.map((p) => [p.date, p]));
    expect(byDay[day]?.complete).toBe(false); // item 1002 was not asked
    expect(byDay["2026-10-01"]?.complete).toBeUndefined(); // both items answered
    expect(byDay["2026-10-01"]?.unavailable).toBeUndefined(); // 1001 has impressions: real data
    const zero = mapReaderJob(
      { ...job, days: ["2026-10-01"] },
      responses.filter((r) => r.day === "2026-10-01").map((r) => ({ ...r, body: detail(0) })),
      NOW,
    );
    expect(zero[0]?.unavailable).toBe("empty_past_30");
    // an old backend (no v2): the same read as in 0.3.37, no flag
    expect(mapReaderJob({ ...job, v2: false }, responses, NOW).every((p) => p.complete === undefined)).toBe(true);
  });
});

describe("affiliate old-day replay (contract 3.5, P3 / P3b)", () => {
  const dashboardDay = (ymd: string, orders: number) => ({ code: 0, data: { list: [{ ymd, order_count: orders, actual_amount: orders * 150000, gross_item_sold: orders }] } });

  it("affiliate_dashboard: seller_daily per day with end = start + 86399, at most 3 days a turn, one post per day", async () => {
    const days = ["2026-12-02", "2026-12-01", "2026-11-30", "2026-11-29"];
    const { env, sent } = harness(
      { affiliate_seller_daily: { query: { is_real_time: "1", start_time: "1", end_time: "2" } } },
      (request) => {
        const day = new Date((Number(q(request).start_time) + 7 * 3600) * 1000).toISOString().slice(0, 10).replace(/-/g, "");
        return { body: dashboardDay(day, 2) };
      },
    );
    const job: ReaderJob = { id: "affiliate_dashboard", days, v2: true };
    const { outcome, posts } = await readAndMap(job, env);
    expect(outcome.status).toBe("done");
    expect(AFFILIATE_DAYS_PER_TURN).toBe(3);
    expect(sent.length).toBe(3);
    for (const request of sent) {
      expect(request.method).toBe("GET");
      expect(new URL(request.url).pathname).toBe("/api/v3/affiliateplatform/dashboard/seller_daily");
      // the contract shape wins over the page's real-time view
      expect(q(request)).toMatchObject({ is_real_time: "0", order_type: "2", channel: "0" });
      expect(Number(q(request).end_time) - Number(q(request).start_time)).toBe(86399);
    }
    expect(posts.map((p) => [p.dataset, p.date, p.rows.length, p.complete])).toEqual([
      ["affiliate_shop_period", "2026-11-30", 1, undefined],
      ["affiliate_shop_period", "2026-12-01", 1, undefined],
      ["affiliate_shop_period", "2026-12-02", 1, undefined],
    ]);
    const { connector, client } = setup();
    const outcomes = await connector.postReader(job, outcome.responses);
    expect(outcomes).toEqual({
      "affiliate_shop_period:2026-11-30": "posted",
      "affiliate_shop_period:2026-12-01": "posted",
      "affiliate_shop_period:2026-12-02": "posted",
    });
    expect(client.posts.length).toBe(3);
  });

  it("affiliate_products: pages a day until a short page and posts one merged day", async () => {
    const row = (id: number) => ({ item_id: id, gmv: 200000 + id, orders: 1, sale: 1, clicks: 3, price: 150000, spend: 9000 });
    const { env, sent } = harness({}, (request) => {
      const page = Number(q(request).page_num);
      return { body: { code: 0, data: { list: page === 1 ? Array.from({ length: 20 }, (_, i) => row(100 + i)) : [row(200), row(201)] } } };
    });
    const job: ReaderJob = { id: "affiliate_products", days: ["2026-12-02"], v2: true };
    const { posts } = await readAndMap(job, env);
    expect(sent.map((r) => q(r).page_num)).toEqual(["1", "2"]);
    expect(q(sent[0]!)).toMatchObject({ sort_rule: "2", page_size: "20", period_type: "1", has_meta_feature: "1", sm_parameter: "0" });
    expect(posts.length).toBe(1);
    expect(posts[0]!.dataset).toBe("affiliate_product_period");
    expect(posts[0]!.rows.length).toBe(22);
    expect(posts[0]!.complete).toBeUndefined();
  });

  it("affiliate_products: a list longer than the page cap is incomplete (v2)", async () => {
    const row = (id: number) => ({ item_id: id, gmv: 200000, orders: 1, sale: 1, clicks: 3, price: 150000, spend: 9000 });
    const { env, sent } = harness({}, () => ({ body: { code: 0, data: { list: Array.from({ length: 20 }, (_, i) => row(100 + i)) } } }));
    const { posts } = await readAndMap({ id: "affiliate_products", days: ["2026-12-02"], v2: true }, env);
    expect(sent.length).toBe(5);
    expect(posts[0]!.complete).toBe(false);
  });

  it("affiliate_kols: the partner list (not top5), partner rows without a creator name", async () => {
    const { env, sent } = harness({}, () => ({ body: { code: 0, data: { list: [{ affiliate_id: 77, shopee_username: "kol_a", display_name: "Ten That", gmv: 300000, orders: 2, est_commission: 15000, clicks: 9 }] } } }));
    const { posts } = await readAndMap({ id: "affiliate_kols", days: ["2026-12-02"], v2: true }, env);
    expect(new URL(sent[0]!.url).pathname).toBe("/api/v3/affiliateplatform/dashboard/affiliate_performance");
    expect(q(sent[0]!)).toMatchObject({ page_size: "20", sort_rule: "3", period_type: "1", order_type: "2", channel: "0" });
    expect(posts[0]!.dataset).toBe("affiliate_partner_period");
    expect(JSON.stringify(posts[0]!.rows)).not.toContain("Ten That");
  });

  it("affiliate_commissions: the page's own GraphQL, only the range, page and commissionType changed", async () => {
    const template: Template = {
      query: { q: "QueryCommissionList" },
      body: { operationName: "QueryCommissionList", query: "query QueryCommissionList($commissionType: String){ x }", variables: { commissionType: "TARGET_COMMISSION", startTime: "100", endTime: "200", pageNum: 1, pageSize: 20, sortRule: "SORT_BY_ITEM_SOLD" } },
      headers: { "x-sample": "1" },
    };
    const { env, sent } = harness({ affiliate_commission_list: template }, () => ({ body: { data: { queryCommissionList: { pagination: {}, list: [{ commissionId: "9", itemSold: 2, orderAmount: 300000, estCommission: 12000, affiliates: 1 }] } } } }));
    const { posts } = await readAndMap({ id: "affiliate_commissions", days: ["2026-12-01"], v2: true }, env);
    expect(sent.length).toBe(1);
    const body = JSON.parse(sent[0]!.body as string);
    expect(body.query).toBe(template.body && (template.body as { query: string }).query);
    expect(body.variables).toEqual({
      commissionType: "OPEN_CAMPAIGN",
      startTime: String(gmt7DateStart("2026-12-01")),
      endTime: String(gmt7DateStart("2026-12-01") + 86399),
      pageNum: 1,
      pageSize: 20,
      sortRule: "SORT_BY_ITEM_SOLD",
    });
    expect(new URL(sent[0]!.url).searchParams.get("q")).toBe("QueryCommissionList");
    expect(posts.length).toBe(1);
    expect(posts[0]!.dataset).toBe("affiliate_commission_period");
  });

  it("a GraphQL replay without the page's own request is not sent (needs_template)", async () => {
    const { env, sent } = harness({}, () => ({ body: {} }));
    const outcome = await runReaderJob({ id: "affiliate_content", days: ["2026-12-01"] }, env);
    expect(outcome.status).toBe("needs_template");
    expect(sent).toEqual([]);
  });

  it("affiliate_content: variables nested anywhere are re-ranged keeping each value's type", () => {
    const variables = { input: { timeRange: { startTime: 1, endTime: 2 } }, other: "x" };
    expect(withGqlRange(variables, 10, 20)).toEqual({ input: { timeRange: { startTime: 10, endTime: 20 } }, other: "x" });
    expect(withGqlRange({ startTime: "1", endTime: "2" }, 10, 20)).toEqual({ startTime: "10", endTime: "20" });
  });

  it("an empty day older than 30 days is unavailable (nothing posted); a day <= 30 days old posts a 0-row day", async () => {
    const empty = { code: 0, data: { list: [] } };
    const { env } = harness({}, () => ({ body: empty }));
    const job: ReaderJob = { id: "affiliate_products", days: ["2026-11-03", "2026-11-02"], v2: true };
    const done = await runReaderJob(job, env);
    const { client, connector } = setup();
    const outcomes = await connector.postReader(job, done.responses);
    expect(outcomes).toEqual({ "affiliate_product_period:2026-11-03": "empty", "affiliate_product_period:2026-11-02": "unavailable:empty_past_30" });
    expect(client.posts.map((p) => [p.dataset, p.body.period.end, p.body.rows.length])).toEqual([["affiliate_product_period", "2026-11-03", 0]]);
  });

  it("a catch-up job with no days keeps the page's own answer (the daily read is unchanged)", async () => {
    const { env, sent } = harness(
      { affiliate_item_detail: { query: { start_time: String(gmt7DateStart("2026-12-02")), end_time: String(gmt7DateStart("2026-12-02") + 86399) }, lastResponse: { code: 0, data: { list: [{ item_id: 5, gmv: 100000, orders: 1, sale: 1, clicks: 2 }] } } } },
      () => ({ body: {} }),
    );
    const { posts } = await readAndMap({ id: "affiliate_products" }, env);
    expect(sent).toEqual([]);
    expect(posts[0]!.dataset).toBe("affiliate_product_period");
    expect(posts[0]!.rows.length).toBe(1);
  });
});

describe("market parser, live shape (P7, invented values)", () => {
  const card = (id: number) => ({
    itemid: id,
    shopid: 900 + id,
    item_basic: null,
    adsid: null,
    campaignid: null,
    item_card_displayed_asset: { name: `San pham mau ${id}`, image: "img_x" },
    item_data: {
      item_card_display_price: { price: 11_300_000_000, strikethrough_price: 14_000_000_000, discount: 19 },
      item_card_display_sold_count: { monthly_sold_count: 200, historical_sold_count: 5000, monthly_sold_count_text: "200+ da ban/thang" },
      item_rating: { rating_star: 4.86 },
      shop_data: { shop_name: "Shop mau" },
    },
  });
  it("reads name, price / 100 000, sold, shop from item_card_displayed_asset / item_data", async () => {
    const { mapMarketSearch, trimSearchBody } = await import("../src/platforms/shopee/market");
    const body = { error: null, items: [card(1), card(2)] };
    for (const input of [body, trimSearchBody(body)]) {
      const post = mapMarketSearch("tu khoa", input, NOW);
      expect(post.drift).toBeNull();
      expect(post.rows[0]).toMatchObject({ item_id: "1", title: "San pham mau 1", price: 113000, shop_id: "901", shop_title: "Shop mau", sold_monthly: 200, sold_lifetime: 5000, is_ad: false, price_before_discount: 140000, rating: 4.86 });
    }
  });
});
