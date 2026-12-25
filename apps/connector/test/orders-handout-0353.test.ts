// Connector 0.3.53 (batch-1222-w4-sca-2 t2): the orders job and the server's order day handouts.
//  - D624: the orders job never widened its read to the server's `order_lines_backfill` handout. Reproduced from
//    the real read_days answer shape (server 11-24..12-12, the tip's state on 12-24) through parseReadDays and
//    planJobs to the job's `sinceDay` and the budget it runs with.
//  - D617: `order_lines_oneshot` days (`{"missing": [...]}`, Connector >= 0.3.53 only) are read once even when older
//    than 30 days, capped at 90; parseReadDays must not drop them by the window floor.
// Every value is synthetic.
import { describe, expect, it } from "vitest";
import {
  AFFILIATE_READER_IDS,
  FRESH_LANE_AFFILIATE_CAP,
  FRESH_LANE_CAPS,
  ORDER_BACKFILL_DAY_COST,
  ORDER_LINES_ONESHOT,
  ORDER_ONESHOT_MAX_DAYS,
  type ReaderId,
} from "../src/platforms/shopee/config";
import { parseReadDays } from "../src/platforms/shopee/background/catchup";
import { jobBudgetOf, orderBackfillSinceDay, ordersSinceDay, freshCap, passJobs, planJobs, ReaderScheduler, widenedOrdersCap, widenedOrdersGrant } from "../src/platforms/shopee/background/scheduler";
import { backfillRequestsLeft, readerRequestsLeft } from "../src/platforms/shopee/background/state";

const TODAY = "2026-12-24";
const NOW = Date.UTC(2026, 11, 24, 0, 40, 0); // 07:40 GMT+7, the main pass

function daysFrom(first: string, last: string): string[] {
  const out: string[] = [];
  for (const d = new Date(`${first}T00:00:00Z`); d.toISOString().slice(0, 10) <= last; d.setUTCDate(d.getUTCDate() + 1)) {
    out.push(d.toISOString().slice(0, 10));
  }
  return out;
}

/**
 * GET /v1/connector/shopee/read-days as services/ingest/read_days.py builds it for a v2 Connector: `window_days`,
 * `contract`, `windows` (the 60-day datasets), `datasets` with the `order_lines_backfill` handout, `already_fresh`
 * (yesterday's orders already held: the daily orders read of 12-23 posted them) and `freshness`.
 */
function realAnswer(extra: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    as_of: TODAY,
    window_days: 60,
    contract: 2,
    windows: { ads_campaign_daily: 60, affiliate_shop_period: 60, item_by_source: 60, item_traffic_sources: 60 },
    datasets: {
      order_lines_backfill: { missing: daysFrom("2026-11-24", "2026-12-12") },
      shop_traffic: { missing: ["2026-12-20"] },
    },
    already_fresh: ["order_income", "order_lines", "shop_overview", "traffic_overview"],
    freshness: {
      order_lines: { last_day: "2026-12-23", complete: true, gaps: [], unavailable: {}, reread_days: [] },
    },
    ...extra,
  };
}

/** The scheduler's plan for the orders reader from a parsed answer, as ReaderScheduler.start passes it (v2). */
function ordersJob(answer: Record<string, unknown>, holeRoom: number) {
  const parsed = parseReadDays(answer, TODAY);
  if (!parsed) throw new Error("answer did not parse");
  return planJobs({
    shopId: "s1",
    nowMs: NOW,
    stopped: new Set(),
    adsDone: [],
    readers: ["orders"],
    ordersCoveredDay: "2026-12-23",
    holes: parsed.datasets,
    holeRoom,
    v2: true,
    alreadyFresh: new Set(parsed.alreadyFresh ?? []),
    readToday: {},
    haveItemIds: true,
  }).find((job) => job.id === "orders");
}

/** What the planned job may spend, as ReaderScheduler.jobRoom grants it (a fresh-lane job counts against its cap). */
function grantedBudget(job: { lane?: "fresh" | "catchup" | "history" | "second" | "stock" } | undefined, dayLeft: number): number {
  return jobBudgetOf({ dayLeft, lane: job?.lane ?? "fresh", id: "orders", spent: () => 0, secondHold: false });
}

