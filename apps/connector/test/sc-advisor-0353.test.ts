// SCA-C1 (Connector 0.3.53; spec G-1221-sc-advisor v1 §6, rows C1, C2, C4, C5, C6, C20): the Seller Centre advisor
// reads, Top Từ Khóa and Sản Phẩm Cạnh Tranh. The real reader runs against the shared SCA-P0 answers
// (test/fixtures/readers/sc_advisor, synthetic values) and its post bodies are checked against the fields the server
// declares (services/ingest/schemas.py ShopeeScTopKeywordRow / ShopeeScCompetingProductRow).
import schemasSource from "../../../backend/src/juli_backend/services/ingest/schemas.py?raw";
import { describe, expect, it } from "vitest";
import {
  SC_ADVISOR_GAP_JITTER_MS,
  SC_ADVISOR_GAP_MS,
  SC_ADVISOR_MAX_PER_RUN,
  SC_COMPETING_DATASET,
  SC_TOP_KEYWORDS_DATASET,
} from "../src/platforms/shopee/config";
import { SC_ADVISOR_ENDPOINTS, type ScAdvisorEndpoint } from "../src/platforms/shopee/endpoints";
import { competingVerdict, pickDueItems, scPostBody, topKeywordsVerdict, vnWeekOf, type ScDueItem } from "../src/platforms/shopee/advisor";
import { ScAdvisorScheduler, type ScCallResult } from "../src/platforms/shopee/background/advisor";
import type { TickReport } from "../src/platforms/shopee/background/scheduler";
import type { IngestBody } from "../src/core/ingest/client";
import topKeywords from "./fixtures/readers/sc_advisor/top_keywords_3x30.json";
import competing5 from "./fixtures/readers/sc_advisor/competing_products_5.json";
import competing1 from "./fixtures/readers/sc_advisor/competing_products_1.json";
import competingEmpty from "./fixtures/readers/sc_advisor/competing_products_empty.json";
import refused from "./fixtures/readers/sc_advisor/refused.handbuilt.json";
import requests from "./fixtures/readers/sc_advisor/competing_requests.json";
import pkg from "../package.json";
import manifest from "../public/manifest.json";
import minVersionParity from "../../../contracts/parity/connector_min_version.json";

const VERSION = "0.3.53";
const MONDAY = Date.UTC(2026, 11, 21, 2, 0, 0); // Mon 21-12-2026 09:00 GMT+7
const DAY = "2026-12-21";
const TOKEN = { token: "jci_x", token_id: "t1", shop_id: "5b0c1d2e-3f40-4a51-8b62-7c83d94e0a15", platform: "shopee", expires_at: "2027-01-10T00:00:00Z", rotate_after: "2026-12-01T00:00:00Z" };

const ANSWERS: Record<string, unknown> = {
  "competing_products_5.json": competing5,
  "competing_products_1.json": competing1,
  "competing_products_empty.json": competingEmpty,
};
const OWN: ScDueItem[] = requests.requests.map((r) => ({ itemid: String(r.itemid), l2catid: String(r.l2catid), l3catid: String(r.l3catid) }));
const clone = <T>(value: T): T => JSON.parse(JSON.stringify(value)) as T;

/** The field names a server row model declares (the class body's `name: type` lines). */
function declaredFields(model: string): Set<string> {
  const source = schemasSource;
  const start = source.indexOf(`class ${model}(`);
  if (start < 0) throw new Error(`${model} not found`);
  const end = source.indexOf("\nclass ", start + 1);
  const body = source.slice(start, end < 0 ? undefined : end);
  return new Set([...body.matchAll(/^ {4}([a-z_][a-z0-9_]*): /gm)].map((m) => m[1] as string));
}

// -- WIRE: the post bodies against the server's declared fields ---------------------------------------------

