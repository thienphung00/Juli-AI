import { describe, expect, it } from "vitest";
import { Connector } from "../src/platforms/shopee/background/connector";
import { MarketScheduler, MARKET_WATCHDOG_ALARM } from "../src/platforms/shopee/background/market";
import { loadState, saveState } from "../src/platforms/shopee/background/state";
import { MARKET_JOB_TIMEOUT_MS, READER_BLOCK_CAPTCHA_MS, READER_PAGE_GAP_JITTER_MS, READER_PAGE_GAP_MS } from "../src/platforms/shopee/config";
import { GatewayClient, type IngestBody } from "../src/platforms/shopee/ingest/client";
import type { MarketPlan } from "../src/platforms/shopee/market";
import type { TickReport } from "../src/platforms/shopee/background/scheduler";
import fixture from "./fixtures/market/search_items.json";
import current from "./fixtures/market/search_items_current.json";

const PILOT = "5b0c1d2e-3f40-4a51-8b62-7c83d94e0a15";
const T0 = Date.UTC(2026, 10, 5, 3, 0, 0); // 2026-11-05 10:00 GMT+7
const GAP = READER_PAGE_GAP_MS + READER_PAGE_GAP_JITTER_MS + 1;
const TOKEN = {
  token: "jci_x",
  token_id: "t1",
  shop_id: PILOT,
  platform: "shopee",
  expires_at: "2027-01-10T00:00:00Z",
  rotate_after: "2026-12-01T00:00:00Z",
};
const PLAN: MarketPlan = {
  enabled: true,
  max_per_product: 3,
  products: [{ item_id: "1", keywords: ["gang tay", "gang y te"] }, { item_id: "2", keywords: ["gang tay", "hop dung"] }],
  due_keywords: ["gang tay", "gang y te", "hop dung"],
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

class FakeClient extends GatewayClient {
  posts: { dataset: string; body: IngestBody }[] = [];
  drifts: string[] = [];
  ticks: TickReport[] = [];
  tickFails = false;
  async connectorTick(_t: string, report: TickReport) {
    if (this.tickFails) throw new Error("net");
    this.ticks.push(report);
    return {};
  }
  async post(_t: string, dataset: string, body: IngestBody) {
    this.posts.push({ dataset, body });
    return { rows: body.rows.length, duplicate: false };
  }
  async reportDrift(_t: string, dataset: string) {
    this.drifts.push(dataset);
    return {};
  }
}

function setup(opts: { shop?: string; plan?: MarketPlan | null | Error; otherBusy?: boolean } = {}) {
  const storage = new MemoryStorage();
  storage.data.token = { ...TOKEN, shop_id: opts.shop ?? PILOT };
  storage.data.readers = { lastRunDay: "2026-11-05" }; // 0.3.56 (t2 F4): today's reader pass ran here, so market may run
  const client = new FakeClient(async () => new Response("{}"));
  const clock = { now: T0 };
  const connector = new Connector({ storage, client, tabs: { sellerCentreTabs: async () => [], send: async () => undefined }, version: "0.3.5", now: () => clock.now });
  const opened: { id: number; url: string }[] = [];
  const closed: number[] = [];
  const alarms: string[] = [];
  const calls = { plan: 0 };
  let nextId = 50;
  const inspection = new Map<number, { open: boolean; url?: string }>();
  const market = new MarketScheduler({
    storage,
    version: "0.3.5",
    now: () => clock.now,
    random: () => 0,
    tabs: {
      open: async (url) => {
        const id = nextId++;
        opened.push({ id, url });
        return id;
      },
      close: async (id) => void closed.push(id),
      send: async () => undefined,
      inspect: async (id) => inspection.get(id) ?? { open: true, url: opened.find((o) => o.id === id)?.url },
    },
    alarms: { create: async (name) => void alarms.push(`+${name}`), clear: async (name) => void alarms.push(`-${name}`) },
    plan: async () => {
      calls.plan += 1;
      if (opts.plan instanceof Error) throw opts.plan;
      return opts.plan === undefined ? PLAN : opts.plan;
    },
    sink: { postMarket: (k, b, at) => connector.postMarket(k, b, at), reportTick: (r) => connector.reportTick(r) },
    otherBusy: async () => opts.otherBusy ?? false,
  });
  return { storage, client, connector, market, clock, opened, closed, alarms, calls, inspection };
}

const answer = (keyword: string, extra: Record<string, unknown> = {}) => ({ keyword, status: 200, body: fixture, capturedAt: T0, ...extra });

describe("MarketScheduler", () => {
  it("T11: runs for the paired shop, whichever it is; nothing when unpaired", async () => {
    expect(await setup({ shop: "someone-else" }).market.tick()).toBe("opened");
    const s = setup();
    s.storage.data.token = null;
    expect(await s.market.tick()).toBe("unpaired");
  });

  it("opens one background tab per keyword, de-duplicated, one at a time, with a gap", async () => {
    const s = setup();
    expect(await s.market.tick()).toBe("opened");
    expect(s.opened.map((o) => o.url)).toEqual(["https://shopee.vn/search?keyword=gang%20tay"]);
    expect(await s.market.tick()).toBe("waiting"); // second tick never opens a second tab
    expect(s.opened).toHaveLength(1);
    expect(await s.market.activeTabIds()).toEqual([50]);
    expect(await s.market.isBusy()).toBe(true);
    expect(s.alarms).toContain(`+${MARKET_WATCHDOG_ALARM}`);

    expect(await s.market.onTabReady(50, "https://shopee.vn/search?keyword=gang%20tay")).toBe(true);
    expect(await s.market.onResult(50, answer("gang tay"))).toBe(true);
    expect(s.closed).toEqual([50]);
    expect(s.client.posts.map((p) => p.dataset)).toEqual(["market_search"]);
    expect(s.client.posts[0]?.body.rows).toHaveLength(3);
    expect(await s.market.tick()).toBe("gap");
    s.clock.now += GAP;
    expect(await s.market.tick()).toBe("opened");
    expect(s.opened.map((o) => o.url)[1]).toBe("https://shopee.vn/search?keyword=gang%20y%20te");
    // the third (hop dung) after the second
    await s.market.onResult(51, answer("gang y te"));
    s.clock.now += GAP;
    await s.market.tick();
    await s.market.onResult(52, answer("hop dung"));
    const state = await loadState(s.storage);
    expect(state.market?.run).toBeUndefined();
    expect(state.market?.lastRunDay).toBe("2026-11-05");
    expect(Object.keys(state.market?.lastRead ?? {}).sort()).toEqual(["gang tay", "gang y te", "hop dung"]);
    expect(s.alarms).toContain(`-${MARKET_WATCHDOG_ALARM}`);
    expect(await s.market.tick()).toBe("done_today");
  });

  it("weekly: skips keywords read in the last 6 days; the server's due list gates too", async () => {
    const s = setup();
    // 0.3.56: only a read this version (or newer) made holds a keyword back (lastReadBy)
    await saveState(s.storage, {
      market: { lastRead: { "gang tay": "2026-11-01", "hop dung": "2026-10-20" }, lastReadBy: { "gang tay": "0.3.56", "hop dung": "0.3.56" } },
    });
    await s.market.tick();
    expect(s.opened.map((o) => o.url)).toEqual(["https://shopee.vn/search?keyword=gang%20y%20te"]);
    const due = setup({ plan: { ...PLAN, due_keywords: ["hop dung"] } });
    await due.market.tick();
    expect(due.opened.map((o) => o.url)).toEqual(["https://shopee.vn/search?keyword=hop%20dung"]);
  });

  it("does nothing when the server disables it, has nothing due, or is unreachable", async () => {
    expect(await setup({ plan: { ...PLAN, enabled: false } }).market.tick()).toBe("disabled");
    expect(await setup({ plan: { ...PLAN, due_keywords: [] } }).market.tick()).toBe("nothing_to_do");
    const down = setup({ plan: new Error("net") });
    expect(await down.market.tick()).toBe("plan_failed");
    expect(down.opened).toEqual([]);
    expect((await loadState(down.storage)).market?.lastRunDay).toBeUndefined(); // retried at the next alarm
  });

  it("waits while the Seller Centre readers or the backfill hold the pace budget", async () => {
    const s = setup({ otherBusy: true });
    expect(await s.market.tick()).toBe("busy");
    expect(s.calls.plan).toBe(0);
    expect(s.opened).toEqual([]);
  });

  it("a CAPTCHA answer (403) closes the tab, records the block and opens nothing else", async () => {
    const s = setup();
    await s.market.tick();
    await s.market.onResult(50, answer("gang tay", { status: 403, body: null }));
    expect(s.closed).toEqual([50]);
    const state = await loadState(s.storage);
    expect(state.market?.blocked?.reason).toBe("captcha");
    expect(state.market?.blocked?.until).toBe(T0 + READER_BLOCK_CAPTCHA_MS);
    expect(state.market?.run).toBeUndefined();
    expect(s.opened).toHaveLength(1);
    s.clock.now += GAP;
    expect(await s.market.tick()).toBe("blocked");
    // 0.3.56 (item 5): "Đồng bộ" leaves a CAPTCHA block until its time is up
    await s.market.clearBlock();
    expect((await loadState(s.storage)).market?.blocked?.reason).toBe("captcha");
    s.clock.now = T0 + READER_BLOCK_CAPTCHA_MS + 1;
    await s.market.clearBlock();
    expect((await loadState(s.storage)).market?.blocked).toBeUndefined();
  });

  it("a login / verify page blocks (path on ready, relay notice, redirect found by the watchdog)", async () => {
    const a = setup();
    await a.market.tick();
    await a.market.onTabReady(50, "https://shopee.vn/buyer/login?next=x");
    expect((await loadState(a.storage)).market?.blocked?.reason).toBe("login");

    const b = setup();
    await b.market.tick();
    expect(await b.market.onBlocked(50, "captcha")).toBe(true);
    expect((await loadState(b.storage)).market?.blocked?.reason).toBe("captcha");
    expect(await b.market.onBlocked(999, "captcha")).toBe(false);

    const c = setup();
    await c.market.tick();
    c.inspection.set(50, { open: true, url: "https://shopee.vn/verify/traffic/error" });
    c.clock.now += 30_000;
    expect(await c.market.tick()).toBe("blocked:captcha");
  });

  it("times out a tab with no answer, and moves on when the seller closes the tab", async () => {
    const s = setup();
    await s.market.tick();
    s.clock.now += MARKET_JOB_TIMEOUT_MS + 1;
    expect(await s.market.tick()).toBe("timeout");
    expect(s.closed).toEqual([50]);
    s.clock.now += GAP;
    await s.market.tick();
    await s.market.onTabRemoved(51);
    expect(s.closed).toEqual([50]); // the tab is already gone: not closed again
    const state = await loadState(s.storage);
    expect(state.market?.run?.index).toBe(2);
    expect(state.market?.lastRead).toEqual({});
  });

  it("ignores other tabs, and an answer for another keyword", async () => {
    const s = setup();
    await s.market.tick();
    expect(await s.market.onResult(999, answer("gang tay"))).toBe(false);
    expect(await s.market.onTabReady(999, "https://shopee.vn/search")).toBe(false);
    await s.market.onResult(50, answer("something else"));
    expect(s.client.posts).toEqual([]);
    expect(s.closed).toEqual([]);
  });

  it("drift pauses market_search for this version, posts nothing, reports once and ends the run", async () => {
    const s = setup();
    await s.market.tick();
    await s.market.onResult(50, answer("gang tay", { body: { error: null, nothing: true } }));
    expect(s.client.posts).toEqual([]);
    expect(s.client.drifts).toEqual(["market_search"]);
    expect(s.closed).toEqual([50]);
    expect((await loadState(s.storage)).market?.run).toBeUndefined();
    s.clock.now += 24 * 3_600_000;
    expect(await s.market.tick()).toBe("stopped");
    // a new extension version tries again
    const state = await loadState(s.storage);
    expect(state.stopped.market_search?.version).toBe("0.3.5");
  });
});

describe("the market run report (outcomes.market_search of the Connector tick)", () => {
  /** What POST /v1/ingest/connector-ticks accepts (api/routes/ingest_connector_ticks.py). */
  function expectAccepted(tick: TickReport) {
    expect(tick.trigger).toMatch(/^[a-z_]{1,32}$/);
    expect(tick.trigger).not.toBe("daily"); // "daily" replaces the reader blocks and queues new cards
    expect(tick.result).toMatch(/^[A-Za-z0-9_.:\-]{1,80}$/);
    for (const [key, value] of Object.entries(tick.outcomes ?? {})) {
      expect(key).toMatch(/^[a-z_]{1,48}$/);
      expect(value.length).toBeLessThanOrEqual(160);
    }
  }
  const ticksOf = (s: ReturnType<typeof setup>) => s.client.ticks;
  const next = async (s: ReturnType<typeof setup>) => {
    s.clock.now += GAP;
    await s.market.tick();
  };

  it("a finished run reports once: keywords read, cards read and saved, no stop", async () => {
    const s = setup();
    await s.market.tick();
    await s.market.onResult(50, answer("gang tay"));
    await next(s);
    await s.market.onResult(51, answer("gang y te"));
    expect(ticksOf(s)).toEqual([]); // only when the run ends
    await next(s);
    await s.market.onResult(52, answer("hop dung"));
    expect(ticksOf(s)).toEqual([
      {
        kind: "run",
        trigger: "market",
        result: "finished",
        day: "2026-11-05",
        at: new Date(s.clock.now).toISOString(),
        outcomes: { market_ads: "0=3/0/-1,1=3/0/-1,2=3/0/-1", market_search: "done:market_search=posted|keywords=3/3,cards_read=9,cards_saved=9,stopped=none" },
      },
    ]);
    expectAccepted(ticksOf(s)[0]!);
  });

  it("a CAPTCHA stops the run, is reported, and no further page is opened or retried", async () => {
    const s = setup();
    await s.market.tick();
    await s.market.onResult(50, answer("gang tay"));
    await next(s);
    await s.market.onResult(51, answer("gang y te", { status: 403, body: null }));
    expect(ticksOf(s)).toHaveLength(1);
    expect(ticksOf(s)[0]).toMatchObject({
      result: "blocked:market_captcha",
      outcomes: { market_search: "blocked:market_captcha|keywords=1/3,cards_read=3,cards_saved=3,stopped=captcha" },
    });
    expectAccepted(ticksOf(s)[0]!);
    for (let i = 0; i < 3; i++) await next(s);
    expect(s.opened).toHaveLength(2);
    // 0.3.56 (row ii): the blocked lane is told once that day as a skip (never a run, never twice)
    expect(ticksOf(s)).toHaveLength(2);
    expect(ticksOf(s)[1]).toMatchObject({ kind: "skip", trigger: "market", result: "blocked:captcha" });
  });

  it("a login wall is reported as its own stop reason", async () => {
    const s = setup();
    await s.market.tick();
    await s.market.onTabReady(50, "https://shopee.vn/buyer/login");
    expect(ticksOf(s)[0]?.outcomes).toEqual({
      market_search: "blocked:market_login|keywords=0/3,cards_read=0,cards_saved=0,stopped=login",
    });
  });

  it("the current answer is posted and counted; a card without a verified price is read but not saved", async () => {
    const body = JSON.parse(JSON.stringify(current));
    body.items[1].item_data.item_card_display_price.hidden_price_display_text = "?";
    const s = setup({ plan: { ...PLAN, due_keywords: ["hop dung"] } });
    await s.market.tick();
    await s.market.onResult(50, answer("hop dung", { body }));
    expect(s.client.drifts).toEqual([]);
    expect(s.client.posts[0]?.body.rows).toHaveLength(2);
    expect(ticksOf(s)[0]?.outcomes).toEqual({
      market_ads: "0=3/0/0",
      market_search: "done:market_search=posted|keywords=1/1,cards_read=3,cards_saved=2,stopped=none",
    });
    expectAccepted(ticksOf(s)[0]!);
  });

  it("an implausible price scale stops the run after one page and says so", async () => {
    const body = JSON.parse(JSON.stringify(current));
    for (const card of body.items) {
      card.item_data.item_card_display_price.price = card.item_card_displayed_asset.display_price.price = 100_000;
    }
    const s = setup();
    await s.market.tick();
    await s.market.onResult(50, answer("gang tay", { body }));
    expect(s.client.posts).toEqual([]);
    expect(s.client.drifts).toEqual(["market_search"]);
    expect(ticksOf(s)[0]).toMatchObject({
      result: "price_scale",
      outcomes: { market_search: "error:market:price_scale|keywords=1/3,cards_read=3,cards_saved=0,stopped=price_scale" },
    });
    expectAccepted(ticksOf(s)[0]!);
    await next(s);
    expect(s.opened).toHaveLength(1);
  });

  it("any other drift is reported as drift", async () => {
    const s = setup();
    await s.market.tick();
    await s.market.onResult(50, answer("gang tay", { body: { error: null, nothing: true } }));
    expect(ticksOf(s)[0]?.outcomes).toEqual({
      market_ads: "0=0/0/-1",
      market_search: "error:market:drift|keywords=1/3,cards_read=0,cards_saved=0,stopped=drift",
    });
  });

  it("a run in which no page answered is an error with the failed count", async () => {
    const s = setup();
    await s.market.tick();
    for (let i = 0; i < 3; i++) {
      s.clock.now += MARKET_JOB_TIMEOUT_MS + 1;
      await s.market.tick();
      if (i < 2) await next(s);
    }
    expect(ticksOf(s)[0]).toMatchObject({
      result: "finished",
      outcomes: { market_search: "error:market:nothing_saved|keywords=0/3,cards_read=0,cards_saved=0,stopped=none,failed=3" },
    });
  });

  it("empty answers are a read with nothing to save", async () => {
    const s = setup({ plan: { ...PLAN, due_keywords: ["hop dung"] } });
    await s.market.tick();
    await s.market.onResult(50, answer("hop dung", { body: { error: null, items: [] } }));
    expect(ticksOf(s)[0]?.outcomes).toEqual({
      market_ads: "0=0/0/-1",
      market_search: "done:market_search=ignored|keywords=1/1,cards_read=0,cards_saved=0,stopped=none",
    });
  });

  it("cards waiting in the retry queue are not counted as saved", async () => {
    const s = setup({ plan: { ...PLAN, due_keywords: ["hop dung"] } });
    s.client.post = async () => {
      throw new Error("net");
    };
    await s.market.tick();
    await s.market.onResult(50, answer("hop dung"));
    expect(ticksOf(s)[0]?.outcomes).toEqual({
      market_ads: "0=3/0/-1",
      market_search: "done:market_search=queued|keywords=1/1,cards_read=3,cards_saved=0,stopped=none,queued=3",
    });
  });

  it("an expired run is reported; a report that cannot be sent changes nothing", async () => {
    const s = setup();
    await s.market.tick();
    s.clock.now += 4 * 3_600_000;
    expect(await s.market.tick()).toBe("expired");
    expect(ticksOf(s)[0]?.outcomes).toEqual({
      market_search: "error:market:expired|keywords=0/3,cards_read=0,cards_saved=0,stopped=expired",
    });

    const down = setup();
    down.client.tickFails = true;
    await down.market.tick();
    await down.market.onResult(50, answer("gang tay", { status: 403, body: null }));
    expect((await loadState(down.storage)).market?.blocked?.reason).toBe("captcha");
    expect((await loadState(down.storage)).market?.run).toBeUndefined();
  });

  it("no run, no report (busy, nothing due); 0.3.56: a disabled lane is told once as a skip", async () => {
    for (const opts of [{ otherBusy: true }, { plan: { ...PLAN, due_keywords: [] } }]) {
      const s = setup(opts);
      await s.market.tick();
      expect(ticksOf(s)).toEqual([]);
    }
    const off = setup({ plan: { ...PLAN, enabled: false } });
    await off.market.tick();
    expect(ticksOf(off)).toEqual([expect.objectContaining({ kind: "skip", trigger: "market", result: "disabled" })]);
  });
});

describe("Connector.postMarket", () => {
  it("does not post a stopped dataset; reports drift once", async () => {
    const s = setup();
    const bad = { error: null, items: [{ item_basic: { itemid: 1 } }] };
    expect(await s.connector.postMarket("k", bad, T0)).toBe("drift");
    expect(await s.connector.postMarket("k", fixture, T0)).toBe("stopped");
    expect(s.client.posts).toEqual([]);
    expect(s.client.drifts).toEqual(["market_search"]);
  });
  it("posts a good page to /shopee/market_search with period granularity", async () => {
    const s = setup();
    expect(await s.connector.postMarket("k", fixture, T0)).toBe("posted");
    expect(s.client.posts[0]?.dataset).toBe("market_search");
    expect(s.client.posts[0]?.body.period.granularity).toBe("period");
  });
});

describe("ETL-I2 (Q243): only keyword search pages open, never a category page", () => {
  it("a plan that also names categories opens one keyword search page per keyword and nothing else", async () => {
    // a server that one day sends categories (not part of the plan today) changes nothing
    const plan = { ...PLAN, categories: ["100001", "11000001"], due_categories: ["100001"] } as MarketPlan;
    const s = setup({ plan });
    for (let i = 0; i < 6; i += 1) {
      await s.market.tick();
      const last = s.opened[s.opened.length - 1];
      if (last) await s.market.onResult(last.id, answer(decodeURIComponent(last.url.split("keyword=")[1] ?? "")));
      s.clock.now += GAP;
    }
    expect(s.opened.map((o) => o.url)).toEqual([
      "https://shopee.vn/search?keyword=gang%20tay",
      "https://shopee.vn/search?keyword=gang%20y%20te",
      "https://shopee.vn/search?keyword=hop%20dung",
    ]);
    for (const { url } of s.opened) {
      expect(url).toMatch(/^https:\/\/shopee\.vn\/search\?keyword=[^&]+$/);
      expect(url).not.toMatch(/-cat\.|recommend|\/mall\//);
    }
  });
});
