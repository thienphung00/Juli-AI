// ETL-I4 (D601) phase 1: the ShopeeAnalytics (SA) market run, with fakes for Chrome (as
// market-scheduler.test.ts). Invented values only.
import { describe, expect, it } from "vitest";
import {
  registerSaContentScripts,
  SA_HOOK_SCRIPT_ID,
  SA_RELAY_SCRIPT_ID,
  SA_RUN_ALARM,
  SA_WATCHDOG_ALARM,
  SaMarketScheduler,
  type SaMarketSchedule,
  type SaPostSink,
} from "../src/platforms/shopee/background/sa-market";
import { MARKET_RUN_ALARM, MARKET_WATCHDOG_ALARM } from "../src/platforms/shopee/background/market";
import {
  READER_BLOCK_CAPTCHA_MS,
  READER_BLOCK_LOGIN_MS,
  READER_PAGE_GAP_JITTER_MS,
  READER_PAGE_GAP_MS,
  SA_JOB_TIMEOUT_MS,
  SA_ORIGIN_PATTERN,
} from "../src/platforms/shopee/config";
import type { SaMarketPost, SaPlan } from "../src/platforms/shopee/sa-market";
import fixture from "./fixtures/sa-market/market_index.json";

const T0 = Date.UTC(2026, 11, 23, 3, 0, 0); // 2026-12-23 10:00 GMT+7
const GAP = READER_PAGE_GAP_MS + READER_PAGE_GAP_JITTER_MS + 1;
const TOKEN = {
  token: "jci_x",
  token_id: "t1",
  shop_id: "5b0c1d2e-3f40-4a51-8b62-7c83d94e0a15",
  platform: "shopee",
  expires_at: "2027-01-10T00:00:00Z",
  rotate_after: "2026-12-30T00:00:00Z",
};
const PLAN: SaPlan = {
  enabled: true,
  sa_enabled: true,
  max_per_product: 3,
  products: [{ item_id: "1", keywords: ["noi chien", "noi chien mau"] }, { item_id: "2", keywords: ["noi chien", "binh giu nhiet"] }],
  due_keywords: ["noi chien"],
  // Q240: Juli's own SA list; the Connector opens these and nothing else
  sa_due_keywords: ["noi chien", "noi chien mau", "binh giu nhiet"],
};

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

function setup(opts: { plan?: SaPlan | null | Error; granted?: boolean; otherBusy?: boolean; postFails?: boolean } = {}) {
  const storage = new MemoryStorage();
  storage.data.token = TOKEN;
  const clock = { now: T0 };
  const opened: { id: number; url: string }[] = [];
  const closed: number[] = [];
  const alarms: string[] = [];
  const posts: { token: string; post: SaMarketPost }[] = [];
  const calls = { plan: 0 };
  const inspection = new Map<number, { open: boolean; url?: string }>();
  let nextId = 70;
  const sink: SaPostSink = {
    postSa: async (token, post) => {
      if (opts.postFails) throw new Error("net");
      posts.push({ token, post });
    },
  };
  const sa = new SaMarketScheduler({
    storage,
    version: "0.3.48",
    now: () => clock.now,
    random: () => 0,
    tabs: {
      open: async (url) => {
        const id = nextId++;
        opened.push({ id, url });
        return id;
      },
      close: async (id) => void closed.push(id),
      inspect: async (id) => inspection.get(id) ?? { open: true, url: opened.find((o) => o.id === id)?.url },
    },
    alarms: { create: async (name) => void alarms.push(`+${name}`), clear: async (name) => void alarms.push(`-${name}`) },
    plan: async () => {
      calls.plan += 1;
      if (opts.plan instanceof Error) throw opts.plan;
      return opts.plan === undefined ? PLAN : opts.plan;
    },
    granted: async () => opts.granted ?? true,
    sink,
    otherBusy: async () => opts.otherBusy ?? false,
  });
  const sched = () => storage.data.saMarket as SaMarketSchedule | undefined;
  return { storage, clock, opened, closed, alarms, posts, calls, inspection, sa, sched };
}

