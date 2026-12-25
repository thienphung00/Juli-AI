// ETL-I4 keyword half (Q249, Q236): the ShopeeAnalytics keyword-page run, with fakes for Chrome
// (as sa-market-scheduler.test.ts). Invented values only.
import { describe, expect, it } from "vitest";
import {
  registerSaKeywordContentScripts,
  SA_KEYWORD_HOOK_SCRIPT_ID,
  SA_KEYWORD_RELAY_SCRIPT_ID,
  SA_KEYWORD_RUN_ALARM,
  SA_KEYWORD_WATCHDOG_ALARM,
  SaKeywordScheduler,
  type SaKeywordSchedule,
} from "../src/platforms/shopee/background/sa-keyword";
import { SA_HOOK_SCRIPT_ID, SA_RELAY_SCRIPT_ID, SA_RUN_ALARM, SA_WATCHDOG_ALARM } from "../src/platforms/shopee/background/sa-market";
import { MARKET_RUN_ALARM, MARKET_WATCHDOG_ALARM } from "../src/platforms/shopee/background/market";
import {
  READER_BLOCK_CAPTCHA_MS,
  READER_BLOCK_LOGIN_MS,
  READER_PAGE_GAP_JITTER_MS,
  READER_PAGE_GAP_MS,
  SA_JOB_TIMEOUT_MS,
  SA_ORIGIN_PATTERN,
} from "../src/platforms/shopee/config";
import type { SaKeywordCard, SaKeywordData, SaKeywordPlan, SaKeywordPost } from "../src/platforms/shopee/sa-keyword";

const T0 = Date.UTC(2026, 11, 24, 3, 0, 0); // 2026-12-24 10:00 GMT+7
const DAY_MS = 86_400_000;
const GAP = READER_PAGE_GAP_MS + READER_PAGE_GAP_JITTER_MS + 1;
const TOKEN = {
  token: "jci_x",
  token_id: "t1",
  shop_id: "5b0c1d2e-3f40-4a51-8b62-7c83d94e0a15",
  platform: "shopee",
  expires_at: "2027-01-10T00:00:00Z",
  rotate_after: "2026-12-30T00:00:00Z",
};
const PLAN: SaKeywordPlan = {
  enabled: true,
  max_per_product: 3,
  products: [{ item_id: "1", keywords: ["kw a", "kw b"] }],
  due_keywords: ["kw a"],
  sa_enabled: true,
  sa_due_keywords: ["kw a", "kw b"],
  sa_keyword_enabled: true,
  sa_keyword_due: ["kw a", "kw b", "kw c", "kw d", "kw e", "kw f"],
};
const DATA: SaKeywordData = {
  volume: 1_000,
  difficulty: 40,
  difficulty_word: "trung bình",
  cpc_min: 100,
  cpc_max: 900,
  suggestions: 50,
  shown_count: 20,
  shown_total: 3_000,
  peak_month: "2026-10",
  updated_on: "2026-12-01",
  related: [{ keyword: "kw a mini", volume: 90 }],
};

class MemoryStorage {
  data: Record<string, unknown> = {};
  writes: string[] = [];
  async get(keys?: string | string[] | null) {
    const list = keys == null ? Object.keys(this.data) : Array.isArray(keys) ? keys : [keys];
    return Object.fromEntries(list.filter((k) => this.data[k] != null).map((k) => [k, this.data[k]]));
  }
  async set(items: Record<string, unknown>) {
    this.writes.push(...Object.keys(items));
    Object.assign(this.data, items);
  }
}

