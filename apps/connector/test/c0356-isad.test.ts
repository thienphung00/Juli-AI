// Connector 0.3.56 (GAP-market-isad-misflags-organic): a market card is an ad only when display_ad_tag is non-zero.
// Fixtures are SCRUBBED: made-up ids, no titles, no shop names. They copy the field PATHS and the filled/null
// pattern of two captures (counts only): the 2026-12-27 relevancy page (60 cards, total_ads_count 0, adsid and
// deduction_info on 60/60, campaignid on 55/60, display_ad_tag 0) and the 2026-12-01 sales-sorted page (all ad keys null).
import { describe, expect, it } from "vitest";
import { Connector } from "../src/platforms/shopee/background/connector";
import { MarketScheduler } from "../src/platforms/shopee/background/market";
import manifest from "../public/manifest.json";
import pkg from "../package.json";
import { GatewayClient, type IngestBody } from "../src/platforms/shopee/ingest/client";
import type { MarketPlan } from "../src/platforms/shopee/market";
import { mapMarketSearch, marketAdMismatch, marketAdStats, trimSearchBody } from "../src/platforms/shopee/market";
import type { TickReport } from "../src/platforms/shopee/background/scheduler";

const NOW = Date.UTC(2026, 11, 27, 3, 0, 0);

/** One card in the current answer shape (item_basic null; name in the asset, price/sold in item_data). */
function card(n: number, extra: Record<string, unknown> = {}, data: Record<string, unknown> = {}, asset: Record<string, unknown> = {}) {
  return {
    itemid: 9_000_000 + n,
    shopid: 8_000_000 + n,
    item_basic: null,
    item_card_displayed_asset: { name: `Mau ${n}`, display_price: { price: 13_000_000_000 }, image: `vn-made-up-${n}`, sold_count: { text: "1 da ban" }, ...asset },
    item_data: {
      itemid: 9_000_000 + n,
      shopid: 8_000_000 + n,
      item_card_display_price: { price: 13_000_000_000 },
      catid: 100001,
      item_card_display_sold_count: { monthly_sold_count: 1, historical_sold_count: 2 },
      ...data,
    },
    ...extra,
  };
}

/** Relevancy page, zero ads: tracking fields filled on organic cards (observed 2026-12-27, counts only). */
function relevancyBody() {
  const items = Array.from({ length: 60 }, (_, i) =>
    card(i + 1, {
      adsid: 5_000_000 + i, // 60/60 set, never equal to itemid
      deduction_info: `d-${i}`, // 60/60 non-empty
      campaignid: [6, 24, 33, 35, 51].includes(i) ? null : 7_000_000 + i, // 55/60 set
      display_ad_tag: 0, // 60/60
      ads_keyword: null,
    }),
  );
  return { error: null, total_ads_count: 0, items };
}

/** Sales-sorted page (2026-12-01): every ad key null. */
function salesBody() {
  const items = Array.from({ length: 5 }, (_, i) => card(i + 1, { adsid: null, campaignid: null, ads_keyword: null, deduction_info: null, display_ad_tag: null }));
  return { error: null, total_ads_count: 0, items };
}

/** INFERRED, not observed: no real ad card has been captured. A promoted card is assumed to carry display_ad_tag and be counted in total_ads_count. */
function taggedBody() {
  const items = [card(1), card(2, { display_ad_tag: 1 }), card(3, {}, { display_ad_tag: 1 }), card(4, {}, {}, { display_ad_tag: 2 }), card(5)];
  return { error: null, total_ads_count: 3, items };
}

const flags = (body: unknown) => mapMarketSearch("k", body, NOW).rows.map((r) => r.is_ad);

describe("isAd: display_ad_tag only", () => {
  it("relevancy shape (adsid / deduction_info / campaignid set, tag 0, total_ads_count 0): 0 ads of 60", () => {
    const body = relevancyBody();
    expect(body.items).toHaveLength(60);
    const loose = body.items as Record<string, unknown>[];
    expect(loose.filter((c) => c.adsid).length).toBe(60);
    expect(loose.filter((c) => c.campaignid).length).toBe(55);
    const got = flags(body);
    expect(got).toHaveLength(60);
    expect(got.filter(Boolean)).toHaveLength(0);
  });

  it("tracking keys alone mark nothing, even when the body has no total_ads_count", () => {
    const body = relevancyBody() as Record<string, unknown>;
    delete body.total_ads_count;
    expect(flags(body).filter(Boolean)).toHaveLength(0);
    const legacy = { error: null, items: [{ itemid: 1, shopid: 2, item_basic: { itemid: 1, shopid: 2, name: "x", price: 12_000_000_000, adsid: 7, is_ad: true }, adsid: 7, campaignid: 3, ads_keyword: "k", ad_keyword: "k" }] };
    expect(flags(legacy)).toEqual([false]);
  });

  it("2026-12-01 sales shape (all ad keys null): 0 ads", () => {
    expect(flags(salesBody()).filter(Boolean)).toHaveLength(0);
  });

  it("INFERRED: a card with a non-zero display_ad_tag (card, item_data, or the displayed asset) is an ad", () => {
    expect(flags(taggedBody())).toEqual([false, true, true, true, false]);
  });

  it("t3 verify note: a numeric-string zero tag (\"0\", \" 0 \") marks nothing, like the number 0; \"1\" still marks", () => {
    const items = [card(1, { display_ad_tag: "0" }), card(2, {}, { display_ad_tag: " 0 " }), card(3, {}, {}, { display_ad_tag: "0" }), card(4, { display_ad_tag: "1" })];
    const body = { error: null, total_ads_count: 1, items };
    expect(flags(body)).toEqual([false, false, false, true]);
    expect(marketAdStats(body)).toMatchObject({ cards: 4, tagged: 1 });
  });

  it("a body with total_ads_count 0 marks no card, even a tagged one", () => {
    const body = { ...taggedBody(), total_ads_count: 0 };
    expect(flags(body).filter(Boolean)).toHaveLength(0);
  });
});