const answer = (keyword: string, extra: Record<string, unknown> = {}) => ({ keyword, status: 200, body: fixture, capturedAt: T0, ...extra });
const url = (kw: string) => `https://www.shopeeanalytics.com/vn/search/market?keywords=${encodeURIComponent(kw)}`;

describe("SaMarketScheduler: Juli's SA due list (Q240)", () => {
  it("opens only the keywords in sa_due_keywords, not the products' other keywords", async () => {
    const s = setup({ plan: { ...PLAN, sa_due_keywords: ["binh giu nhiet"] } });
    expect(await s.sa.tick()).toBe("opened");
    expect(s.opened.map((o) => o.url)).toEqual([url("binh giu nhiet")]);
  });

  it("opens nothing when the list is missing or empty: no weekly fallback", async () => {
    const { sa_due_keywords: _drop, ...without } = PLAN;
    for (const plan of [without, { ...PLAN, sa_due_keywords: [] }]) {
      const s = setup({ plan: plan as SaPlan });
      expect(await s.sa.tick()).toBe("nothing_to_do");
      expect(s.opened).toEqual([]);
      expect(s.posts).toEqual([]);
      expect(await s.sa.tick()).toBe("done_today");
    }
  });

  it("reads a due keyword again even when this computer read it in the last week (Juli decides)", async () => {
    const s = setup({ plan: { ...PLAN, sa_due_keywords: ["noi chien"] } });
    s.storage.data.saMarket = { lastRead: { "noi chien": "2026-12-21" } };
    expect(await s.sa.tick()).toBe("opened");
    expect(s.opened.map((o) => o.url)).toEqual([url("noi chien")]);
  });
});

describe("SaMarketScheduler: on / off (A4)", () => {
  it("stays off without the optional permission, and does not even ask Juli", async () => {
    const s = setup({ granted: false });
    expect(await s.sa.tick()).toBe("no_permission");
    expect(s.calls.plan).toBe(0);
    expect(s.opened).toEqual([]);
  });

  it("stays off unless Juli's keyword answer says sa_enabled: true; a missing field is off", async () => {
    const { sa_enabled: _drop, ...without } = PLAN;
    for (const plan of [without, { ...PLAN, sa_enabled: false }, null]) {
      const s = setup({ plan: plan as SaPlan | null });
      expect(await s.sa.tick()).toBe("disabled");
      expect(s.opened).toEqual([]);
      expect(s.posts).toEqual([]);
      expect(await s.sa.tick()).toBe("done_today"); // asked once a day
    }
  });

  it("unpaired, or Juli unreachable: nothing opens; an unreachable plan is retried at the next alarm", async () => {
    const s = setup();
    s.storage.data.token = null;
    expect(await s.sa.tick()).toBe("unpaired");
    const down = setup({ plan: new Error("net") });
    expect(await down.sa.tick()).toBe("plan_failed");
    expect(down.sched()?.lastRunDay).toBeUndefined();
  });

  it("waits while the Shopee readers, the backfill or the Shopee market run are busy", async () => {
    const s = setup({ otherBusy: true });
    expect(await s.sa.tick()).toBe("busy");
    expect(s.calls.plan).toBe(0);
  });

  it("has its own alarms, distinct from the Shopee market run's", () => {
    expect(new Set([SA_RUN_ALARM, SA_WATCHDOG_ALARM, MARKET_RUN_ALARM, MARKET_WATCHDOG_ALARM]).size).toBe(4);
  });
});

