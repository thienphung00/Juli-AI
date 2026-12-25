// Connector 0.3.52 (batch-1222-w4-reads t1): ETL-B9 per-product ads and ETL-B10 product traffic coverage.
// D651: the fresh ads_products job reads yesterday one day per group campaign; the GMV Max per-product
// post is partial (`complete: false`: it holds only GMV Max campaigns); GMV Max pages by `data.next_page_token`
// (capture_cache shopee-ads-gms-products-1225). D650: traffic for every active product each day
// (shopee-item-traffic-zero-1225: explicit zeros for a product the day list omits; -1000000 = unknown).
// D469 D16: the item_performance list ends at an empty page or its total, never at a short page.
// Every shop, campaign, product id and figure here is invented.
import { describe, expect, it } from "vitest";
import {
  adsProductsCampaigns,
  planJobs,
  trafficItemIds,
} from "../src/platforms/shopee/background/scheduler";
import {
  ADS_PRODUCTS_MAX_CAMPAIGNS,
  FRESH_LANE_CAPS,
  READER_PAGE_LOAD_COST_CATCHUP_TAB,
  TRAFFIC_MAX_ITEMS,
} from "../src/platforms/shopee/config";
import type { ReaderEndpoint } from "../src/platforms/shopee/endpoints";
import {
  dayBounds,
  type FetchedReaderResponse,
  pollingWaitFor,
  type ReaderEnv,
  type ReaderJob,
  type ReaderRequest,
  type ReaderResponse,
  runReaderJob,
  type Template,
} from "../src/platforms/shopee/reader";
import { mapItemTraffic, mapReaderJob } from "../src/platforms/shopee/reader-map";
import { Pacer } from "../src/platforms/shopee/runner";
import { adsEntry, adsList, gmsPage, gmsProducts } from "./fixtures/readers/ads_types";

const SC = "https://banhang.shopee.vn";
const SHOP = "5b0c1d2e-3f40-4a51-8b62-7c83d94e0a15";
// 2026-12-03 10:00 GMT+7: yesterday is 2026-12-02
const NOW = Date.UTC(2026, 11, 3, 3, 0, 0);
const YDAY = "2026-12-02";

type Handler = (request: ReaderRequest, index: number) => { status?: number; body?: unknown };

function harness(templates: Partial<Record<ReaderEndpoint, Template>>, handler: Handler, pathname: string) {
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
    pathname: () => pathname,
    random: () => 0,
  };
  return { env, sent };
}

const jsonBody = (r: ReaderRequest) => JSON.parse(r.body as string) as Record<string, unknown>;
const surfaceOf = (r: ReaderRequest) => (jsonBody(r).filter_list as Record<string, unknown>[] | undefined)?.[0]?.campaign_type;
const query = (r: ReaderRequest) => Object.fromEntries(new URL(r.url).searchParams);

// -- B9: the fresh ads_products job ---------------------------------------------------------------

