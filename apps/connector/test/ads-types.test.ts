// batch 7 (7-B, D366 / D367): every Shopee ads type is read -- DVHT Sản phẩm (the page's own list),
// DVHT Shop+ (list + keywords), DVHT Livestream, and the automatic shop-level campaign (per product).
// Fixtures: test/fixtures/readers/ads_types.ts (synthetic, each headed with the evidence it rests on).
import { describe, expect, it } from "vitest";
import { isReadOnlyPasPath, READER_ENDPOINTS, type ReaderEndpoint } from "../src/platforms/shopee/endpoints";
import {
  adsSurfaceFilter,
  dayBounds,
  type FetchedReaderResponse,
  pollingWaitFor,
  type ReaderEnv,
  type ReaderRequest,
  type ReaderResponse,
  runReaderJob,
  shopPlusCampaigns,
  type Template,
} from "../src/platforms/shopee/reader";
import { adsDayAnswer, mapAdsDaily, mapReaderJob } from "../src/platforms/shopee/reader-map";
import { mapShopKeywords } from "../src/platforms/shopee/ads-keywords-map";
import { mapAdsProducts } from "../src/platforms/shopee/ads-products-map";
import { Pacer } from "../src/platforms/shopee/runner";
import { adsEntry, adsList, gmsProducts, livestreamExtra, shopKeywordReport, shopKeywordSettings, shopPlusExtra } from "./fixtures/readers/ads_types";

const SC = "https://banhang.shopee.vn";
const DAY = "2026-11-02";

type Handler = (request: ReaderRequest) => { status?: number; body?: unknown };

function harness(templates: Partial<Record<ReaderEndpoint, Template>>, handler: Handler) {
  // 2026-11-06 10:00 GMT+7
  let clock = Date.UTC(2026, 10, 6, 3, 0, 0);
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
      const answer = handler(request);
      return { status: answer.status ?? 200, text: async () => JSON.stringify(answer.body ?? null) };
    },
    pathname: () => "/portal/marketing/pas/index",
  };
  return { env, sent };
}

const body = (r: ReaderRequest) => JSON.parse(r.body as string) as Record<string, unknown>;
const surfaceOf = (r: ReaderRequest) => (body(r).filter_list as Record<string, unknown>[] | undefined)?.[0]?.campaign_type;

// The page's own (product) list query, as the ads page sends it (capture 2026-12-08).
const home: Template = {
  query: {},
  body: {
    start_time: 1,
    end_time: 2,
    filter_list: [{ campaign_type: "new_cpc_homepage", state: "all", search_term: "", is_valid_rebate_only: false }],
    offset: 0,
    limit: 20,
  },
  headers: { "x-sample": "h" },
};

/** One answer per ads type: product ads, Shop+ (2 campaigns, one ended), Livestream, automatic campaign. */
function byType(request: ReaderRequest): { status?: number; body?: unknown } {
  if (request.endpoint === "ads_shop_keywords") return { body: shopKeywordSettings };
  if (request.endpoint === "ads_report") return { body: shopKeywordReport };
  if (request.endpoint === "ads_gms_products") return { body: gmsProducts };
  switch (surfaceOf(request)) {
    case "shop_homepage":
      return { body: adsList([adsEntry(5001, "shop_manual", shopPlusExtra), adsEntry(5002, "shop_manual", { ...shopPlusExtra, state: "ended" })]) };
    case "live_stream_homepage":
      return { body: adsList([adsEntry(6001, "live_stream", livestreamExtra)]) };
    case "product_gms":
      return { body: adsList([adsEntry(7001, "product_gms", { campaign: { campaign_id: 7001, daily_budget: 0 } })]) };
    default:
      return { body: adsList([adsEntry(4001, "product_manual"), adsEntry(4002, "product_mpd")]) };
  }
}