describe("SaMarketScheduler: the run (A1)", () => {
  it("opens one background tab per due keyword, one at a time, keeps the page's answer, posts it and closes the tab", async () => {
    const s = setup();
    expect(await s.sa.tick()).toBe("opened");
    expect(s.opened.map((o) => o.url)).toEqual([url("noi chien")]);
    expect(await s.sa.tick()).toBe("waiting");
    expect(s.opened).toHaveLength(1);
    expect(await s.sa.activeTabIds()).toEqual([70]);
    expect(await s.sa.isBusy()).toBe(true);
    expect(s.alarms).toContain(`+${SA_WATCHDOG_ALARM}`);

    expect(await s.sa.onTabReady(70, url("noi chien"))).toBe(true);
    expect(await s.sa.onResult(70, answer("noi chien"))).toBe(true);
    expect(s.closed).toEqual([70]);
    expect(s.posts).toHaveLength(1);
    expect(s.posts[0]?.token).toBe("jci_x");
    expect(s.posts[0]?.post).toMatchObject({ dataset: "shopeeanalytics_market", keyword: "noi chien", outcome: "ok", collected_at: "2026-12-23", source_version: "0.3.48" });
    expect(s.posts[0]?.post.data?.sanPham).toHaveLength(3);

    expect(await s.sa.tick()).toBe("gap");
    s.clock.now += GAP;
    expect(await s.sa.tick()).toBe("opened");
    expect(s.opened[1]?.url).toBe(url("noi chien mau"));
    await s.sa.onResult(71, answer("noi chien mau"));
    s.clock.now += GAP;
    await s.sa.tick();
    expect(s.opened[2]?.url).toBe(url("binh giu nhiet"));
    await s.sa.onResult(72, answer("binh giu nhiet"));
    expect(s.sched()?.run).toBeUndefined();
    expect(s.sched()?.lastRunDay).toBe("2026-12-23");
    expect(Object.keys(s.sched()?.lastRead ?? {}).sort()).toEqual(["binh giu nhiet", "noi chien", "noi chien mau"]);
    expect(s.alarms).toContain(`-${SA_WATCHDOG_ALARM}`);
    expect(await s.sa.tick()).toBe("done_today");
  });

  it("ignores other tabs and an answer for another keyword", async () => {
    const s = setup();
    await s.sa.tick();
    expect(await s.sa.onResult(999, answer("noi chien"))).toBe(false);
    expect(await s.sa.onTabReady(999, url("noi chien"))).toBe(false);
    await s.sa.onResult(70, answer("something else"));
    expect(s.posts).toEqual([]);
    expect(s.closed).toEqual([]);
  });

  it("times out a tab with no answer and moves on; a tab the seller closed is not closed again", async () => {
    const s = setup();
    await s.sa.tick();
    s.clock.now += SA_JOB_TIMEOUT_MS + 1;
    expect(await s.sa.tick()).toBe("timeout");
    expect(s.closed).toEqual([70]);
    s.clock.now += GAP;
    await s.sa.tick();
    await s.sa.onTabRemoved(71);
    expect(s.closed).toEqual([70]);
    expect(s.sched()?.run?.index).toBe(2);
    expect(s.posts).toEqual([]);
  });

  it("a page that leaves the market tool is a redirect, not a read", async () => {
    const s = setup();
    await s.sa.tick();
    await s.sa.onTabReady(70, "https://www.shopeeanalytics.com/vn/search/keyword?keyword=x");
    expect(s.closed).toEqual([70]);
    expect(s.sched()?.run?.outcomes).toEqual({ "noi chien": "redirected" });
  });

  it("a post that fails is counted and the run goes on (no zero, no retry storm)", async () => {
    const s = setup({ postFails: true });
    await s.sa.tick();
    await s.sa.onResult(70, answer("noi chien"));
    expect(s.sched()?.run?.outcomes).toEqual({ "noi chien": "post_failed" });
    expect(s.sched()?.lastRead).toEqual({});
  });
});

