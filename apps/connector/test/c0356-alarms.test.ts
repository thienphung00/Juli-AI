// Connector 0.3.56, track t2-alarms (GAP-market-search-not-recurring-r1, GAP-update-loses-run-watchdog).
// Fakes for Chrome (alarms, tabs, storage); invented keywords and ids only, no client data.
// (i) catch-up + alarms that keep their place, (ii) blocked / disabled skip ticks, (iv) market under the readers'
// rules + its own cap, item 5 manual sync vs a CAPTCHA, item 6 keyword order + old reads, item 7 heal,
// 7b last_collected_error, item 8 first tick after pairing.
import { describe, expect, it } from "vitest";
import { Connector } from "../src/platforms/shopee/background/connector";
import { type CatchUpLane, type DailyAlarm, LANE_ALARMS_KEY, LaneAlarms } from "../src/platforms/shopee/background/lane-alarms";
import { MARKET_RUN_ALARM, MARKET_WATCHDOG_ALARM, MarketScheduler } from "../src/platforms/shopee/background/market";
import { SA_RUN_ALARM, SA_WATCHDOG_ALARM, SaMarketScheduler } from "../src/platforms/shopee/background/sa-market";
import { SA_KEYWORD_RUN_ALARM, SA_KEYWORD_WATCHDOG_ALARM, SaKeywordScheduler } from "../src/platforms/shopee/background/sa-keyword";
import type { TickReport } from "../src/platforms/shopee/background/scheduler";
import { loadState } from "../src/platforms/shopee/background/state";
import {
  MARKET_DAILY_CAP,
  MARKET_RUN_START_JITTER_MINUTES,
  MARKET_RUN_START_MIN_MINUTES,
  READER_BLOCK_CAPTCHA_MS,
  READER_PAGE_GAP_JITTER_MS,
  READER_PAGE_GAP_MS,
  READER_RUN_PERIOD_MINUTES,
  SA_KEYWORD_RUN_START_JITTER_MINUTES,
  SA_KEYWORD_RUN_START_MIN_MINUTES,
  SA_RUN_START_JITTER_MINUTES,
  SA_RUN_START_MIN_MINUTES,
  SYNC_PERIOD_MINUTES,
  SYNC_START_JITTER_MINUTES,
} from "../src/platforms/shopee/config";
import { GatewayClient } from "../src/platforms/shopee/ingest/client";
import { type MarketPlan, pickKeywords } from "../src/platforms/shopee/market";
import type { SaKeywordPlan } from "../src/platforms/shopee/sa-keyword";
import { gmt7Date } from "../src/core/time";

