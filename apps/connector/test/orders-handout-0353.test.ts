// Connector 0.3.53 (batch-1222-w4-sca-2 t2): the orders job and the server's order day handouts.
//  - D624: the orders job never widened its read to the server's `order_lines_backfill` handout. Reproduced from
//    the real read_days answer shape (server 11-24..12-12, the tip's state on 12-24) through parseReadDays and
//    planJobs to the job's `sinceDay` and the budget it runs with.
//  - D617: `order_lines_oneshot` days (`{"missing": [...]}`, Connector >= 0.3.53 only) are read once even when older
//    than 30 days, capped at 90; parseReadDays must not drop them by the window floor.
// Every value is synthetic.
import { describe, expect, it } from "vitest";
import { FRESH_LANE_CAPS, ORDER_BACKFILL_DAY_COST, ORDER_LINES_ONESHOT, ORDER_ONESHOT_MAX_DAYS } from "../src/platforms/shopee/config";
import { parseReadDays } from "../src/platforms/shopee/background/catchup";
import { jobBudgetOf, orderBackfillSinceDay, ordersSinceDay, planJobs } from "../src/platforms/shopee/background/scheduler";
import { backfillRequestsLeft } from "../src/platforms/shopee/background/state";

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