describe("B4 / D366: every ads type's list is read for the same day", () => {
  it("the page's own list first, then Shop+, Livestream and the automatic campaign, only campaign_type changed", async () => {
    const h = harness({ ads_homepage: home }, byType);
    const outcome = await runReaderJob({ id: "ads", days: [DAY] }, h.env);
    expect(outcome.status).toBe("done");
    const lists = h.sent.filter((r) => r.endpoint === "ads_homepage");
    expect(lists.map(surfaceOf)).toEqual(["new_cpc_homepage", "shop_homepage", "live_stream_homepage", "product_gms"]);
    for (const request of lists.slice(1)) {
      expect(body(request)).toMatchObject({ ...dayBounds(DAY), offset: 0, limit: 20 });
      expect((body(request).filter_list as unknown[])[0]).toEqual({
        campaign_type: surfaceOf(request),
        state: "all",
        search_term: "",
        is_valid_rebate_only: false,
      });
      expect(request.headers["x-sample"]).toBe("h");
    }
    const tagged = outcome.responses.filter((r) => r.endpoint === "ads_homepage").map((r) => r.adsSurface);
    expect(tagged).toEqual([undefined, "shop_homepage", "live_stream_homepage", "product_gms"]);
  });

  it("with no page query seen, each type gets the filter the page sends", () => {
    expect(adsSurfaceFilter({ filter_list: [] }, "live_stream_homepage")).toEqual([
      { campaign_type: "live_stream_homepage", state: "all", search_term: "", is_valid_rebate_only: false },
    ]);
  });

  it("every type's campaigns land in the day's ads_campaign_daily post, tagged with Shopee's own type", async () => {
    const h = harness({ ads_homepage: home }, byType);
    const outcome = await runReaderJob({ id: "ads", days: [DAY] }, h.env);
    const [daily] = mapAdsDaily(outcome.responses);
    expect(daily).toMatchObject({ dataset: "ads_campaign_daily", date: DAY, drift: null });
    const types = Object.fromEntries(daily!.rows.map((r) => [r.campaign_id, r.ad_type]));
    expect(types).toEqual({
      "4001": "product_manual",
      "4002": "product_mpd",
      "5001": "shop_manual",
      "5002": "shop_manual",
      "6001": "live_stream",
      "7001": "product_gms",
    });
    // spend per campaign, VND (x100 000 divided out): each type adds up into ads spend, split per campaign
    expect(daily!.rows.every((r) => r.cost === 50_000)).toBe(true);
    expect(daily!.rows.find((r) => r.campaign_id === "6001")?.ad_subtype).toBe("live_stream_homepage__max_gmv__simple");
  });

  it("a type Shopee refuses (not enabled for the shop) is skipped: the job is done, the day still read", async () => {
    const h = harness({ ads_homepage: home }, (request) =>
      surfaceOf(request) === "live_stream_homepage" ? { body: { code: 5, msg: "invalid param" } } : byType(request),
    );
    const outcome = await runReaderJob({ id: "ads", days: [DAY] }, h.env);
    expect(outcome.status).toBe("done");
    expect(mapAdsDaily(outcome.responses)[0]!.rows.some((r) => r.ad_type === "live_stream")).toBe(false);
  });

  it("only the page's own list decides whether a day was read (the other types never complete it)", () => {
    const reply = (surface: ReaderResponse["adsSurface"], entries: unknown[]): ReaderResponse => ({
      endpoint: "ads_homepage",
      url: `${SC}/x`,
      status: 200,
      body: adsList(entries),
      capturedAt: 0,
      source: "replay",
      day: DAY,
      ...(surface ? { adsSurface: surface } : {}),
    });
    const onlyOthers = [reply("shop_homepage", [adsEntry(5001, "shop_manual")]), reply("live_stream_homepage", [])];
    expect(adsDayAnswer(onlyOthers, DAY)).toMatchObject({ withId: 0, complete: false });
    const withOwn = [reply(undefined, [adsEntry(4001, "product_manual")]), ...onlyOthers];
    expect(adsDayAnswer(withOwn, DAY)).toMatchObject({ withId: 1, complete: true });
  });

  it("the other types are read only after every regular day's own list, and never spend its budget", async () => {
    const h = harness({ ads_homepage: home }, byType);
    h.env.budget = { left: 4 };
    const outcome = await runReaderJob({ id: "ads", days: [DAY, "2026-11-01"] }, h.env);
    expect(outcome.status).toBe("done");
    const lists = h.sent.filter((r) => r.endpoint === "ads_homepage");
    // both days' own lists first; the 2 requests left go to the first day's other types
    expect(lists.map((r) => [body(r).start_time, surfaceOf(r)])).toEqual([
      [dayBounds(DAY).start_time, "new_cpc_homepage"],
      [dayBounds("2026-11-01").start_time, "new_cpc_homepage"],
      [dayBounds(DAY).start_time, "shop_homepage"],
      [dayBounds(DAY).start_time, "live_stream_homepage"],
    ]);
  });
});