describe("trimSearchBody gives the verdict of the full card", () => {
  it.each([
    ["relevancy", relevancyBody],
    ["sales", salesBody],
    ["tagged (INFERRED)", taggedBody],
  ])("%s", (_name, make) => {
    const full = make();
    const trimmed = trimSearchBody(full) as { total_ads_count?: number; items: Record<string, unknown>[] };
    expect(flags(trimmed)).toEqual(flags(full));
    expect(trimmed.total_ads_count).toBe(full.total_ads_count);
    // no made-up marker, and no tracking field leaves the page
    for (const c of trimmed.items) for (const key of ["adsid", "campaignid", "deduction_info", "ads_keyword"]) expect(c).not.toHaveProperty(key);
  });

  it("carries the tag as is", () => {
    const trimmed = trimSearchBody(taggedBody()) as { items: Record<string, unknown>[] };
    expect(trimmed.items[1]?.display_ad_tag).toBe(1);
    expect(trimmed.items[0]).not.toHaveProperty("display_ad_tag");
  });

  it("the legacy item_basic shape: tag carried, verdict equal", () => {
    const basic = (extra: Record<string, unknown>) => ({ item_basic: { itemid: 1, shopid: 2, name: "x", price: 12_000_000_000 }, ...extra });
    const full = { error: null, total_ads_count: 1, items: [basic({}), basic({ display_ad_tag: 1, adsid: 4 })] };
    expect(flags(trimSearchBody(full))).toEqual([false, true]);
    expect(flags(full)).toEqual([false, true]);
  });
});

describe("per-keyword ad stats and the mismatch", () => {
  it("counts cards, tagged cards and total_ads_count", () => {
    expect(marketAdStats(relevancyBody())).toEqual({ cards: 60, tagged: 0, total: 0 });
    expect(marketAdStats(taggedBody())).toEqual({ cards: 5, tagged: 3, total: 3 });
    expect(marketAdStats({ error: null, items: [card(1)] })).toEqual({ cards: 1, tagged: 0, total: -1 });
  });

  it("mismatch: total_ads_count 3 and no tagged card", () => {
    expect(marketAdMismatch(marketAdStats({ ...relevancyBody(), total_ads_count: 3 }))).toBe(true);
    expect(marketAdMismatch(marketAdStats(taggedBody()))).toBe(false);
    expect(marketAdMismatch(marketAdStats(relevancyBody()))).toBe(false);
  });
});

// ---- the run tick: extras keyed by plan index, outcome note on a mismatch; posts carry the extension version ----

const TOKEN = { token: "jci_x", token_id: "t1", shop_id: "5b0c1d2e-3f40-4a51-8b62-7c83d94e0a15", platform: "shopee", expires_at: "2027-01-10T00:00:00Z", rotate_after: "2027-01-01T00:00:00Z" };
const PLAN: MarketPlan = { enabled: true, max_per_product: 3, products: [{ item_id: "1", keywords: ["kw a", "kw b"] }], due_keywords: ["kw a", "kw b"] };

class Mem {
  data: Record<string, unknown> = {};
  async get(keys?: string | string[] | null) {
    const list = keys == null ? Object.keys(this.data) : Array.isArray(keys) ? keys : [keys];
    return Object.fromEntries(list.filter((k) => this.data[k] != null).map((k) => [k, this.data[k]]));
  }
  async set(items: Record<string, unknown>) {
    Object.assign(this.data, items);
  }
}
class Fake extends GatewayClient {
  posts: { dataset: string; body: IngestBody }[] = [];
  ticks: TickReport[] = [];
  async connectorTick(_t: string, report: TickReport) {
    this.ticks.push(report);
    return {};
  }
  async post(_t: string, dataset: string, body: IngestBody) {
    this.posts.push({ dataset, body });
    return { rows: body.rows.length, duplicate: false };
  }
  async reportDrift() {
    return {};
  }
}