describe("WIRE: fixture -> post body -> the server's dataset fields", () => {
  const keywordFields = declaredFields("ShopeeScTopKeywordRow");
  const competingFields = declaredFields("ShopeeScCompetingProductRow");

  it("the server declares the names the restate fixed (l1_cat_title, code, own_itemid)", () => {
    expect([...keywordFields].sort()).toEqual(["code", "keyword", "l1_cat_id", "l1_cat_title", "rank", "score", "search_cnt"]);
    expect(competingFields.has("own_itemid")).toBe(true);
    expect(competingFields.has("code")).toBe(true);
  });

  it("Top Từ Khóa rows carry exactly the declared fields, l1_cat_name posted as l1_cat_title, ids as digit strings", () => {
    const verdict = topKeywordsVerdict(200, topKeywords);
    expect(verdict.kind).toBe("ok");
    const rows = verdict.kind === "ok" ? verdict.rows : [];
    for (const row of rows) expect(new Set(Object.keys(row))).toEqual(keywordFields);
    expect(JSON.stringify(rows)).not.toContain("name");
    expect(rows[0]).toEqual({ code: 0, l1_cat_id: "100101", l1_cat_title: "Ngành hàng mẫu 1", rank: 1, keyword: "từ khóa mẫu 1-01", search_cnt: 940000, score: 100 });
  });

  it("Cạnh Tranh rows carry exactly the declared fields: the request's own item and categories, then the match as read", () => {
    const verdict = competingVerdict(OWN[0] as ScDueItem, 200, competing5);
    const rows = verdict.kind === "ok" ? verdict.rows : [];
    for (const row of rows) expect(new Set(Object.keys(row))).toEqual(competingFields);
    expect(rows[1]).toEqual({
      own_itemid: "20000000001",
      l2catid: "100201",
      l3catid: "100301",
      code: 0,
      shopid: "300000002",
      itemid: "5000000002",
      title: "Sản phẩm tương tự mẫu 02",
      image: "5a5a5a5a5a5a5a5a5a5a5a5a5a5a0002",
      price: 13500000000,
      price_min: 13500000000,
      price_max: 16900000000,
      units_sold: 87,
    });
  });

  it("marker rows: refused carries only the code (and the request for Cạnh Tranh), empty the code 0", () => {
    expect(topKeywordsVerdict(200, refused)).toEqual({ kind: "refused", code: 99001, rows: [{ code: 99001 }] });
    const own = OWN[2] as ScDueItem;
    expect(competingVerdict(own, 200, competingEmpty)).toEqual({ kind: "empty", rows: [{ own_itemid: "20000000003", l2catid: "100203", l3catid: "100303", code: 0 }] });
    for (const row of [{ code: 99001 }, { own_itemid: "1", l2catid: "2", l3catid: "3", code: 0 }]) {
      for (const key of Object.keys(row)) expect(key === "code" || competingFields.has(key)).toBe(true);
    }
  });

  it("period = the VN read day of captured_at (granularity period), even late in the UTC day", () => {
    const late = Date.UTC(2026, 11, 22, 18, 0, 0); // 23-12 01:00 GMT+7
    const body = scPostBody([{ code: 0 }], late, VERSION);
    expect(body.period).toEqual({ start: "2026-12-23", end: "2026-12-23", granularity: "period" });
    expect(body.captured_at).toBe("2026-12-22T18:00:00.000Z");
    expect(body.source_version).toBe(VERSION);
  });

  it("a field Shopee leaves out is left out, never 0", () => {
    const answer = clone(competing1);
    delete (answer.result[0] as Record<string, unknown>).units_sold;
    delete (answer.result[0] as Record<string, unknown>).price_min;
    const verdict = competingVerdict(OWN[1] as ScDueItem, 200, answer);
    const row = verdict.kind === "ok" ? verdict.rows[0] : {};
    expect(row).not.toHaveProperty("units_sold");
    expect(row).not.toHaveProperty("price_min");
  });
});

// -- the run (C1, C2, C4, C5, C6, C20) -----------------------------------------------------------------------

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

interface Setup {
  plan?: Record<string, unknown> | null;
  answer?: (endpoint: ScAdvisorEndpoint, params: Record<string, string>) => ScCallResult;
  random?: number;
  now?: number;
}