const HOUR = 3_600_000;
const DAY = 24 * HOUR;
const NOW = Date.UTC(2026, 11, 28, 3, 0, 0); // 2026-12-28 10:00 GMT+7
const TODAY = "2026-12-28";
const GAP = READER_PAGE_GAP_MS + READER_PAGE_GAP_JITTER_MS + 1;
const TOKEN = {
  token: "jci_x",
  token_id: "t1",
  shop_id: "5b0c1d2e-3f40-4a51-8b62-7c83d94e0a15",
  platform: "shopee",
  expires_at: "2027-06-10T00:00:00Z",
  rotate_after: "2027-05-30T00:00:00Z",
};
const PLAN: SaKeywordPlan = {
  enabled: true,
  max_per_product: 3,
  products: [{ item_id: "1", keywords: ["kw a", "kw b", "kw c"] }],
  due_keywords: ["kw a", "kw b", "kw c"],
  sa_enabled: true,
  sa_due_keywords: ["kw a"],
  sa_keyword_enabled: true,
  sa_keyword_due: ["kw a"],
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

/** chrome.alarms: create replaces by name; a repeating alarm fires at most once, then moves on by its period. */
class FakeAlarms {
  map = new Map<string, { scheduledTime: number; period?: number }>();
  constructor(private readonly clock: { now: number }) {}
  async get(name: string) {
    const a = this.map.get(name);
    return a ? { scheduledTime: a.scheduledTime } : undefined;
  }
  async create(name: string, info: { when?: number; delayInMinutes?: number; periodInMinutes?: number }) {
    const at = info.when ?? this.clock.now + (info.delayInMinutes ?? 0) * 60_000;
    this.map.set(name, { scheduledTime: at, ...(info.periodInMinutes ? { period: info.periodInMinutes * 60_000 } : {}) });
  }
  async clear(name: string) {
    return this.map.delete(name);
  }
  clearAll() {
    this.map.clear();
  }
  /** The alarms due now, rescheduled (or removed) as Chrome does. */
  fire(): string[] {
    const now = this.clock.now;
    const fired: string[] = [];
    for (const [name, a] of [...this.map]) {
      if (a.scheduledTime > now) continue;
      fired.push(name);
      if (a.period) {
        let next = a.scheduledTime;
        while (next <= now) next += a.period;
        this.map.set(name, { ...a, scheduledTime: next });
      } else this.map.delete(name);
    }
    return fired;
  }
}

class FakeClient extends GatewayClient {
  ticks: TickReport[] = [];
  async connectorTick(_t: string, report: TickReport) {
    this.ticks.push(report);
    return {};
  }
  async pair() {
    return TOKEN;
  }
}

interface WorldOptions {
  plan?: () => SaKeywordPlan | null;
  granted?: boolean;
  version?: string;
}

/** The real lane schedulers on fakes, wired as sw.ts wires them. */
function world(opts: WorldOptions = {}) {
  const storage = new MemoryStorage();
  storage.data.token = TOKEN;
  const clock = { now: NOW };
  const alarms = new FakeAlarms(clock);
  const opened: { lane: string; id: number; url: string; at: number }[] = [];
  const closed = new Set<number>();
  const syncs: number[] = [];
  const reports: TickReport[] = [];
  const calls = { plan: 0 };
  let nextId = 100;
  const version = opts.version ?? "0.3.56";
  const tabsFor = (lane: string) => ({
    open: async (url: string) => {
      const id = nextId++;
      opened.push({ lane, id, url, at: clock.now });
      return id;
    },
    close: async (id: number) => void closed.add(id),
    send: async () => undefined,
    inspect: async (id: number) => (closed.has(id) ? { open: false } : { open: true, url: opened.find((o) => o.id === id)?.url }),
  });
  const plan = async () => {
    calls.plan += 1;
    return opts.plan ? opts.plan() : PLAN;
  };
  const alarmApi = {
    create: (name: string, info: { when?: number; delayInMinutes?: number; periodInMinutes?: number }) => alarms.create(name, info),
    clear: (name: string) => alarms.clear(name),
    get: (name: string) => alarms.get(name),
  };
  const client = new FakeClient(async () => new Response("{}"));
  const connector = new Connector({
    storage,
    client,
    version,
    now: () => clock.now,
    tabs: {
      sellerCentreTabs: async () => [7],
      send: async (_tab: number, message: unknown) => {
        if ((message as { type?: string }).type === "sync") syncs.push(clock.now);
      },
    },
  });
  const market = new MarketScheduler({
    storage,
    version,
    now: () => clock.now,
    random: () => 0,
    tabs: tabsFor("market"),
    alarms: alarmApi,
    plan: async () => (await plan()) as MarketPlan | null,
    sink: { postMarket: async () => "posted", reportTick: async (r) => void reports.push(r) },
    otherBusy: async () => false,
  });
  const saMarket = new SaMarketScheduler({
    storage,
    version,
    now: () => clock.now,
    random: () => 0,
    tabs: tabsFor("sa_market"),
    alarms: alarmApi,
    plan,
    granted: async () => opts.granted ?? true,
    sink: { postSa: async () => undefined },
    reportTick: async (r) => void reports.push(r),
    otherBusy: () => market.isBusy(),
  });
  const saKeyword = new SaKeywordScheduler({
    storage,
    version,
    now: () => clock.now,
    random: () => 0,
    tabs: tabsFor("sa_keyword"),
    alarms: alarmApi,
    plan,
    granted: async () => opts.granted ?? true,
    sink: { postSaKeyword: async () => undefined },
    reportTick: async (r) => void reports.push(r),
    otherBusy: async () => (await market.isBusy()) || (await saMarket.isBusy()),
  });
  return { storage, clock, alarms, opened, closed, syncs, reports, calls, client, connector, market, saMarket, saKeyword };
}

type World = ReturnType<typeof world>;

// -- the sw.ts wiring, replicated (sw.ts has import-time side effects): same alarms, same lanes, same order ----------
const DAILY: DailyAlarm[] = [
  { name: "juli-daily-sync", startMinutes: 30, jitterMinutes: SYNC_START_JITTER_MINUTES, periodMinutes: SYNC_PERIOD_MINUTES },
  { name: MARKET_RUN_ALARM, startMinutes: MARKET_RUN_START_MIN_MINUTES, jitterMinutes: MARKET_RUN_START_JITTER_MINUTES, periodMinutes: READER_RUN_PERIOD_MINUTES },
  { name: SA_RUN_ALARM, startMinutes: SA_RUN_START_MIN_MINUTES, jitterMinutes: SA_RUN_START_JITTER_MINUTES, periodMinutes: READER_RUN_PERIOD_MINUTES },
  {
    name: SA_KEYWORD_RUN_ALARM,
    startMinutes: SA_KEYWORD_RUN_START_MIN_MINUTES,
    jitterMinutes: SA_KEYWORD_RUN_START_JITTER_MINUTES,
    periodMinutes: READER_RUN_PERIOD_MINUTES,
  },
];

function runtime(w: World) {
  const lanes = new LaneAlarms({ storage: w.storage, alarms: { get: (n) => w.alarms.get(n), create: (n, i) => w.alarms.create(n, i) }, now: () => w.clock.now, random: () => 0.5 });
  const syncWork = async () => void (await w.connector.dailySync());
  const catchUp: CatchUpLane[] = [
    { name: "daily_sync", due: () => w.connector.syncDue(), run: syncWork },
    { name: "market", due: () => w.market.due(), run: () => w.market.tick() },
    { name: "sa_market", due: () => w.saMarket.due(), run: () => w.saMarket.tick() },
    { name: "sa_keyword", due: () => w.saKeyword.due(), run: () => w.saKeyword.tick() },
  ];
  const heal = async () => {
    await w.market.heal();
    await w.saMarket.heal();
    await w.saKeyword.heal();
  };
  const boot = async () => {
    for (const a of DAILY) await lanes.ensure(a);
    await heal();
    await lanes.catchUp(catchUp);
  };
  const onAlarm = async (name: string) => {
    if (name === "juli-daily-sync") await syncWork();
    if (name === MARKET_RUN_ALARM || name === MARKET_WATCHDOG_ALARM) await w.market.tick();
    if (name === SA_RUN_ALARM || name === SA_WATCHDOG_ALARM) await w.saMarket.tick();
    if (name === SA_KEYWORD_RUN_ALARM || name === SA_KEYWORD_WATCHDOG_ALARM) await w.saKeyword.tick();
  };
  return { lanes, boot, heal, onAlarm };
}

/** One Chrome session: an update clears every alarm, the worker boots, then minute by minute (3-min heartbeat). */
async function session(w: World, rt: ReturnType<typeof runtime>, start: number, minutes: number): Promise<void> {
  w.clock.now = start;
  w.alarms.clearAll();
  await rt.boot();
  for (let m = 1; m <= minutes; m++) {
    w.clock.now = start + m * 60_000;
    for (const name of w.alarms.fire()) await rt.onAlarm(name);
    if (m % 3 === 0) await rt.boot(); // the fill poll: ensure, heal, catch up
  }
}

const vnDay = (ms: number) => gmt7Date(Math.floor(ms / 1000));

describe("(i) catch-up: an alarm-driven lane runs without a manual sync", () => {
  it("2 h sessions from 09:00 GMT+7, alarms cleared at every start, 30 days: every lane runs every day", async () => {
    const w = world();
    const rt = runtime(w);
    const first = Date.UTC(2026, 11, 1, 2, 0, 0); // 2026-12-01 09:00 GMT+7
    for (let d = 0; d < 30; d++) await session(w, rt, first + d * DAY, 120);
    const days = Array.from({ length: 30 }, (_, d) => vnDay(first + d * DAY));
    const ranOn = (lane: string) => new Set(w.opened.filter((o) => o.lane === lane).map((o) => vnDay(o.at)));
    for (const lane of ["market", "sa_market", "sa_keyword"]) expect([lane, days.filter((d) => !ranOn(lane).has(d))]).toEqual([lane, []]);
    const synced = new Set(w.syncs.map(vnDay));
    expect(days.filter((d) => !synced.has(d))).toEqual([]);
    // never more than one market run a day
    for (const d of days) expect(w.opened.filter((o) => o.lane === "market" && vnDay(o.at) === d).length).toBeLessThanOrEqual(MARKET_DAILY_CAP);
  });

  it("a session that starts before the market window (07:00) runs market once 08:00 GMT+7 has passed", async () => {
    const w = world();
    const rt = runtime(w);
    const start = Date.UTC(2026, 11, 28, 0, 0, 0); // 07:00 GMT+7
    await session(w, rt, start, 120);
    const market = w.opened.filter((o) => o.lane === "market");
    expect(market.length).toBeGreaterThan(0);
    expect(market[0]!.at).toBeGreaterThanOrEqual(Date.UTC(2026, 11, 28, 1, 0, 0));
  });

  it("an alarm an update cleared is re-created at the REMAINING delay to its stored time, not a fresh random one", async () => {
    const w = world();
    let r = 0.25;
    const lanes = new LaneAlarms({ storage: w.storage, alarms: w.alarms, now: () => w.clock.now, random: () => r });
    const spec = DAILY[1]!;
    const first = await lanes.ensure(spec);
    expect(first).toBe(NOW + (MARKET_RUN_START_MIN_MINUTES + Math.floor(0.25 * MARKET_RUN_START_JITTER_MINUTES)) * 60_000);
    w.alarms.clearAll(); // the update
    w.clock.now = NOW + HOUR;
    r = 0.99;
    expect(await lanes.ensure(spec)).toBe(first);
    expect((await w.alarms.get(spec.name))?.scheduledTime).toBe(first);
    // missed while Chrome was closed: rolled forward by whole periods (same minute of the day)
    w.alarms.clearAll();
    w.clock.now = first + 2 * DAY + 5 * 60_000;
    expect(await lanes.ensure(spec)).toBe(first + 3 * DAY);
    // an existing alarm is kept and its time stored
    await w.alarms.create(spec.name, { when: NOW + 7 * DAY });
    expect(await lanes.ensure(spec)).toBe(NOW + 7 * DAY);
    expect((w.storage.data[LANE_ALARMS_KEY] as Record<string, number>)[spec.name]).toBe(NOW + 7 * DAY);
  });

  it("a lane that is not due is not run by the catch-up", async () => {
    const lanes = new LaneAlarms({ storage: new MemoryStorage(), alarms: new FakeAlarms({ now: NOW }), now: () => NOW });
    const ran: string[] = [];
    const lane = (name: string, due: boolean): CatchUpLane => ({ name, due: async () => due, run: async () => void ran.push(name) });
    expect(await lanes.catchUp([lane("a", false), lane("b", true)])).toEqual(["b"]);
    expect(ran).toEqual(["b"]);
  });
});

describe("(ii) a blocked or disabled lane reports a tick, once per VN day per lane", () => {
  const blocked = (reason: string) => ({ at: new Date(NOW).toISOString(), reason, until: NOW + READER_BLOCK_CAPTCHA_MS });

  it("market blocked: one skip tick a day with the reason, never a run; again on the next VN day", async () => {
    const w = world();
    w.storage.data.market = { lastRead: {}, blocked: blocked("captcha") };
    expect(await w.market.due()).toBe(true); // a block not told today is worth a tick
    for (let i = 0; i < 3; i++) expect(await w.market.tick()).toBe("blocked");
    expect(await w.market.due()).toBe(false);
    expect(w.reports).toEqual([
      expect.objectContaining({ kind: "skip", trigger: "market", result: "blocked:captcha", day: TODAY, outcomes: { market_search: expect.stringMatching(/^skip:blocked:market_captcha\|until=/) } }),
    ]);
    w.clock.now += DAY;
    await w.market.tick();
    await w.market.tick();
    expect(w.reports.map((r) => r.day)).toEqual([TODAY, "2026-12-29"]);
  });

  it("market disabled: one skip tick 'disabled' a day", async () => {
    const w = world({ plan: () => ({ ...PLAN, enabled: false }) });
    expect(await w.market.tick()).toBe("disabled");
    expect(await w.market.tick()).toBe("done_today");
    w.clock.now += DAY;
    expect(await w.market.tick()).toBe("disabled");
    expect(w.reports.map((r) => [r.kind, r.trigger, r.result, r.day])).toEqual([
      ["skip", "market", "disabled", TODAY],
      ["skip", "market", "disabled", "2026-12-29"],
    ]);
  });

  it("sa-market and sa-keyword: blocked and disabled each told once a day", async () => {
    for (const lane of ["saMarket", "saKeyword"] as const) {
      const w = world();
      const sched = lane === "saMarket" ? w.saMarket : w.saKeyword;
      const trigger = lane === "saMarket" ? "sa_market" : "sa_keyword";
      w.storage.data[lane] = { lastRead: {}, blocked: blocked("login") };
      expect(await sched.due()).toBe(true);
      for (let i = 0; i < 3; i++) expect(await sched.tick()).toBe("blocked");
      expect(await sched.due()).toBe(false);
      expect(w.reports).toEqual([expect.objectContaining({ kind: "skip", trigger, result: "blocked:login", day: TODAY })]);

      const off = world({ plan: () => ({ ...PLAN, sa_enabled: false, sa_keyword_enabled: false }) });
      const offSched = lane === "saMarket" ? off.saMarket : off.saKeyword;
      expect(await offSched.tick()).toBe("disabled");
      await offSched.tick();
      expect(off.reports).toEqual([expect.objectContaining({ kind: "skip", trigger, result: "disabled", day: TODAY })]);
    }
  });
});

describe("(iv) market under the readers' rules, its own daily cap", () => {
  it("only the computer that holds the shop's reads: a lease skip or a standby role opens nothing", async () => {
    const leased = world();
    leased.storage.data.readers = { lease: { day: TODAY, skip: true } };
    expect(await leased.market.tick()).toBe("skip_reads");
    expect(await leased.market.due()).toBe(false);
    const standby = world();
    standby.storage.data.readers = { role: { day: TODAY, role: "standby" } };
    expect(await standby.market.tick()).toBe("standby");
    for (const w of [leased, standby]) {
      expect(w.opened).toEqual([]);
      expect(w.calls.plan).toBe(0);
    }
    const lapsed = world();
    lapsed.storage.data.readers = { lease: { day: TODAY, skip: true, until: NOW - 1 } };
    expect(await lapsed.market.tick()).toBe("opened");
  });

  it("a start window: nothing before 08:00 GMT+7", async () => {
    const w = world();
    w.clock.now = Date.UTC(2026, 11, 28, 0, 30, 0); // 07:30 GMT+7
    expect(await w.market.tick()).toBe("too_early");
    expect(await w.market.due()).toBe(false);
    w.clock.now = Date.UTC(2026, 11, 28, 1, 0, 0); // 08:00
    expect(await w.market.tick()).toBe("opened");
  });

  it("stop for the day after a CAPTCHA: even with the block gone, no second run that VN day", async () => {
    const w = world();
    w.storage.data.market = { lastRead: {}, lastRun: { day: TODAY, at: new Date(NOW).toISOString(), outcomes: {}, blocked: "captcha" } };
    expect(await w.market.tick()).toBe("stopped_today");
    expect(w.opened).toEqual([]);
    w.clock.now += DAY;
    expect(await w.market.tick()).toBe("opened");
  });

  it(`at most MARKET_DAILY_CAP (${MARKET_DAILY_CAP}) search tabs a VN day across runs; nothing charged to the Seller Centre budget`, async () => {
    const many = Array.from({ length: 20 }, (_, i) => `kw ${i}`);
    const w = world({ plan: () => ({ ...PLAN, products: many.map((k, i) => ({ item_id: String(i), keywords: [k] })), due_keywords: many }) });
    expect(await w.market.tick()).toBe("opened");
    for (let i = 0; i < 2; i++) {
      await w.market.onTabRemoved(w.opened.at(-1)!.id); // the tab closed: next keyword after the gap
      w.clock.now += GAP;
      await w.market.tick();
    }
    expect(w.opened).toHaveLength(3);
    // a login wall on the third tab; "Đồng bộ" lifts a login block and the day's run may start again
    await w.market.onTabReady(w.opened.at(-1)!.id, "https://shopee.vn/buyer/login");
    await w.market.clearBlock();
    expect(await w.market.tick()).toBe("opened");
    const state = await loadState(w.storage);
    expect(state.market?.run?.keywords).toHaveLength(MARKET_DAILY_CAP - 3);
    expect(state.market?.tabs).toEqual({ day: TODAY, count: 4 });
    expect(state.budget).toBeUndefined();
  });

  it("the cap reached: no run that day, due() false", async () => {
    const w = world();
    w.storage.data.market = { lastRead: {}, tabs: { day: TODAY, count: MARKET_DAILY_CAP } };
    expect(await w.market.tick()).toBe("cap_reached");
    expect(await w.market.due()).toBe(false);
    w.clock.now += DAY;
    expect(await w.market.tick()).toBe("opened");
  });
});

describe("item 5: a manual sync does not lift a CAPTCHA block of the market lanes", () => {
  const block = (reason: string) => ({ at: new Date(NOW).toISOString(), reason, until: NOW + READER_BLOCK_CAPTCHA_MS });
  const lastRun = { day: TODAY, at: new Date(NOW).toISOString(), outcomes: {}, blocked: "login" };

  it("market, sa-market and sa-keyword keep a CAPTCHA until its time; a login block is lifted", async () => {
    for (const key of ["market", "saMarket", "saKeyword"] as const) {
      const w = world();
      const lane = key === "market" ? w.market : key === "saMarket" ? w.saMarket : w.saKeyword;
      w.storage.data[key] = { lastRead: {}, lastRunDay: TODAY, blocked: block("captcha") };
      await lane.clearBlock();
      expect([key, (w.storage.data[key] as { blocked?: { reason: string } }).blocked?.reason]).toEqual([key, "captcha"]);
      expect(await lane.tick()).toBe("blocked");
      expect(w.opened).toEqual([]);

      w.storage.data[key] = { lastRead: {}, lastRunDay: TODAY, lastRun, blocked: block("login") };
      await lane.clearBlock();
      expect([key, (w.storage.data[key] as { blocked?: unknown }).blocked]).toEqual([key, undefined]);
    }
  });
});

describe("item 6: keyword order and old local reads", () => {
  const plan: MarketPlan = {
    enabled: true,
    max_per_product: 3,
    products: [{ item_id: "1", keywords: ["kw a", "kw b", "kw c"] }, { item_id: "2", keywords: ["kw d"] }],
  };

  it("follows the server's due_keywords order when the plan has it (never collected first, oldest next)", () => {
    expect(pickKeywords({ ...plan, due_keywords: ["kw d", "kw c", "kw a"] }, {}, TODAY)).toEqual(["kw d", "kw c", "kw a"]);
    // a due keyword that is not one of the products' first keywords is still never read
    expect(pickKeywords({ ...plan, due_keywords: ["kw z", "kw b"] }, {}, TODAY)).toEqual(["kw b"]);
    // no due list: plan order, as before
    expect(pickKeywords(plan, {}, TODAY)).toEqual(["kw a", "kw b", "kw c", "kw d"]);
  });

  it("last_collected is a floor: a keyword the server collected less than due_after_days ago is never picked", () => {
    const p = { ...plan, due_keywords: ["kw a", "kw b"], due_after_days: 6, last_collected: { "kw a": "2026-12-25", "kw b": "2026-12-20" } };
    expect(pickKeywords(p, {}, TODAY)).toEqual(["kw b"]);
  });

  it("a local read made by a Connector below 0.3.56 holds nothing back; one made by 0.3.56 does", async () => {
    const old = world({ plan: () => ({ ...PLAN, due_keywords: ["kw a"] }) });
    old.storage.data.market = { lastRead: { "kw a": "2026-12-25" } };
    expect(await old.market.tick()).toBe("opened");
    expect(old.opened.map((o) => o.url)).toEqual(["https://shopee.vn/search?keyword=kw%20a"]);

    const older = world({ plan: () => ({ ...PLAN, due_keywords: ["kw a"] }) });
    older.storage.data.market = { lastRead: { "kw a": "2026-12-25" }, lastReadBy: { "kw a": "0.3.55" } };
    expect(await older.market.tick()).toBe("opened");

    const fresh = world({ plan: () => ({ ...PLAN, due_keywords: ["kw a"] }) });
    fresh.storage.data.market = { lastRead: { "kw a": "2026-12-25" }, lastReadBy: { "kw a": "0.3.56" } };
    expect(await fresh.market.tick()).toBe("nothing_to_do");
  });

  it("a read records the version that made it", async () => {
    const w = world({ plan: () => ({ ...PLAN, due_keywords: ["kw a"] }) });
    await w.market.tick();
    await w.market.onResult(w.opened[0]!.id, { keyword: "kw a", status: 200, body: { error: null, items: [] }, capturedAt: NOW });
    const sched = (await loadState(w.storage)).market;
    expect(sched?.lastRead).toEqual({ "kw a": TODAY });
    expect(sched?.lastReadBy).toEqual({ "kw a": "0.3.56" });
  });
});

describe("item 7: an update mid-run (GAP-update-loses-run-watchdog)", () => {
  it("market: heal restores the watchdog; the run then ends on its own, busy clears well before 3 h", async () => {
    const w = world();
    expect(await w.market.tick()).toBe("opened");
    expect(await w.market.isBusy()).toBe(true);
    w.alarms.clearAll(); // the update
    w.clock.now += 60_000;
    expect(await w.market.heal()).toBe("watchdog_restored");
    expect(await w.alarms.get(MARKET_WATCHDOG_ALARM)).toBeDefined();
    expect(await w.market.heal()).toBe("running");
    const rt = runtime(w);
    const start = w.clock.now;
    while ((await w.market.isBusy()) && w.clock.now - start < 3 * HOUR) {
      w.clock.now += 60_000;
      for (const name of w.alarms.fire()) await rt.onAlarm(name);
    }
    expect(await w.market.isBusy()).toBe(false);
    expect(w.clock.now - start).toBeLessThan(30 * 60_000);
    expect(await w.alarms.get(MARKET_WATCHDOG_ALARM)).toBeUndefined();
  });

  it("market: a run past 3 h is finished as expired by heal (busy clears, the run is reported)", async () => {
    const w = world();
    await w.market.tick();
    w.alarms.clearAll();
    w.clock.now += 3 * HOUR;
    expect(await w.market.heal()).toBe("expired:expired");
    expect(await w.market.isBusy()).toBe(false);
    expect(w.reports.at(-1)).toMatchObject({ kind: "run", trigger: "market" });
  });

  it("sa-market and sa-keyword: heal restores the watchdog or expires the run", async () => {
    for (const [lane, watch] of [["saMarket", SA_WATCHDOG_ALARM], ["saKeyword", SA_KEYWORD_WATCHDOG_ALARM]] as const) {
      const w = world();
      const sched = lane === "saMarket" ? w.saMarket : w.saKeyword;
      expect(await sched.tick()).toBe("opened");
      w.alarms.clearAll();
      expect(await sched.heal()).toBe("watchdog_restored");
      expect([lane, await w.alarms.get(watch)]).toEqual([lane, expect.anything()]);
      w.clock.now += 3 * HOUR;
      expect(await sched.heal()).toMatch(/^expired:/);
      expect(await sched.isBusy()).toBe(false);
    }
  });

  it("no run: heal is idle and creates nothing", async () => {
    const w = world();
    for (const lane of [w.market, w.saMarket, w.saKeyword]) expect(await lane.heal()).toBe("idle");
    expect(w.alarms.map.size).toBe(0);
  });
});

describe("7b: the server could not read last_collected", () => {
  it("reports server_due_error, does not close the day, and asks again on a later tick", async () => {
    const w = world({ plan: () => ({ ...PLAN, due_keywords: [], last_collected: {}, last_collected_error: "OperationalError" }) });
    expect(await w.market.tick()).toBe("server_due_error");
    const sched = (await loadState(w.storage)).market;
    expect(sched?.lastRunDay).toBeUndefined();
    expect(w.reports).toEqual([
      expect.objectContaining({ kind: "skip", trigger: "market", result: "server_due_error", outcomes: { market_search: "skip:server_due_error|error=OperationalError" } }),
    ]);
    expect(await w.market.due()).toBe(false); // not every heartbeat: after MARKET_RETRY_MINUTES
    w.clock.now += 31 * 60_000;
    expect(await w.market.due()).toBe(true);
    expect(await w.market.tick()).toBe("server_due_error");
    expect(w.calls.plan).toBe(2);
    expect(w.reports).toHaveLength(1); // told once that day
  });
});

describe("item 8: no market run on the first tick after pairing", () => {
  it("a pairing (fresh storage) closes the market day on the first tick; the next VN day runs", async () => {
    const w = world();
    delete w.storage.data.token;
    await w.connector.pair("ABCD-1234");
    expect(await w.market.due()).toBe(true);
    expect(await w.market.tick()).toBe("fresh_pairing");
    expect(w.opened).toEqual([]);
    expect(w.calls.plan).toBe(0);
    expect(await w.market.tick()).toBe("done_today");
    w.clock.now += DAY;
    expect(await w.market.tick()).toBe("opened");
  });

  it("re-pairing keeps the market's own history (lastRead) and still skips the first tick", async () => {
    const w = world();
    w.storage.data.market = { lastRead: { "kw a": "2026-12-20" }, lastReadBy: { "kw a": "0.3.56" } };
    await w.connector.pair("ABCD-1234");
    expect(await w.market.tick()).toBe("fresh_pairing");
    expect((await loadState(w.storage)).market?.lastRead).toEqual({ "kw a": "2026-12-20" });
  });
});