describe("verifier 7-B: a refusal of another ads type never blocks the job", () => {
  it("a 403 on the Shop+ list keeps the own list's rows posted, stops the other extra reads, job done + soft notice", async () => {
    const h = harness({ ads_homepage: home }, (request) =>
      surfaceOf(request) === "shop_homepage" ? { status: 403, body: { error: 1, msg: "forbidden" } } : byType(request),
    );
    const outcome = await runReaderJob({ id: "ads", days: [DAY] }, h.env);
    expect(outcome.status).toBe("done");
    // nothing else beside the own list is read after the refusal (no Livestream, automatic campaign or keywords)
    expect(h.sent.map((r) => (r.endpoint === "ads_homepage" ? surfaceOf(r) : r.endpoint))).toEqual(["new_cpc_homepage", "shop_homepage"]);
    const posts = mapReaderJob({ id: "ads", days: [DAY] }, outcome.responses, 0);
    const daily = posts.find((p) => p.dataset === "ads_campaign_daily");
    expect(daily).toMatchObject({ date: DAY, drift: null, notice: "soft_refused:ads:shop_homepage:http_403" });
    expect(daily!.rows.map((r) => r.campaign_id)).toEqual(["4001", "4002"]);
    expect(posts.every((p) => p.drift === null)).toBe(true);
  });

  it("a 403 without a body (or a 429) on another type is the same soft stop", async () => {
    for (const refusal of [{ status: 403, body: null }, { status: 429, body: {} }]) {
      const h = harness({ ads_homepage: home }, (request) => (surfaceOf(request) === "live_stream_homepage" ? refusal : byType(request)));
      const outcome = await runReaderJob({ id: "ads", days: [DAY] }, h.env);
      expect(outcome.status).toBe("done");
      expect(h.sent.some((r) => r.endpoint === "ads_shop_keywords" || r.endpoint === "ads_gms_products")).toBe(false);
    }
  });

  it("a refused keyword read stops the keyword reads only: the job is done", async () => {
    const h = harness({ ads_homepage: home }, (request) => (request.endpoint === "ads_shop_keywords" ? { status: 403, body: null } : byType(request)));
    const outcome = await runReaderJob({ id: "ads", days: [DAY] }, h.env);
    expect(outcome.status).toBe("done");
    expect(h.sent.filter((r) => r.endpoint === "ads_shop_keywords")).toHaveLength(1);
    expect(h.sent.some((r) => r.endpoint === "ads_report")).toBe(false);
  });

  it("Shopee's verification page (anti-fraud code) on another type still stops the job as a CAPTCHA", async () => {
    const h = harness({ ads_homepage: home }, (request) =>
      surfaceOf(request) === "shop_homepage" ? { status: 403, body: { error: 90309999 } } : byType(request),
    );
    const outcome = await runReaderJob({ id: "ads", days: [DAY] }, h.env);
    expect(outcome.status).toBe("blocked_captcha");
  });

  it("a CAPTCHA on the page's own list still blocks the job, and no other type is read", async () => {
    const h = harness({ ads_homepage: home }, (request) => (surfaceOf(request) === "new_cpc_homepage" ? { status: 403, body: null } : byType(request)));
    const outcome = await runReaderJob({ id: "ads", days: [DAY] }, h.env);
    expect(outcome.status).toBe("blocked_captcha");
    expect(h.sent).toHaveLength(1);
  });

  it("a rate answer on the page's own list still blocks the job", async () => {
    const h = harness({ ads_homepage: home }, (request) => (surfaceOf(request) === "new_cpc_homepage" ? { status: 429, body: {} } : byType(request)));
    expect((await runReaderJob({ id: "ads", days: [DAY] }, h.env)).status).toBe("blocked_rate");
  });
});