describe("B9 (D651): the fresh ads_products job reads yesterday, one day per group campaign", () => {
  const base = { shopId: SHOP, nowMs: NOW, stopped: new Set<never>(), adsDone: [] as string[], readers: ["ads_products"] as const };

  it("plans yesterday on the fresh job (contract 2 and before)", () => {
    expect(planJobs({ ...base, v2: true })).toEqual([{ id: "ads_products", days: [YDAY] }]);
    expect(planJobs({ ...base, holes: {}, holeRoom: 1000 })).toEqual([{ id: "ads_products", days: [YDAY] }]);
  });

  it("a hole list naming yesterday does not read it twice", () => {
    const holes = { ads_campaign_period: ["2026-11-28", YDAY] };
    const jobs = planJobs({ ...base, holes, holeRoom: 1000 });
    expect(jobs).toEqual([
      { id: "ads_products", days: [YDAY] },
      { id: "ads_products", days: ["2026-11-28"] },
    ]);
  });

  it("yesterday already read today (contract 2) is not asked again: the job keeps the page's own read", () => {
    const jobs = planJobs({ ...base, v2: true, readToday: { ads_campaign_period: [YDAY] } });
    expect(jobs).toEqual([{ id: "ads_products" }]);
  });

  it("with two group campaigns the job sends 3 requests: one replay of the page window, two 1-day reads", async () => {
    const pageBody = { reference_id: "r", campaign_id: 701, start_time: dayBounds("2026-11-26").start_time, end_time: dayBounds(YDAY).end_time };
    const table = (ids: number[]) => ({
      code: 0,
      data: { result_list: ids.map((id) => ({ item_id: id, name: `SP ${id}`, report: { impression: 10, click: 1, cost: 100_000, broad_gmv: 0, broad_order: 0 } })) },
    });
    const h = harness(
      { ads_mpd_products: { query: {}, body: pageBody, lastResponse: table([11]) } },
      () => ({ body: table([12]) }),
      "/portal/marketing/pas/product/manual-mpd/701",
    );
    const job: ReaderJob = { id: "ads_products", campaignIds: ["701", "702"], campaignNames: ["A", "B"], days: [YDAY] };
    const outcome = await runReaderJob(job, h.env);
    expect(outcome.status).toBe("done");
    expect(h.sent).toHaveLength(3);
    const dayReads = h.sent.filter((r) => jsonBody(r).start_time === dayBounds(YDAY).start_time);
    expect(dayReads.map((r) => jsonBody(r).campaign_id)).toEqual([701, 702]);
    // page load + 3 requests stay under the reader's fresh cap
    expect(READER_PAGE_LOAD_COST_CATCHUP_TAB + h.sent.length).toBeLessThanOrEqual(FRESH_LANE_CAPS.ads_products as number);
    const posts = mapReaderJob(job, outcome.responses, NOW);
    const day = posts.find((p) => p.periodStart === YDAY && p.date === YDAY);
    expect(day?.rows.map((r) => [r.campaign_id, r.item_id])).toEqual([
      ["701", "12"],
      ["702", "12"],
    ]);
  });
});

describe("B9-3: the group campaigns the job reads (cap kept at 10, D651)", () => {
  const campaign = (id: number, kind: string) => ({ id: String(id), kind, name: `C${id}` });

  it("only group (mpd) campaigns, at most ADS_PRODUCTS_MAX_CAMPAIGNS, in list order", () => {
    const list = [
      campaign(1, "product"),
      ...Array.from({ length: 12 }, (_, i) => campaign(100 + i, "mpd")),
      campaign(2, "shop"),
      campaign(3, "gms"),
    ];
    const picked = adsProductsCampaigns(list);
    expect(ADS_PRODUCTS_MAX_CAMPAIGNS).toBe(10);
    expect(picked.map((c) => c.id)).toEqual(Array.from({ length: 10 }, (_, i) => String(100 + i)));
    expect(adsProductsCampaigns([campaign(1, "product")])).toEqual([]);
  });

});

// -- B9: GMV Max per product ----------------------------------------------------------------------

const home: Template = {
  query: {},
  body: { start_time: 1, end_time: 2, filter_list: [{ campaign_type: "new_cpc_homepage", state: "all", search_term: "", is_valid_rebate_only: false }], offset: 0, limit: 20 },
  headers: { "x-sample": "h" },
};

function gmsShop(gms: Handler): Handler {
  return (request, index) => {
    if (request.endpoint === "ads_gms_products") return gms(request, index);
    if (request.endpoint === "ads_shop_keywords" || request.endpoint === "ads_report") return { body: { code: 0, data: [] } };
    if (surfaceOf(request) === "product_gms") return { body: adsList([adsEntry(7001, "product_gms")]) };
    if (surfaceOf(request) === undefined || surfaceOf(request) === "new_cpc_homepage") return { body: adsList([adsEntry(4002, "product_mpd")]) };
    return { body: adsList([]) };
  };
}