describe("D624: the orders job widens to the order_lines_backfill handout", () => {
  const fullRoom = backfillRequestsLeft({ budget: { day: TODAY, used: 0 } }, TODAY); // 800 - 250 = 550

  it("reproduces the bug from the real answer: the job is planned, back to the oldest handed-out day within 30", () => {
    const job = ordersJob(realAnswer(), fullRoom);
    // before 0.3.53: undefined (order_lines in already_fresh skipped the orders page, so the handout was never read)
    expect(job?.sinceDay).toBe("2026-11-24");
    expect(job?.orderBackfill).toBe(true);
  });

  it("the widened job runs on the backfill's room, not on the orders fresh cap (40 requests, about 10 days)", () => {
    const job = ordersJob(realAnswer(), fullRoom);
    const days = Math.round((Date.parse(`${TODAY}T00:00:00Z`) - Date.parse(`${job?.sinceDay}T00:00:00Z`)) / 86_400_000);
    expect(grantedBudget(job, fullRoom)).toBeGreaterThanOrEqual(days * ORDER_BACKFILL_DAY_COST);
    expect(grantedBudget(job, fullRoom)).toBeGreaterThan(FRESH_LANE_CAPS.orders ?? 0);
  });

  it("no handout or no room: yesterday's orders already held still skip the page; the usual read is unchanged", () => {
    const none = realAnswer({ datasets: { shop_traffic: { missing: ["2026-12-20"] } } });
    expect(ordersJob(none, fullRoom)).toBeUndefined();
    expect(ordersJob(realAnswer(), 0)).toBeUndefined();
    const notFresh = realAnswer({ datasets: {}, already_fresh: [] });
    expect(ordersJob(notFresh, fullRoom)).toEqual({ id: "orders", sinceDay: ordersSinceDay(TODAY, "2026-12-23") });
  });

  it("less room reads back less far (the oldest handed-out day the room affords), never past 30 days", () => {
    expect(ordersJob(realAnswer(), 300)?.sinceDay).toBe("2026-12-04"); // 20 days of room
    expect(orderBackfillSinceDay(TODAY, "2026-12-20", { order_lines_backfill: ["2026-11-01", "2026-11-30"] }, 550)).toBe("2026-11-30");
  });
});

describe("D617: order_lines_oneshot days are read once past 30 days, capped at 90", () => {
  const oneshotDay = "2026-11-08"; // 46 days before 12-24
  const answer = realAnswer({
    datasets: {
      order_lines_backfill: { missing: daysFrom("2026-11-24", "2026-12-12") },
      [ORDER_LINES_ONESHOT]: { missing: [oneshotDay, "2026-09-01"] }, // 2026-09-01 is 114 days back: refused
    },
  });

  it("parseReadDays keeps the one-shot day older than the window floor, and drops one past 90 days", () => {
    expect(ORDER_ONESHOT_MAX_DAYS).toBe(90);
    expect(parseReadDays(answer, TODAY)?.datasets[ORDER_LINES_ONESHOT]).toEqual([oneshotDay]);
    // the scheduler parses the connector's answer a second time (fetchHoles): the day survives that too
    const once = parseReadDays(answer, TODAY);
    const again = parseReadDays(
      { as_of: once?.asOf, contract: 2, datasets: Object.fromEntries(Object.entries(once?.datasets ?? {}).map(([k, v]) => [k, { missing: v }])) },
      TODAY,
    );
    expect(again?.datasets[ORDER_LINES_ONESHOT]).toEqual([oneshotDay]);
  });

  it("the orders job reads back to the one-shot day (46 days) with budget room, and widens", () => {
    const job = ordersJob(answer, backfillRequestsLeft({ budget: { day: TODAY, used: 0 } }, TODAY));
    expect(job).toMatchObject({ id: "orders", sinceDay: oneshotDay, orderBackfill: true });
  });

  it("other datasets keep their window floor: a 46-day-old day of a 30-day dataset is still dropped", () => {
    const parsed = parseReadDays(realAnswer({ datasets: { shop_traffic: { missing: [oneshotDay, "2026-12-20"] } } }), TODAY);
    expect(parsed?.datasets.shop_traffic).toEqual(["2026-12-20"]);
  });

  it("no room at all: the one-shot day waits (never read on a spent budget)", () => {
    expect(ordersJob(answer, 0)).toBeUndefined();
  });
});