describe("B3: DVHT Shop+ keywords", () => {
  it("reads each running / paused Shop+ campaign's keyword settings and keyword report (detail type 'shop')", async () => {
    const h = harness({ ads_homepage: home }, byType);
    await runReaderJob({ id: "ads", days: [DAY] }, h.env);
    const settings = h.sent.filter((r) => r.endpoint === "ads_shop_keywords");
    const reports = h.sent.filter((r) => r.endpoint === "ads_report");
    // the ended campaign 5002 is not read
    expect(settings.map(body)).toEqual([{ campaign_id: 5001 }]);
    expect(reports).toHaveLength(1);
    // the last 30 finished GMT+7 days before 2026-11-06
    expect(body(reports[0]!)).toEqual({
      start_time: dayBounds("2026-10-07").start_time,
      end_time: dayBounds("2026-11-05").end_time,
      campaign_type: "shop",
      agg_type: "keyword",
      filter_params: { campaign_id: 5001 },
      need_ratio: false,
    });
    for (const request of [...settings, ...reports]) {
      expect(isReadOnlyPasPath(new URL(request.publicUrl).pathname)).toBe(true);
      expect(request.method).toBe("POST");
    }
  });

  it("only Shop+ entries of the Shop+ list count as Shop+ campaigns", () => {
    const reply = (entries: unknown[]): ReaderResponse => ({
      endpoint: "ads_homepage",
      url: `${SC}/x`,
      status: 200,
      body: adsList(entries),
      capturedAt: 0,
      source: "replay",
      adsSurface: "shop_homepage",
    });
    const own = { ...reply([adsEntry(4001, "shop_manual")]), adsSurface: undefined };
    expect(shopPlusCampaigns([own, reply([adsEntry(5001, "shop_manual", { state: "paused" }), adsEntry(6001, "live_stream")])])).toEqual([
      { id: "5001", name: "Chiến dịch 5001" },
    ]);
  });

  it("maps one ads_keyword_period post: settings and report joined per keyword, money in VND", async () => {
    const h = harness({ ads_homepage: home }, byType);
    const outcome = await runReaderJob({ id: "ads", days: [DAY] }, h.env);
    const posts = mapReaderJob({ id: "ads", days: [DAY] }, outcome.responses, Date.UTC(2026, 10, 6, 3));
    const post = posts.find((p) => p.dataset === "ads_keyword_period");
    expect(post).toMatchObject({ periodStart: "2026-10-07", date: "2026-11-05", granularity: "period", orderType: "placed", drift: null });
    const byKeyword = Object.fromEntries(post!.rows.map((r) => [r.keyword, r]));
    expect(byKeyword["áo thun nam"]).toEqual({
      campaign_name: "Chiến dịch 5001",
      campaign_id: "5001",
      keyword: "áo thun nam",
      ad_type: "shop_manual",
      ordinal: 0,
      match_type: "exact",
      keyword_type: "exact",
      bid_price: 1500,
      recommended_price: 1800,
      keyword_state: "normal",
      ads_impressions: 800,
      ad_clicks: 30,
      ctr: 0.0375,
      ads_expense: 40_000,
      sales: 160_000,
      conversions: 2,
      direct_sales: 80_000,
      direct_conversions: 1,
      ads_roas: 4,
      direct_roas: 2,
    });
    // a keyword with settings and no report figures, and one with figures and no settings
    expect(byKeyword["áo polo"]).toMatchObject({ match_type: "broad", keyword_state: "deleted" });
    expect(byKeyword["áo polo"]!.ads_expense).toBeUndefined();
    expect(byKeyword["áo cũ"]).toMatchObject({ ads_expense: 1_000, ad_type: "shop_manual" });
    expect(byKeyword["áo cũ"]!.match_type).toBeUndefined();
    // a Shop+ keyword is shop level: no product
    expect(post!.rows.every((r) => r.item_id === undefined)).toBe(true);
  });

  it("an answer it cannot read is drift (nothing posted); an empty list is a real zero", () => {
    const answer = (endpoint: ReaderEndpoint, b: unknown): ReaderResponse => ({
      endpoint,
      url: `${SC}/x`,
      status: 200,
      body: b,
      capturedAt: 0,
      source: "replay",
      campaignId: "5001",
      period: { start: "2026-10-07", end: "2026-11-05" },
    });
    const odd = mapShopKeywords([answer("ads_shop_keywords", { code: 0, data: { other: [{ x: 1 }] } })]);
    expect(odd).toMatchObject({ rows: [], drift: { missing: ["list[].keyword"] } });
    const empty = mapShopKeywords([answer("ads_shop_keywords", { code: 0, data: [] }), answer("ads_report", { code: 0, data: [] })]);
    expect(empty).toMatchObject({ rows: [], drift: null });
    expect(mapShopKeywords([])).toBeNull();
  });

  it("no keyword read starts without budget room left", async () => {
    const h = harness({ ads_homepage: home }, byType);
    h.env.budget = { left: 6 }; // own list + 3 types + 1 gms page = 5; 1 left < 2
    const outcome = await runReaderJob({ id: "ads", days: [DAY] }, h.env);
    expect(outcome.status).toBe("done");
    expect(h.sent.some((r) => r.endpoint === "ads_shop_keywords")).toBe(false);
  });
});