describe("B9-2 (D651): GMV Max per product, as recorded", () => {
  it("maps the recorded answer: broad and direct GMV and orders, product views and clicks", async () => {
    const h = harness({ ads_homepage: home }, gmsShop(() => ({ body: gmsProducts })), "/portal/marketing/pas/index");
    const job: ReaderJob = { id: "ads", days: [YDAY] };
    const outcome = await runReaderJob(job, h.env);
    const post = mapReaderJob(job, outcome.responses, NOW).find((p) => p.dataset === "ads_campaign_period");
    expect(post).toMatchObject({ endpoint: "product/gms/list_item_product_performance", periodStart: YDAY, date: YDAY, drift: null });
    expect(post!.notice).toBeUndefined();
    expect(post!.rows[0]).toEqual(
      expect.objectContaining({
        campaign_id: "7001",
        item_id: "111",
        ads_impressions: 600,
        ad_clicks: 25,
        ads_expense: 30_000,
        sales: 120_000,
        conversions: 2,
        direct_sales: 90_000,
        direct_conversions: 1,
        product_views: 400,
        product_clicks: 20,
      }),
    );
  });

  it("pages by data.next_page_token, sending it back as the next page's last_token; an empty token is the end", async () => {
    const pages: Record<string, unknown> = { "": gmsPage(10, 1000, "tok-2"), "tok-2": gmsPage(3, 2000, "") };
    const h = harness(
      { ads_homepage: home },
      gmsShop((request) => ({ body: pages[String((jsonBody(request).pagination as { last_token: string }).last_token)] })),
      "/portal/marketing/pas/index",
    );
    const job: ReaderJob = { id: "ads", days: [YDAY] };
    const outcome = await runReaderJob(job, h.env);
    const gms = h.sent.filter((r) => r.endpoint === "ads_gms_products");
    expect(gms.map((r) => (jsonBody(r).pagination as { last_token: string }).last_token)).toEqual(["", "tok-2"]);
    const post = mapReaderJob(job, outcome.responses, NOW).find((p) => p.dataset === "ads_campaign_period");
    expect(post!.rows).toHaveLength(13);
  });

  it("the GMV Max post is partial (complete: false): it never marks the day's per-product ads read", async () => {
    const h = harness({ ads_homepage: home }, gmsShop(() => ({ body: gmsProducts })), "/portal/marketing/pas/index");
    const job: ReaderJob = { id: "ads", days: [YDAY], v2: true };
    const outcome = await runReaderJob(job, h.env);
    const posts = mapReaderJob(job, outcome.responses, NOW);
    const gms = posts.filter((p) => p.dataset === "ads_campaign_period");
    expect(gms).toHaveLength(1);
    expect(gms[0]!.complete).toBe(false);
    expect(gms[0]!.rows).toHaveLength(2);
    // the day's campaign totals stay whole
    expect(posts.find((p) => p.dataset === "ads_campaign_daily")?.complete).toBeUndefined();
  });
});

// -- B10: the traffic items ------------------------------------------------------------------------

describe("B10 (D650): traffic for every active product each day", () => {
  it("every active product, the most viewed first, the rest in list order", () => {
    const active = ["1", "2", "3", "4", "5"];
    expect(trafficItemIds(active, ["4", "9", "2"])).toEqual(["4", "2", "1", "3", "5"]);
  });

  it("a viewed product that is not active is skipped", () => {
    expect(trafficItemIds(["1", "2"], ["9"])).toEqual(["1", "2"]);
  });

  it("with no product list known the viewed products are read, and never more than the cap", () => {
    expect(trafficItemIds([], ["9", "8"])).toEqual(["9", "8"]);
    const many = Array.from({ length: TRAFFIC_MAX_ITEMS + 5 }, (_, i) => String(i + 1));
    expect(trafficItemIds(many, [])).toHaveLength(TRAFFIC_MAX_ITEMS);
  });

  it("50 active products fit the fresh cap: page load + 50 requests", () => {
    const active = Array.from({ length: 50 }, (_, i) => String(i + 1));
    const ids = trafficItemIds(active, ["7", "3"]);
    expect(ids).toHaveLength(50);
    expect(new Set(ids)).toEqual(new Set(active));
    expect(ids.slice(0, 2)).toEqual(["7", "3"]);
    // one traffic request per item per day, plus the page load
    expect(READER_PAGE_LOAD_COST_CATCHUP_TAB + ids.length).toBeLessThanOrEqual(FRESH_LANE_CAPS.item_traffic as number);
  });
});