describe("SaMarketScheduler: walls and drift (A2)", () => {
  it("a 403 answer blocks with a back-off, posts `blocked` with no data and opens nothing else", async () => {
    const s = setup();
    await s.sa.tick();
    await s.sa.onResult(70, answer("noi chien", { status: 403, body: null }));
    expect(s.closed).toEqual([70]);
    expect(s.posts.map((p) => p.post)).toEqual([expect.objectContaining({ outcome: "blocked", reason: "captcha", data: null })]);
    expect(s.sched()?.blocked).toMatchObject({ reason: "captcha", until: T0 + READER_BLOCK_CAPTCHA_MS });
    expect(s.sched()?.run).toBeUndefined();
    s.clock.now += GAP;
    expect(await s.sa.tick()).toBe("blocked");
    expect(s.opened).toHaveLength(1);
    // 0.3.56 (item 5): "Đồng bộ" leaves a CAPTCHA block until its time is up
    await s.sa.clearBlock();
    expect(s.sched()?.blocked).toMatchObject({ reason: "captcha" });
    s.clock.now = T0 + READER_BLOCK_CAPTCHA_MS + 1;
    await s.sa.clearBlock();
    expect(s.sched()?.blocked).toBeUndefined();
  });

  it("an empty table or a non-success answer is blocked, never zero demand", async () => {
    const empty = JSON.parse(JSON.stringify(fixture));
    empty.data.sanPham = [];
    for (const body of [empty, { ...fixture, status: "limit" }]) {
      const s = setup();
      await s.sa.tick();
      await s.sa.onResult(70, answer("noi chien", { body }));
      expect(s.posts[0]?.post.outcome).toBe("blocked");
      expect(s.posts[0]?.post.data).toBeNull();
      expect(s.sched()?.blocked?.until).toBe(T0 + READER_BLOCK_LOGIN_MS);
      expect(s.sched()?.lastRead).toEqual({});
    }
  });

  it("a login or challenge page blocks (path on ready, relay notice, late redirect seen by the watchdog)", async () => {
    const a = setup();
    await a.sa.tick();
    await a.sa.onTabReady(70, "https://www.shopeeanalytics.com/login?next=x");
    expect(a.sched()?.blocked?.reason).toBe("login");
    expect(a.posts[0]?.post).toMatchObject({ outcome: "blocked", reason: "login", data: null });

    const b = setup();
    await b.sa.tick();
    expect(await b.sa.onBlocked(70, "captcha")).toBe(true);
    expect(b.sched()?.blocked?.reason).toBe("captcha");
    expect(await b.sa.onBlocked(999, "captcha")).toBe(false);

    const c = setup();
    await c.sa.tick();
    c.inspection.set(70, { open: true, url: "https://www.shopeeanalytics.com/cdn-cgi/challenge-platform/x" });
    c.clock.now += 30_000;
    expect(await c.sa.tick()).toBe("blocked:captcha");
  });

  it("drift stops the SA reader for this version, posts `drift` with no data and ends the run", async () => {
    const s = setup();
    await s.sa.tick();
    await s.sa.onResult(70, answer("noi chien", { body: { status: "success", data: { products: [] } } }));
    expect(s.posts.map((p) => p.post)).toEqual([expect.objectContaining({ outcome: "drift", reason: "sanPham", data: null })]);
    expect(s.sched()?.run).toBeUndefined();
    expect(s.sched()?.stopped).toMatchObject({ version: "0.3.48", reason: "sanPham" });
    s.clock.now += 24 * 3_600_000;
    expect(await s.sa.tick()).toBe("stopped");
  });

  it("an HTTP error is an `error` post for that keyword; the run goes on", async () => {
    const s = setup();
    await s.sa.tick();
    await s.sa.onResult(70, answer("noi chien", { status: 502, body: null }));
    expect(s.posts[0]?.post).toMatchObject({ outcome: "error", reason: "http_502", data: null });
    expect(s.sched()?.blocked).toBeUndefined();
    expect(s.sched()?.run?.index).toBe(1);
  });

  it("F3: a 503 blocks with the long back-off and opens no further tab", async () => {
    const s = setup();
    await s.sa.tick();
    await s.sa.onResult(70, answer("noi chien", { status: 503, body: null }));
    expect(s.posts[0]?.post).toMatchObject({ outcome: "blocked", reason: "unavailable", data: null });
    expect(s.sched()?.blocked).toMatchObject({ reason: "unavailable", until: T0 + READER_BLOCK_CAPTCHA_MS });
    expect(s.sched()?.run).toBeUndefined();
    expect(s.sched()?.stopped).toBeUndefined();
    s.clock.now += GAP;
    expect(await s.sa.tick()).toBe("blocked");
    expect(s.opened).toHaveLength(1);
  });

  it("F3: a 2xx HTML wall page (no JSON) blocks with a back-off; the reader is not stopped for the version", async () => {
    const s = setup();
    await s.sa.tick();
    await s.sa.onResult(70, answer("noi chien", { status: 200, body: null }));
    expect(s.posts[0]?.post).toMatchObject({ outcome: "blocked", reason: "not_json", data: null });
    expect(s.sched()?.blocked?.reason).toBe("not_json");
    expect(s.sched()?.stopped).toBeUndefined();
    expect(s.opened).toHaveLength(1);
  });

  it("a shape change on a JSON success answer stays drift", async () => {
    const s = setup();
    await s.sa.tick();
    await s.sa.onResult(70, answer("noi chien", { body: { status: "success", data: { sanPham: "x" } } }));
    expect(s.posts[0]?.post).toMatchObject({ outcome: "drift", reason: "sanPham" });
    expect(s.sched()?.stopped?.version).toBe("0.3.48");
  });
});