// -- verify round 3 (F3, F4) ---------------------------------------------------------------------------------
describe("F3: the widened orders job leaves today's other fresh readers their caps", () => {
  const fullRoom = backfillRequestsLeft({ budget: { day: TODAY, used: 0 } }, TODAY); // 800 - 250 = 550

  it("the widened job's spend is capped at the room it was planned with (a cost a day back to its sinceDay)", () => {
    const job = ordersJob(realAnswer(), fullRoom);
    expect(job).toMatchObject({ orderBackfill: true, lane: "catchup", sinceDay: "2026-11-24" });
    // 30 days back from 12-24, ORDER_BACKFILL_DAY_COST a day, within the backfill's 550
    expect(widenedOrdersCap(job!, TODAY, fullRoom)).toBe(30 * ORDER_BACKFILL_DAY_COST);
    expect(widenedOrdersCap(job!, TODAY, 100)).toBe(100); // never more than the backfill's room left now
    expect(widenedOrdersCap({ id: "orders", sinceDay: "2026-12-20" }, TODAY, fullRoom)).toBeUndefined(); // the usual job
  });

  it("a main pass: the widened job spends its whole grant first, every fresh reader after it still gets its cap", () => {
    const job = ordersJob(realAnswer(), fullRoom)!;
    const state = { budget: { day: TODAY, used: 0 } };
    const later = Object.entries(FRESH_LANE_CAPS).filter(([id]) => id !== "orders") as [ReaderId, number][];
    const dayLeft = readerRequestsLeft(state, TODAY);
    const granted = widenedOrdersGrant({
      room: grantedBudget(job, dayLeft),
      cap: widenedOrdersCap(job, TODAY, backfillRequestsLeft(state, TODAY))!,
      dayLeft,
      laterFresh: later.reduce((sum, [, cap]) => sum + cap, 0),
      freshGrant: grantedBudget({ lane: "fresh" }, dayLeft),
    });
    expect(granted).toBeGreaterThanOrEqual(FRESH_LANE_CAPS.orders!); // yesterday's orders are still read
    expect(granted).toBeLessThanOrEqual(backfillRequestsLeft(state, TODAY)); // the 250 kept for today's readers is not touched
    state.budget.used += granted; // the worst case: it spends all of it
    for (const [id, cap] of later) {
      expect(jobBudgetOf({ dayLeft: readerRequestsLeft(state, TODAY), lane: "fresh", id, spent: () => 0, secondHold: false })).toBe(cap);
      state.budget.used += cap;
    }
  });

  it("the grant never drops below the usual orders job's, and never above its lane", () => {
    expect(widenedOrdersGrant({ room: 700, cap: 450, dayLeft: 700, laterFresh: 690, freshGrant: 40 })).toBe(40);
    expect(widenedOrdersGrant({ room: 700, cap: 450, dayLeft: 700, laterFresh: 100, freshGrant: 40 })).toBe(450);
    expect(widenedOrdersGrant({ room: 30, cap: 450, dayLeft: 700, laterFresh: 0, freshGrant: 40 })).toBe(30);
  });
});

describe("F4: a handout day is planned at most once a VN day", () => {
  const fullRoom = backfillRequestsLeft({ budget: { day: TODAY, used: 0 } }, TODAY);

  function sameDay(answer: Record<string, unknown>, ordersAgain: boolean) {
    const parsed = parseReadDays(answer, TODAY)!;
    return planJobs({
      shopId: "s1",
      nowMs: NOW,
      stopped: new Set(),
      adsDone: [],
      readers: ["orders"],
      ordersCoveredDay: "2026-12-23",
      ordersDay: TODAY, // the orders page was already read today (widened)
      ordersAgain,
      holes: parsed.datasets,
      holeRoom: fullRoom,
      v2: true,
      alreadyFresh: new Set(parsed.alreadyFresh ?? []),
      readToday: {},
      haveItemIds: true,
    }).find((job) => job.id === "orders");
  }

  it("the same day, the server not having cleared the handout: no second widened read, even on a manual Đồng bộ", () => {
    const oneshot = realAnswer({
      datasets: { order_lines_backfill: { missing: daysFrom("2026-11-24", "2026-12-12") }, [ORDER_LINES_ONESHOT]: { missing: ["2026-11-08"] } },
    });
    expect(sameDay(oneshot, false)).toBeUndefined();
    // a manual Đồng bộ: yesterday's orders already held skip the page, and nothing widens
    const manual = sameDay(oneshot, true);
    expect(manual?.orderBackfill).toBeUndefined();
    expect(manual === undefined || manual.sinceDay === ordersSinceDay(TODAY, "2026-12-23")).toBe(true);
    // the same with the handout not yet read by order_lines (not already fresh): the usual window only
    const notFresh = sameDay({ ...oneshot, already_fresh: [] }, true);
    expect(notFresh?.orderBackfill).toBeUndefined();
    expect(notFresh?.sinceDay).toBe(ordersSinceDay(TODAY, "2026-12-23"));
  });
});