function setup(options: Setup = {}) {
  const storage = new MemoryStorage();
  storage.data.token = TOKEN;
  const calls: { endpoint: ScAdvisorEndpoint; params: Record<string, string> }[] = [];
  const posts: { dataset: string; body: IngestBody }[] = [];
  const ticks: TickReport[] = [];
  const pauses: number[] = [];
  const clock = { now: options.now ?? MONDAY };
  const plan = options.plan === undefined ? { enabled: false, sc_enabled: true, sc_keywords_due: true, sc_due_items: requests.requests.map(({ answer: _a, ...r }) => r) } : options.plan;
  const answer =
    options.answer ??
    ((endpoint: ScAdvisorEndpoint, params: Record<string, string>): ScCallResult => {
      if (endpoint === "top_keywords") return { status: 200, body: topKeywords };
      const file = requests.requests.find((r) => String(r.itemid) === params.itemid)?.answer ?? "competing_products_empty.json";
      return { status: 200, body: ANSWERS[file] };
    });
  const scheduler = new ScAdvisorScheduler({
    storage,
    plan: async () => plan as never,
    call: async (endpoint, params) => {
      calls.push({ endpoint, params });
      return answer(endpoint, params);
    },
    sink: {
      async post(_token, dataset, body) {
        posts.push({ dataset, body });
      },
      async reportTick(report) {
        ticks.push(report);
      },
    },
    otherBusy: async () => false,
    version: VERSION,
    now: () => clock.now,
    random: () => options.random ?? 0.5,
    pause: async (ms) => {
      pauses.push(ms);
    },
  });
  return { scheduler, storage, calls, posts, ticks, pauses, clock };
}

describe("C1: Top Từ Khóa read", () => {
  it("one call, 3 categories x 30 rows posted as read, dated by the read day", async () => {
    const ctx = setup({ plan: { sc_enabled: true, sc_keywords_due: true, sc_due_items: [] } });
    expect(await ctx.scheduler.tick()).toBe("finished");
    expect(ctx.calls).toEqual([{ endpoint: "top_keywords", params: {} }]);
    expect(ctx.posts).toHaveLength(1);
    const { dataset, body } = ctx.posts[0] as { dataset: string; body: IngestBody };
    expect(dataset).toBe(SC_TOP_KEYWORDS_DATASET);
    expect(body.rows).toHaveLength(90);
    expect(body.period).toEqual({ start: DAY, end: DAY, granularity: "period" });
    for (const cat of ["100101", "100102", "100103"]) {
      expect(body.rows.filter((r) => r.l1_cat_id === cat).map((r) => r.rank)).toEqual(Array.from({ length: 30 }, (_, i) => i + 1));
    }
    const read = topKeywords.result.flatMap((c) => c.items.map((i) => [i.search_cnt, i.score]));
    expect(body.rows.map((r) => [r.search_cnt, r.score])).toEqual(read);
  });
});

describe("C2: Cạnh Tranh read for 3 own products (many, one, none)", () => {
  it("5 and 1 matches posted for their own item; none gives one empty marker row", async () => {
    const ctx = setup({ plan: { sc_enabled: true, sc_keywords_due: false, sc_due_items: requests.requests } });
    await ctx.scheduler.tick();
    expect(ctx.calls.map((c) => c.params)).toEqual(OWN.map((o) => ({ itemid: o.itemid, l2catid: o.l2catid, l3catid: o.l3catid })));
    expect(ctx.posts.map((p) => p.dataset)).toEqual([SC_COMPETING_DATASET, SC_COMPETING_DATASET, SC_COMPETING_DATASET]);
    expect(ctx.posts.map((p) => p.body.rows.length)).toEqual([5, 1, 1]);
    expect(ctx.posts[0]?.body.rows.every((r) => r.own_itemid === "20000000001")).toBe(true);
    expect(ctx.posts[2]?.body.rows).toEqual([{ own_itemid: "20000000003", l2catid: "100203", l3catid: "100303", code: 0 }]);
  });

  it("only the two seller-coach paths are ever read (no trending, live board or similar-product call)", () => {
    expect(Object.values(SC_ADVISOR_ENDPOINTS)).toEqual([
      "/api/mydata/v3/seller-coach/top-keyword/overview/",
      "/api/mydata/v4/seller-coach/seller-competing-products/",
    ]);
  });
});