function setup(opts: { plan?: SaKeywordPlan | null | Error; granted?: boolean; otherBusy?: boolean; postFails?: boolean } = {}) {
  const storage = new MemoryStorage();
  storage.data.token = TOKEN;
  storage.data.saMarket = { lastRead: { "kw a": "2026-12-20" }, lastRunDay: "2026-12-24" };
  const marketBefore = JSON.stringify(storage.data.saMarket);
  const clock = { now: T0 };
  const opened: { id: number; url: string }[] = [];
  const closed: number[] = [];
  const alarms: string[] = [];
  const posts: { token: string; post: SaKeywordPost }[] = [];
  const calls = { plan: 0 };
  const inspection = new Map<number, { open: boolean; url?: string }>();
  let nextId = 80;
  const kw = new SaKeywordScheduler({
    storage,
    version: "0.3.51",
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
    sink: {
      postSaKeyword: async (token, post) => {
        if (opts.postFails) throw new Error("net");
        posts.push({ token, post });
      },
    },
    otherBusy: async () => opts.otherBusy ?? false,
  });
  const sched = () => storage.data.saKeyword as SaKeywordSchedule | undefined;
  return { storage, clock, opened, closed, alarms, posts, calls, inspection, kw, sched, marketBefore };
}

const ok = (keyword: string, extra: Record<string, unknown> = {}) => ({
  keyword,
  wall: null,
  card: { ok: true, keyword, data: DATA } satisfies SaKeywordCard,
  capturedAt: T0,
  ...extra,
});
const url = (kw: string) => `https://www.shopeeanalytics.com/vn/search/keyword?keyword=${encodeURIComponent(kw)}`;

async function readOne(s: ReturnType<typeof setup>, keyword: string): Promise<void> {
  const tab = s.opened[s.opened.length - 1] as { id: number; url: string };
  expect(tab.url).toBe(url(keyword));
  await s.kw.onTabReady(tab.id, tab.url);
  await s.kw.onResult(tab.id, ok(keyword));
  s.clock.now += GAP;
  await s.kw.tick();
}

describe("SaKeywordScheduler: the daily cap of 4 pages (A3, Q236)", () => {
  it("opens at most 4 keyword pages a day, one tab at a time, only from sa_keyword_due", async () => {
    const s = setup();
    expect(await s.kw.tick()).toBe("opened");
    expect(await s.kw.tick()).toBe("waiting");
    expect(s.opened).toHaveLength(1); // one tab at a time
    for (const k of ["kw a", "kw b", "kw c", "kw d"]) await readOne(s, k);
    expect(s.opened.map((o) => o.url)).toEqual(["kw a", "kw b", "kw c", "kw d"].map(url));
    expect(s.posts.map((p) => p.post.outcome)).toEqual(["ok", "ok", "ok", "ok"]);
    expect(s.sched()?.pages).toEqual({ day: "2026-12-24", count: 4 });
    expect(s.sched()?.run).toBeUndefined();
  });

  it("a second run the same day ('Đồng bộ') opens no page beyond the 4", async () => {
    const s = setup();
    await s.kw.tick();
    for (const k of ["kw a", "kw b", "kw c", "kw d"]) await readOne(s, k);
    await s.kw.clearBlock();
    s.storage.data.saKeyword = { ...(s.sched() as SaKeywordSchedule), lastRunDay: undefined };
    expect(await s.kw.tick()).toBe("cap_reached");
    expect(s.opened).toHaveLength(4);
  });

  it("counts a page that was opened even if it was never posted, and resets the next GMT+7 day", async () => {
    const s = setup();
    await s.kw.tick();
    await s.kw.onTabRemoved(80); // the seller closed it: the lookup was still spent
    expect(s.sched()?.pages).toEqual({ day: "2026-12-24", count: 1 });
    s.clock.now = T0 + DAY_MS;
    s.storage.data.saKeyword = { ...(s.sched() as SaKeywordSchedule), run: undefined };
    expect(await s.kw.tick()).toBe("opened");
    expect(s.sched()?.pages).toEqual({ day: "2026-12-25", count: 1 });
  });

  it("opens nothing when the list is missing or empty, and never falls back to the market lists", async () => {
    const { sa_keyword_due: _drop, ...without } = PLAN;
    for (const plan of [without, { ...PLAN, sa_keyword_due: [] }]) {
      const s = setup({ plan: plan as SaKeywordPlan });
      expect(await s.kw.tick()).toBe("nothing_to_do");
      expect(s.opened).toEqual([]);
      expect(s.posts).toEqual([]);
      expect(await s.kw.tick()).toBe("done_today");
    }
  });

  it("leaves the SA market run's storage untouched and has its own alarms and scripts", async () => {
    const s = setup();
    await s.kw.tick();
    await readOne(s, "kw a");
    await s.kw.onBlocked(81, "captcha");
    expect(JSON.stringify(s.storage.data.saMarket)).toBe(s.marketBefore);
    expect(s.storage.writes.every((k) => k === "saKeyword")).toBe(true);
    expect(new Set([SA_KEYWORD_RUN_ALARM, SA_KEYWORD_WATCHDOG_ALARM, SA_RUN_ALARM, SA_WATCHDOG_ALARM, MARKET_RUN_ALARM, MARKET_WATCHDOG_ALARM]).size).toBe(6);
    expect(new Set([SA_KEYWORD_HOOK_SCRIPT_ID, SA_KEYWORD_RELAY_SCRIPT_ID, SA_HOOK_SCRIPT_ID, SA_RELAY_SCRIPT_ID]).size).toBe(4);
  });
});