describe("B1 / D367: the automatic shop-level campaign, split per product", () => {
  it("reads the per-product table for each automatic campaign that spent that day, body as the page sends it", async () => {
    const h = harness({ ads_homepage: home }, byType);
    const outcome = await runReaderJob({ id: "ads", days: [DAY] }, h.env);
    const gms = h.sent.filter((r) => r.endpoint === "ads_gms_products");
    expect(gms).toHaveLength(1);
    const sentBody = body(gms[0]!);
    expect(sentBody).toMatchObject({
      campaign_id: 7001,
      ...dayBounds(DAY),
      pagination: { last_token: "", limit: 10 },
      sorting: { key: "default_sort_v3", direction: "desc" },
      filter: { item_with_impression_only: true },
      use_paid_gmv: false,
    });
    expect(typeof sentBody.reference_id).toBe("string");
    expect(READER_ENDPOINTS.ads_gms_products.path).toBe("/api/pas/v1/product/gms/list_item_product_performance/");
    const answer = outcome.responses.find((r) => r.endpoint === "ads_gms_products");
    expect(answer).toMatchObject({ day: DAY, campaignId: "7001", campaignName: "Chiến dịch 7001", period: { start: DAY, end: DAY } });
  });

  it("an automatic campaign with no spend and no orders that day is not read", async () => {
    const idle = adsEntry(7002, "product_gms", { report: { impression: 5, cost: 0, broad_order: 0 } });
    const h = harness({ ads_homepage: home }, (request) => (surfaceOf(request) === "product_gms" ? { body: adsList([idle]) } : byType(request)));
    await runReaderJob({ id: "ads", days: [DAY] }, h.env);
    expect(h.sent.some((r) => r.endpoint === "ads_gms_products")).toBe(false);
  });

  it("maps one ads_campaign_period row per product for the day, keyed by Shopee's campaign id", async () => {
    const h = harness({ ads_homepage: home }, byType);
    const outcome = await runReaderJob({ id: "ads", days: [DAY] }, h.env);
    const posts = mapReaderJob({ id: "ads", days: [DAY] }, outcome.responses, Date.UTC(2026, 10, 6, 3));
    const period = posts.find((p) => p.dataset === "ads_campaign_period");
    expect(period).toMatchObject({ endpoint: "product/gms/list_item_product_performance", periodStart: DAY, date: DAY, drift: null });
    expect(period!.rows).toEqual([
      expect.objectContaining({ campaign_id: "7001", item_id: "111", ads_expense: 30_000, sales: 120_000, conversions: 2 }),
      expect.objectContaining({ campaign_id: "7001", item_id: "222", ads_expense: 20_000, sales: 80_000, conversions: 1 }),
    ]);
  });

  it("an answer shape it does not know is a soft notice, never drift (response bodies are not recorded yet)", () => {
    const odd: ReaderResponse = {
      endpoint: "ads_gms_products",
      url: `${SC}/x`,
      status: 200,
      body: { code: 0, data: { something_else: [{ a: 1 }] } },
      capturedAt: 0,
      source: "replay",
      day: DAY,
      campaignId: "7001",
      period: { start: DAY, end: DAY },
    };
    const posts = mapAdsProducts([odd], 0, undefined, "ads_gms_products");
    expect(posts.every((p) => p.drift === null)).toBe(true);
  });
});