// -- verify round 2 (R2-1, D687 (1)) -------------------------------------------------------------------------
describe("R2-1: the widened grant in a real main pass, every reader planned (affiliate cap counted once)", () => {
  // the verifier's probe: the real read_days shape (handout 11-24..12-12, order_lines already fresh), 07:40 GMT+7,
  // 20 requests used today, planJobs with every reader active, then the scheduler's own jobRoom
  const USED = 20;

  function mainPass() {
    const parsed = parseReadDays(realAnswer(), TODAY)!;
    const state = { budget: { day: TODAY, used: USED } };
    const planned = planJobs({
      shopId: "s1",
      nowMs: NOW,
      stopped: new Set(),
      adsDone: [],
      ordersCoveredDay: "2026-12-23",
      holes: parsed.datasets,
      holeRoom: backfillRequestsLeft(state, TODAY),
      v2: true,
      alreadyFresh: new Set(parsed.alreadyFresh ?? []),
      readToday: {},
      haveItemIds: true,
    }).filter((job) => !job.historyDays && !job.history);
    const jobs = passJobs("main", planned, [], []);
    return { state, jobs, index: jobs.findIndex((job) => job.id === "orders") };
  }

  it("the grant is what the day has left after the later fresh readers' real caps (affiliate once), within the 250 reserve", () => {
    const { state, jobs, index } = mainPass();
    const later = jobs.slice(index + 1).filter((job) => (job.lane ?? "fresh") === "fresh");
    const affiliates = later.filter((job) => (AFFILIATE_READER_IDS as readonly string[]).includes(job.id));
    expect(affiliates.length).toBeGreaterThanOrEqual(6); // the probe's 6-7 affiliate readers
    const others = later.filter((job) => !(AFFILIATE_READER_IDS as readonly string[]).includes(job.id));
    const laterCaps = others.reduce((sum, job) => sum + (FRESH_LANE_CAPS[job.id] ?? 0), 0) + FRESH_LANE_AFFILIATE_CAP;
    const dayLeft = readerRequestsLeft(state, TODAY);
    const run = { day: TODAY, jobs, index, startedAt: NOW, outcomes: {} };
    const room = (new ReaderScheduler({} as never) as unknown as { jobRoom: (...a: unknown[]) => number }).jobRoom(state, {}, run, jobs[index]);
    // 720 - 455 = 265 (the verifier's figure): above the old fresh cap (40), below the 250-reserve bound (530)
    expect(room).toBe(dayLeft - laterCaps);
    expect(room).toBeGreaterThan(FRESH_LANE_CAPS.orders!);
    expect(room).toBeLessThanOrEqual(backfillRequestsLeft(state, TODAY));
    // every later fresh reader keeps its cap: the orders job spends its whole grant, then each reads in turn
    state.budget.used += room;
    let affiliateLeft = FRESH_LANE_AFFILIATE_CAP;
    for (const job of later) {
      if (freshCap(job.id) === undefined) continue; // a reader with no fresh cap (ads_keywords) is not capped: nothing to keep
      const isAffiliate = (AFFILIATE_READER_IDS as readonly string[]).includes(job.id);
      const want = isAffiliate ? affiliateLeft : (FRESH_LANE_CAPS[job.id] ?? 0);
      const got = jobBudgetOf({ dayLeft: readerRequestsLeft(state, TODAY), lane: "fresh", id: job.id, spent: () => (isAffiliate ? FRESH_LANE_AFFILIATE_CAP - affiliateLeft : 0), secondHold: false });
      expect(got).toBe(want);
      state.budget.used += want;
      if (isAffiliate) affiliateLeft = 0; // the shared cap, spent by the first affiliate reader in the worst case
    }
  });
});
