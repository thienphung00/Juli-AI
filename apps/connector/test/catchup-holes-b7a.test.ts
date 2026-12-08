// Batch 7 A2: no hole left unread before it expires. Made-up days only.
import { describe, expect, it } from "vitest";
import { CATCHUP_URGENT_DAYS, catchupPlans, expiryOf, planCatchupTurns } from "../src/platforms/shopee/background/catchup";
import type { ReadDays } from "../src/platforms/shopee/background/catchup";
import { ReaderScheduler } from "../src/platforms/shopee/background/scheduler";
import type { ReaderId } from "../src/platforms/shopee/config";

const TODAY = "2026-12-08";
const days = (from: number, n: number, month = "10") => Array.from({ length: n }, (_, i) => `2026-${month}-${String(from + i).padStart(2, "0")}`);

describe("A2: days about to expire are planned before any other day", () => {
  // traffic: 30-day days 11-09..11-12 expire 12-10..12-13 (urgent); affiliate: 60-day days expire in weeks
  const holes = { shop_traffic: days(9, 4, "11"), affiliate_shop_period: days(20, 6) };
  const windows = { affiliate_shop_period: 60 };
  const readers: ReaderId[] = ["traffic", "affiliate_dashboard"];
  const urgentBy = "2026-12-15";

  it("the urgent days fit the room first; a reader with weeks left waits", () => {
    // room for two traffic jobs of 2 days only (cap 60 / cost 25 = 2 days a job)
    const room = 2 * (10 + 2 * 25);
    const without = planCatchupTurns({ holes, windows, readers, room, measured: { traffic: 25, affiliate_dashboard: 3 } });
    const urgent = without.filter((j) => j.reader === "traffic").flatMap((j) => j.days);
    expect(urgent.length).toBeLessThan(4); // today's round robin leaves an urgent day out
    const jobs = planCatchupTurns({ holes, windows, readers, room, measured: { traffic: 25, affiliate_dashboard: 3 }, urgentBy });
    expect(jobs.map((j) => j.reader)).toEqual(["traffic", "traffic"]);
    expect(jobs.flatMap((j) => j.days)).toEqual(days(9, 4, "11"));
  });

  it("with room left, the other days follow in the usual round robin and nothing is planned twice", () => {
    const jobs = planCatchupTurns({ holes, windows, readers, room: 10_000, measured: { traffic: 25, affiliate_dashboard: 3 }, urgentBy });
    expect(jobs.slice(0, 2).map((j) => j.reader)).toEqual(["traffic", "traffic"]);
    const aff = jobs.filter((j) => j.reader === "affiliate_dashboard");
    expect(aff.flatMap((j) => j.days)).toEqual(days(20, 6));
    expect(aff.every((j) => j.days.length <= 3)).toBe(true); // the affiliate cap still holds
  });

  it("an urgent affiliate day goes before a non-urgent traffic day", () => {
    const aff = ["2026-10-08"]; // 60-day window: expires 12-08 + 1
    expect(expiryOf(aff[0]!, 60) <= urgentBy).toBe(true);
    const jobs = planCatchupTurns({ holes: { shop_traffic: days(25, 2, "11"), affiliate_shop_period: aff }, windows, readers, room: 10 + 3, measured: { traffic: 1, affiliate_dashboard: 3 }, urgentBy });
    expect(jobs).toEqual([{ reader: "affiliate_dashboard", days: aff }]);
  });

  it("the urgent horizon is the alert's 7 days", () => {
    expect(CATCHUP_URGENT_DAYS).toBe(7);
    expect(TODAY < urgentBy).toBe(true);
  });
});

describe("A2: a backfill dataset no catch-up reader will read reopens in the per-day backfill", () => {
  it("planned only when its reader is planned and the dataset is not held or stopped", () => {
    expect(catchupPlans("item_by_source", ["item_lists"], new Set())).toBe(true);
    expect(catchupPlans("item_by_source", ["traffic"], new Set())).toBe(false); // reader inactive / stopped
    expect(catchupPlans("item_by_source", ["item_lists"], new Set(["item_by_source"]))).toBe(false); // dataset stopped
    expect(catchupPlans("not_a_dataset", ["item_lists"], new Set())).toBe(false);
  });
});

describe("A2: the scheduler reopens what the catch-up lane will not read", () => {
  const T0 = Date.UTC(2026, 10, 3, 3, 0, 0);
  const TOKEN = { token: "jci_x", token_id: "t1", shop_id: "5b0c1d2e-3f40-4a51-8b62-7c83d94e0a15", platform: "shopee", expires_at: "2027-01-10T00:00:00Z", rotate_after: "2026-12-01T00:00:00Z" };
  const answer: ReadDays = { asOf: "2026-11-03", datasets: { item_by_source: ["2026-10-20"] }, contract: 2, alreadyFresh: [], role: "primary" };

  async function queuedFor(stopped: Record<string, unknown>) {
    const data: Record<string, unknown> = { token: TOKEN, stopped };
    const storage = {
      async get(keys?: string | string[] | null) {
        const list = keys == null ? Object.keys(data) : Array.isArray(keys) ? keys : [keys];
        return Object.fromEntries(list.filter((k) => data[k] != null).map((k) => [k, data[k]]));
      },
      async set(items: Record<string, unknown>) {
        Object.assign(data, JSON.parse(JSON.stringify(items)));
      },
    };
    const queued: Record<string, string[]>[] = [];
    let id = 100;
    const scheduler = new ReaderScheduler({
      storage,
      tabs: { open: async () => id++, close: async () => {}, send: async () => {}, inspect: async () => ({ open: true }) },
      alarms: { create: async () => {}, clear: async () => true },
      readers: ["item_lists", "traffic"],
      stockRun: false,
      origin: "https://banhang.shopee.vn",
      version: "0.3.38",
      now: () => T0,
      random: () => 0.5,
      backfillBusy: async () => false,
      sink: {
        async reportBlock() {},
        async reportTick() {},
        async readDays() {
          return answer;
        },
        async queueBackfillHoles(datasets) {
          queued.push(datasets);
        },
        async postReader(job) {
          return { [job.id]: "posted" };
        },
      },
    });
    await scheduler.tick();
    return queued.flatMap((q) => Object.keys(q));
  }

  it("a planned item_lists reader reads the hole: no reopen", async () => {
    expect(await queuedFor({})).toEqual([]);
  });

  it("item_by_source stopped for this version: its hole reopens in the per-day backfill", async () => {
    const stop = { version: "0.3.38", at: "2026-11-02T00:00:00Z", unexpected: [], missing: ["x"] };
    expect(await queuedFor({ item_by_source: stop, item_performance: stop })).toEqual(["item_by_source"]);
  });
});