describe("SaKeywordScheduler: on / off", () => {
  it("stays off without the optional permission or the server switch (a missing field is off)", async () => {
    const s = setup({ granted: false });
    expect(await s.kw.tick()).toBe("no_permission");
    expect(s.calls.plan).toBe(0);
    const { sa_keyword_enabled: _drop, ...without } = PLAN;
    for (const plan of [without, { ...PLAN, sa_keyword_enabled: false }, null]) {
      const off = setup({ plan: plan as SaKeywordPlan | null });
      expect(await off.kw.tick()).toBe("disabled");
      expect(off.opened).toEqual([]);
    }
  });

  it("runs on its own switch even when the SA market switch is off", async () => {
    const s = setup({ plan: { ...PLAN, sa_enabled: false } });
    expect(await s.kw.tick()).toBe("opened");
  });

  it("waits while another reader holds the tab budget; unpaired or plan failures open nothing", async () => {
    expect(await setup({ otherBusy: true }).kw.tick()).toBe("busy");
    const s = setup();
    s.storage.data.token = null;
    expect(await s.kw.tick()).toBe("unpaired");
    const down = setup({ plan: new Error("net") });
    expect(await down.kw.tick()).toBe("plan_failed");
    expect(down.sched()?.lastRunDay).toBeUndefined();
  });
});