describe("SaMarketScheduler: never stops the Shopee readers (G-NOBLOCK)", () => {
  it("a block or a drift touches only its own state key", async () => {
    const s = setup();
    const shopee = {
      market: { lastRead: { x: "2026-12-20" } },
      readers: { lastRunDay: "2026-12-23" },
      stopped: {},
      lastPosts: {},
    };
    Object.assign(s.storage.data, JSON.parse(JSON.stringify(shopee)));
    await s.sa.tick();
    await s.sa.onResult(70, answer("noi chien", { status: 403, body: null }));
    const d = setup();
    Object.assign(d.storage.data, JSON.parse(JSON.stringify(shopee)));
    await d.sa.tick();
    await d.sa.onResult(70, answer("noi chien", { body: { status: "success" } }));
    for (const x of [s, d]) {
      for (const [key, value] of Object.entries(shopee)) expect(x.storage.data[key]).toEqual(value);
      expect(x.alarms.every((a) => a.endsWith(SA_WATCHDOG_ALARM))).toBe(true);
    }
  });
});

describe("registerSaContentScripts (the hook and relay of an optional host)", () => {
  function api(granted: boolean, existing: string[] = []) {
    const registered: chrome.scripting.RegisteredContentScript[] = [];
    return {
      registered,
      deps: {
        contains: async (origins: string[]) => granted && origins.length === 1 && origins[0] === SA_ORIGIN_PATTERN,
        registeredIds: async (ids: string[]) => existing.filter((id) => ids.includes(id)),
        register: async (scripts: chrome.scripting.RegisteredContentScript[]) => void registered.push(...scripts),
      },
    };
  }

  it("registers nothing before the seller grants the origin", async () => {
    const a = api(false);
    expect(await registerSaContentScripts(a.deps)).toBe("not_granted");
    expect(a.registered).toEqual([]);
  });

  it("after the grant: the MAIN-world hook at document_start and the relay, on the market page only", async () => {
    const a = api(true);
    expect(await registerSaContentScripts(a.deps)).toBe("registered");
    expect(a.registered).toEqual([
      {
        id: SA_HOOK_SCRIPT_ID,
        matches: ["https://www.shopeeanalytics.com/vn/search/market*"],
        js: ["samarkethook.js"],
        runAt: "document_start",
        world: "MAIN",
        persistAcrossSessions: true,
      },
      {
        id: SA_RELAY_SCRIPT_ID,
        matches: ["https://www.shopeeanalytics.com/vn/search/market*"],
        js: ["samarketcontent.js"],
        runAt: "document_start",
        persistAcrossSessions: true,
      },
    ]);
  });

  it("does not register twice", async () => {
    const a = api(true, [SA_HOOK_SCRIPT_ID, SA_RELAY_SCRIPT_ID]);
    expect(await registerSaContentScripts(a.deps)).toBe("already");
    expect(a.registered).toEqual([]);
  });
});