async function run(version: string, bodies: unknown[]) {
  const storage = new Mem();
  storage.data.token = TOKEN;
  storage.data.readers = { lastRunDay: "2026-12-27" }; // 0.3.56 (t2 F4): today's reader pass ran here, so market may run
  const client = new Fake(async () => new Response("{}"));
  const clock = { now: Date.UTC(2026, 11, 27, 3, 0, 0) };
  const connector = new Connector({ storage, client, tabs: { sellerCentreTabs: async () => [], send: async () => undefined }, version, now: () => clock.now });
  let id = 50;
  const market = new MarketScheduler({
    storage,
    version,
    now: () => clock.now,
    random: () => 0,
    tabs: { open: async () => id++, close: async () => undefined, send: async () => undefined, inspect: async () => ({ open: true, url: "https://shopee.vn/search?keyword=x" }) },
    alarms: { create: async () => undefined, clear: async () => undefined },
    plan: async () => PLAN,
    sink: { postMarket: (k, b, at) => connector.postMarket(k, b, at), reportTick: (r) => connector.reportTick(r) },
    otherBusy: async () => false,
  });
  await market.tick();
  for (const [i, body] of bodies.entries()) {
    await market.onResult(50 + i, { keyword: PLAN.due_keywords?.[i] ?? "", status: 200, body: trimSearchBody(body), capturedAt: clock.now });
    clock.now += 600_000;
    await market.tick();
  }
  return client;
}

describe("the market run tick", () => {
  it("reports cards / tagged / total_ads_count per plan index, never the keyword, and flags a mismatch", async () => {
    const client = await run("0.3.56", [relevancyBody(), { ...relevancyBody(), total_ads_count: 3 }]);
    expect(client.ticks).toHaveLength(1);
    const outcomes = client.ticks[0]!.outcomes!;
    expect(outcomes.market_ads).toBe("0=60/0/0,1=60/0/3");
    expect(outcomes.market_search).toContain("ad_mismatch=1");
    expect(outcomes.market_search).not.toContain("ad_mismatch=0");
    expect(JSON.stringify(outcomes)).not.toContain("kw ");
  });

  it("no mismatch note when the counts agree", async () => {
    const client = await run("0.3.56", [relevancyBody(), taggedBody()]);
    const outcomes = client.ticks[0]!.outcomes!;
    expect(outcomes.market_ads).toBe("0=60/0/0,1=5/3/3");
    expect(outcomes.market_search).not.toContain("ad_mismatch");
  });

  it("the ad flags reach the post: 0 organic cards flagged on the relevancy page", async () => {
    const client = await run("0.3.56", [relevancyBody()]);
    const rows = client.posts[0]!.body.rows as { is_ad: boolean }[];
    expect(rows).toHaveLength(60);
    expect(rows.some((r) => r.is_ad)).toBe(false);
  });
});

// ---- version guard (orchestrator condition 4) ----
// VERSION_0_3_56 lands in backend min_version.py with the t4-market-backend track (branch fasttrack/b1227-c0356-t4).
const MIN_VERSION_PY = "../../../backend/src/juli_backend/services/ingest/min_version.py";
const rawPy = import.meta.glob("../../../backend/src/juli_backend/services/ingest/min_version.py", { query: "?raw", import: "default", eager: true }) as Record<string, string>;
const parts = (v: string) => v.split(".").map(Number) as [number, number, number];
const atLeast = (a: [number, number, number], b: [number, number, number]) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2];

function backendMinimum(): [number, number, number] {
  const m = /^VERSION_0_3_56\s*=\s*\((\d+),\s*(\d+),\s*(\d+)\)/m.exec((rawPy[MIN_VERSION_PY] ?? ""));
  if (!m) throw new Error("VERSION_0_3_56 is not in backend min_version.py: it lands with track t4-market-backend (branch fasttrack/b1227-c0356-t4); merge t4 before this guard can pass");
  return [Number(m[1]), Number(m[2]), Number(m[3])];
}

describe("version guard: the Connector is not older than the backend's re-collect line", () => {
  it("package.json and manifest.json are >= VERSION_0_3_56 (a lower source_version would be re-collected forever)", () => {
    const min = backendMinimum();
    expect(atLeast(parts(pkg.version), min)).toBeGreaterThanOrEqual(0);
    expect(atLeast(parts(manifest.version), min)).toBeGreaterThanOrEqual(0);
  });

  it("is 0.3.58 in package.json and the manifest", () => {
    expect(pkg.version).toBe("0.3.58");
    expect(manifest.version).toBe("0.3.58");
  });

  it("market posts carry the extension version as source_version", async () => {
    const client = await run(manifest.version, [salesBody()]);
    expect(client.posts).toHaveLength(1);
    expect(client.posts[0]!.dataset).toBe("market_search");
    expect(client.posts[0]!.body.source_version).toBe(manifest.version);
  });
});