describe("C4: cadence, cap and pacing", () => {
  const many = Array.from({ length: 15 }, (_, i) => ({ itemid: String(30000000000 + i), l2catid: "100201", l3catid: "100301" }));

  it("at most the cap (10) Cạnh Tranh calls plus 1 Top Từ Khóa call a run, with a jittered gap between calls", async () => {
    expect(SC_ADVISOR_MAX_PER_RUN).toBe(10);
    const ctx = setup({ plan: { sc_enabled: true, sc_keywords_due: true, sc_due_items: many }, random: 0.25 });
    await ctx.scheduler.tick();
    expect(ctx.calls.filter((c) => c.endpoint === "competing")).toHaveLength(10);
    expect(ctx.calls.filter((c) => c.endpoint === "top_keywords")).toHaveLength(1);
    expect(ctx.pauses).toHaveLength(ctx.calls.length - 1);
    expect(ctx.pauses.every((ms) => ms === SC_ADVISOR_GAP_MS + Math.floor(0.25 * SC_ADVISOR_GAP_JITTER_MS))).toBe(true);
  });

  it("once a day; an own product read is not read again within 7 days, even when the list names it", async () => {
    const ctx = setup({ plan: { sc_enabled: true, sc_keywords_due: false, sc_due_items: many.slice(0, 2) } });
    await ctx.scheduler.tick();
    expect(await ctx.scheduler.tick()).toBe("done_today");
    ctx.clock.now += 3 * 86_400_000;
    ctx.calls.length = 0;
    expect(await ctx.scheduler.tick()).toBe("nothing_to_do");
    expect(ctx.calls).toEqual([]);
    ctx.clock.now += 4 * 86_400_000; // 7 days after the read
    await ctx.scheduler.tick();
    expect(ctx.calls).toHaveLength(2);
  });

  it("Top Từ Khóa once per VN week: stored Monday, not read again that week even if the server still says due", async () => {
    const ctx = setup({ plan: { sc_enabled: true, sc_keywords_due: true, sc_due_items: [] } });
    await ctx.scheduler.tick();
    for (let d = 1; d <= 6; d += 1) {
      ctx.clock.now = MONDAY + d * 86_400_000;
      await ctx.scheduler.tick();
    }
    expect(ctx.calls).toHaveLength(1);
    ctx.clock.now = MONDAY + 7 * 86_400_000; // the next Monday
    await ctx.scheduler.tick();
    expect(ctx.calls).toHaveLength(2);
    expect(vnWeekOf("2026-12-27")).toBe(DAY);
    expect(vnWeekOf("2026-12-28")).toBe("2026-12-28");
  });

  it("the server switch: sc_enabled missing or false reads nothing", async () => {
    for (const plan of [{ sc_due_items: requests.requests, sc_keywords_due: true }, { sc_enabled: false, sc_keywords_due: true }, null]) {
      const ctx = setup({ plan });
      expect(await ctx.scheduler.tick()).toBe("disabled");
      expect(ctx.calls).toEqual([]);
    }
  });

  it("pickDueItems keeps the server's order, drops malformed and repeated items", () => {
    const plan = { sc_enabled: true, sc_due_items: [{ itemid: "5", l2catid: "1", l3catid: "2" }, { itemid: "x", l2catid: "1", l3catid: "2" }, { itemid: 5, l2catid: 1, l3catid: 2 }, { itemid: 6, l2catid: 1 }] };
    expect(pickDueItems(plan, {}, DAY)).toEqual([{ itemid: "5", l2catid: "1", l3catid: "2" }]);
  });
});

describe("C5: Seller Centre not logged in", () => {
  it("no page to send from: a quiet skip, nothing posted, no report; the next alarm tries again", async () => {
    const ctx = setup({ answer: () => "not_logged_in" });
    expect(await ctx.scheduler.tick()).toBe("not_logged_in");
    expect(ctx.posts).toEqual([]);
    expect(ctx.ticks).toEqual([]);
    expect(ctx.calls).toHaveLength(1);
    expect(await ctx.scheduler.tick()).toBe("not_logged_in"); // not "done_today": tried again
  });

  it("mydata's not-login answer (code 10000) is a skip, never a refused marker row", async () => {
    const ctx = setup({ answer: () => ({ status: 200, body: { code: 10000, msg: "permission denied", result: "not login" } }) });
    expect(await ctx.scheduler.tick()).toBe("not_logged_in");
    expect(ctx.posts).toEqual([]);
  });
});