describe("SaKeywordScheduler: walls and drift (A2)", () => {
  it("Q253: behind the lookup wall a readable card is posted ok (data.walled), and the run goes on within the cap", async () => {
    const s = setup();
    await s.kw.tick();
    for (const k of ["kw a", "kw b", "kw c", "kw d"]) {
      const tab = s.opened[s.opened.length - 1] as { id: number; url: string };
      expect(tab.url).toBe(url(k));
      await s.kw.onResult(tab.id, ok(k, { wall: "limit" }));
      s.clock.now += GAP;
      await s.kw.tick();
    }
    expect(s.posts.map((p) => [p.post.outcome, p.post.data?.walled])).toEqual([
      ["ok", true],
      ["ok", true],
      ["ok", true],
      ["ok", true],
    ]);
    expect(s.opened).toHaveLength(4); // the walled pages count: never a 5th
    expect(s.sched()?.pages).toEqual({ day: "2026-12-24", count: 4 });
    expect(s.sched()?.blocked).toBeUndefined();
    expect(Object.keys(s.sched()?.lastRead ?? {})).toHaveLength(4);
  });

  it("the lookup wall with no readable card posts blocked with no data, ends the run and backs off", async () => {
    const s = setup();
    await s.kw.tick();
    await s.kw.onResult(80, { keyword: "kw a", wall: "limit", card: { ok: false, reason: "keyword-summary" }, capturedAt: T0 });
    expect(s.posts[0]?.post).toMatchObject({ outcome: "blocked", reason: "limit", data: null });
    expect(s.sched()?.run).toBeUndefined();
    expect(s.sched()?.blocked?.until).toBe(T0 + READER_BLOCK_LOGIN_MS);
    expect(s.sched()?.stopped).toBeUndefined(); // a wall is not drift
    expect(s.opened).toHaveLength(1);
  });

  it("a challenge backs off for 72 h; a login redirect for 6 h", async () => {
    const s = setup();
    await s.kw.tick();
    await s.kw.onBlocked(80, "captcha");
    expect(s.sched()?.blocked?.until).toBe(T0 + READER_BLOCK_CAPTCHA_MS);
    expect(s.posts[0]?.post).toMatchObject({ outcome: "blocked", reason: "captcha" });
    const l = setup();
    await l.kw.tick();
    await l.kw.onTabReady(80, "https://www.shopeeanalytics.com/vn/login");
    expect(l.sched()?.blocked?.until).toBe(T0 + READER_BLOCK_LOGIN_MS);
    expect(await l.kw.tick()).toBe("blocked");
  });

  it("drift posts drift and stops the reader for this version", async () => {
    const s = setup();
    await s.kw.tick();
    await s.kw.onResult(80, { keyword: "kw a", wall: null, card: { ok: false, reason: "kw-related" }, capturedAt: T0 });
    expect(s.posts[0]?.post).toMatchObject({ outcome: "drift", reason: "kw-related", data: null });
    expect(s.sched()?.stopped).toMatchObject({ version: "0.3.51", reason: "kw-related" });
    s.clock.now += DAY_MS;
    expect(await s.kw.tick()).toBe("stopped");
  });

  it("a page that never answers times out and the run goes on; a stale answer is ignored", async () => {
    const s = setup();
    await s.kw.tick();
    expect(await s.kw.onResult(80, ok("other keyword"))).toBe(true);
    expect(s.posts).toEqual([]);
    s.clock.now += SA_JOB_TIMEOUT_MS + 1;
    expect(await s.kw.tick()).toBe("timeout");
    expect(s.closed).toEqual([80]);
    expect(await s.kw.onResult(99, ok("kw a"))).toBe(false); // not the run's tab
  });

  it("a malformed relay message is an error post, never ok", async () => {
    const s = setup();
    await s.kw.tick();
    await s.kw.onResult(80, { keyword: "kw a", wall: null, card: "nope", capturedAt: T0 });
    expect(s.posts[0]?.post).toMatchObject({ outcome: "error", reason: "message", data: null });
  });
});

describe("registerSaKeywordContentScripts", () => {
  it("registers the keyword hook (MAIN, document_start) and relay on the keyword page only after the grant", async () => {
    const registered: chrome.scripting.RegisteredContentScript[] = [];
    const deps = (granted: boolean, existing: string[] = []) => ({
      contains: async (origins: string[]) => granted && origins.includes(SA_ORIGIN_PATTERN),
      registeredIds: async () => existing,
      register: async (scripts: chrome.scripting.RegisteredContentScript[]) => void registered.push(...scripts),
    });
    expect(await registerSaKeywordContentScripts(deps(false))).toBe("not_granted");
    expect(await registerSaKeywordContentScripts(deps(true))).toBe("registered");
    expect(registered.map((s) => [s.id, s.js, s.world ?? "ISOLATED", s.runAt, s.matches])).toEqual([
      [SA_KEYWORD_HOOK_SCRIPT_ID, ["sakeywordhook.js"], "MAIN", "document_start", ["https://www.shopeeanalytics.com/vn/search/keyword*"]],
      [SA_KEYWORD_RELAY_SCRIPT_ID, ["sakeywordcontent.js"], "ISOLATED", "document_start", ["https://www.shopeeanalytics.com/vn/search/keyword*"]],
    ]);
    expect(await registerSaKeywordContentScripts(deps(true, [SA_KEYWORD_HOOK_SCRIPT_ID, SA_KEYWORD_RELAY_SCRIPT_ID]))).toBe("already");
  });
});