describe("B10-2 (C3): a product the day list omits answers explicit zeros; -1000000 is unknown", () => {
  const zero = { source: "psd_label_product_card", sales: 0, orders: 0, units: 0, buyers: 0, product_impressions: 0, unique_product_impressions: 0, product_clicks: 0, unique_product_clicks: 0, ctr: -1_000_000, sales_ratio: -1_000_000, sales_pct_diff: -1_000_000 };
  const body = {
    code: 0,
    msg: "ok",
    result: {
      overview: { total_sales: 0, product_card: 0, live: 0, video: 0, affiliate: 0 },
      product_card: { total: zero, breakdown: [{ ...zero, source: "psd_label_search" }] },
      live: { total: { ...zero, source: "psd_label_live" }, breakdown: [] },
    },
  };
  const answer = (itemId: string, b: unknown): ReaderResponse => ({ endpoint: "traffic_details", url: "u", status: 200, body: b, capturedAt: NOW, source: "replay", day: YDAY, itemId });

  it("posts the product-card zeros as a real 0 row; the sentinel ratios are not sent", () => {
    const [post] = mapItemTraffic([answer("31", body)]);
    expect(post!.drift).toBeNull();
    const total = post!.rows.find((r) => r.l1 === "product_card" && r.l2 === "total");
    expect(total).toEqual({ date: YDAY, item_id: "31", l1: "product_card", l2: "total", sales: 0, orders: 0, units: 0, buyers: 0, product_impressions: 0, unique_product_impressions: 0, product_clicks: 0, unique_product_clicks: 0 });
    for (const row of post!.rows) expect(Object.values(row)).not.toContain(-1_000_000);
    // all-zero rows of the other streams are not sent
    expect(post!.rows.some((r) => r.l1 === "live")).toBe(false);
  });

  it("a count Shopee marks -1000000 is unknown (left out), never a number", () => {
    const odd = { ...body, result: { ...body.result, product_card: { total: { ...zero, product_clicks: -1_000_000 }, breakdown: [] } } };
    const [post] = mapItemTraffic([answer("32", odd)]);
    const total = post!.rows.find((r) => r.l2 === "total");
    expect(total).toBeDefined();
    expect("product_clicks" in total!).toBe(false);
    expect(total!.product_impressions).toBe(0);
  });
});

// -- B10: item_performance paging (D469 D16) ------------------------------------------------------

describe("B10 (D16): the day's item_performance list ends at an empty page or its total, not a short page", () => {
  const perf = (id: number) => ({ item_id: id, name: `SP ${id}`, confirmed_sales: 0, impressions: 1, clicks: 0 });
  const pageRows: Record<number, number> = { 1: 10, 2: 4, 3: 6, 4: 0 };

  function lists(total: number | undefined): Handler {
    return (request) => {
      const params = query(request);
      if (request.endpoint === "item_by_source") return { body: { code: 0, msg: "ok", result: { total: 0, item: [] } } };
      const page = Number(params.page_num);
      const n = pageRows[page] ?? 0;
      const items = Array.from({ length: n }, (_, i) => perf(page * 100 + i));
      return { body: { code: 0, msg: "ok", result: { ...(total !== undefined ? { total } : {}), items } } };
    };
  }

  it("a short page in the middle does not end the list: pages 1-4 are read (no total)", async () => {
    const h = harness({}, lists(undefined), "/datacenter/product/traffic");
    const job: ReaderJob = { id: "item_lists", days: [YDAY], v2: true };
    const outcome = await runReaderJob(job, h.env);
    const perfPages = h.sent.filter((r) => r.endpoint === "item_performance").map((r) => query(r).page_num);
    expect(perfPages).toEqual(["1", "2", "3", "4"]);
    const post = mapReaderJob(job, outcome.responses, NOW).find((p) => p.dataset === "item_performance");
    expect(post!.rows).toHaveLength(20);
    expect(post!.complete).toBeUndefined();
  });

  it("the answer's own total still ends it, counted in rows read (a short page before the total does not end it)", async () => {
    const h = harness({}, lists(20), "/datacenter/product/traffic");
    await runReaderJob({ id: "item_lists", days: [YDAY], v2: true }, h.env);
    const perfPages = h.sent.filter((r) => r.endpoint === "item_performance").map((r) => query(r).page_num);
    expect(perfPages).toEqual(["1", "2", "3"]);
  });
});