describe("C6: drift", () => {
  it("a changed Top Từ Khóa shape posts nothing, reports once, stops that dataset; Cạnh Tranh is still read", async () => {
    const drifted = clone(topKeywords);
    (drifted.result[1]?.items[4] as Record<string, unknown>).search_cnt = "912k";
    const ctx = setup({
      answer: (endpoint, params) =>
        endpoint === "top_keywords" ? { status: 200, body: drifted } : { status: 200, body: params.itemid === "20000000001" ? competing5 : competing1 },
    });
    expect(await ctx.scheduler.tick()).toBe("drift");
    expect(ctx.posts.every((p) => p.dataset === SC_COMPETING_DATASET)).toBe(true);
    expect(ctx.posts).toHaveLength(3);
    expect(ctx.ticks).toHaveLength(1);
    expect(ctx.ticks[0]?.outcomes?.sc_advisor).toMatch(/^error:sc_advisor:drift:search_cnt\|/);
    // the next week: Top Từ Khóa is not read again by this version, and no second report
    ctx.clock.now += 7 * 86_400_000;
    ctx.calls.length = 0;
    await ctx.scheduler.tick();
    expect(ctx.calls.some((c) => c.endpoint === "top_keywords")).toBe(false);
    expect(ctx.ticks.filter((t) => t.result === "drift")).toHaveLength(1);
  });

  it("a changed Cạnh Tranh shape (an image URL, a result object) posts nothing for it and stops the Cạnh Tranh calls", async () => {
    const url = clone(competing5);
    (url.result[0] as Record<string, unknown>).image = "https://cf.shopee.vn/file/abc";
    expect(competingVerdict(OWN[0] as ScDueItem, 200, url)).toEqual({ kind: "drift", reason: "image" });
    expect(competingVerdict(OWN[0] as ScDueItem, 200, { code: 0, msg: "ok", result: { items: [] } })).toEqual({ kind: "drift", reason: "result" });
    const ctx = setup({ plan: { sc_enabled: true, sc_keywords_due: true, sc_due_items: requests.requests }, answer: (e) => (e === "top_keywords" ? { status: 200, body: topKeywords } : { status: 200, body: url }) });
    expect(await ctx.scheduler.tick()).toBe("drift");
    expect(ctx.calls.filter((c) => c.endpoint === "competing")).toHaveLength(1);
    expect(ctx.posts.map((p) => p.dataset)).toEqual([SC_TOP_KEYWORDS_DATASET]);
  });

  it("empty answers are read explicitly: [], null and a missing result are each one empty marker", () => {
    for (const body of [{ code: 0, msg: "ok", result: [] }, { code: 0, msg: "ok", result: null }, { code: 0, msg: "ok" }]) {
      expect(topKeywordsVerdict(200, body)).toEqual({ kind: "empty", rows: [{ code: 0 }] });
    }
  });
});

describe("C20: a non-zero code", () => {
  it("one refused marker row with the code, no data rows, and the next read still goes", async () => {
    const ctx = setup({
      answer: (endpoint, params) =>
        endpoint === "top_keywords" || params.itemid === "20000000001" ? { status: 200, body: refused } : { status: 200, body: competing1 },
    });
    expect(await ctx.scheduler.tick()).toBe("finished");
    expect(ctx.posts.map((p) => [p.dataset, p.body.rows])).toEqual([
      [SC_TOP_KEYWORDS_DATASET, [{ code: 99001 }]],
      [SC_COMPETING_DATASET, [{ own_itemid: "20000000001", l2catid: "100201", l3catid: "100301", code: 99001 }]],
      [SC_COMPETING_DATASET, competingVerdict(OWN[1] as ScDueItem, 200, competing1).kind === "ok" ? (competingVerdict(OWN[1] as ScDueItem, 200, competing1) as { rows: unknown[] }).rows : []],
      [SC_COMPETING_DATASET, competingVerdict(OWN[2] as ScDueItem, 200, competing1).kind === "ok" ? (competingVerdict(OWN[2] as ScDueItem, 200, competing1) as { rows: unknown[] }).rows : []],
    ]);
    // a refused Top Từ Khóa is tried again on a later day of the week (the server still lists it)
    ctx.clock.now += 86_400_000;
    ctx.calls.length = 0;
    await ctx.scheduler.tick();
    expect(ctx.calls.some((c) => c.endpoint === "top_keywords")).toBe(true);
  });
});

describe("VERSION: one release, 0.3.53, at the server's advisor floor", () => {
  it("package.json and manifest.json are 0.3.53, the backend's floor for both advisor datasets", () => {
    expect(pkg.version).toBe("0.3.53");
    expect(manifest.version).toBe("0.3.53");
    expect(minVersionParity.dataset_floors.sc_top_keywords.join(".")).toBe(pkg.version);
    expect(minVersionParity.dataset_floors.sc_competing_products.join(".")).toBe(pkg.version);
  });
});
