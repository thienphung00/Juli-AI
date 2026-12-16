// R0.N5: the settling datasets (shop_overview, ads_campaign_daily, voucher_daily) are served before the others
// when the catch-up budget is limited. Made-up days only.
import { describe, expect, it } from "vitest";
import { planCatchupTurns, SETTLING_DATASETS } from "../src/platforms/shopee/background/catchup";
import type { ReaderId } from "../src/platforms/shopee/config";

const days = (from: number, n: number, month = "12") => Array.from({ length: n }, (_, i) => `2026-${month}-${String(from + i).padStart(2, "0")}`);
const readers: ReaderId[] = ["item_lists", "shop_totals", "ads"];

describe("R0.N5 settling datasets first", () => {
  it("names the backend's settling datasets", () => {
    expect([...SETTLING_DATASETS].sort()).toEqual(["ads_campaign_daily", "shop_overview", "voucher_daily"]);
  });

  it("30 item_lists holes + 7 shop_totals holes, a budget for one turn: all 7 shop_totals days are read first", () => {
    const holes = { item_performance: days(1, 30, "11"), shop_overview: days(7, 7) };
    // one page load + 7 shop_totals days (1 request each); an item_lists turn (60) would not leave room for both
    const room = 10 + 7;
    const jobs = planCatchupTurns({ holes, readers, room, urgentBy: "2026-12-22" });
    expect(jobs).toEqual([{ reader: "shop_totals", days: days(7, 7) }]);
  });

  it("with room for everything the item_lists days are planned too, once each", () => {
    const holes = { item_performance: days(1, 12, "11"), shop_overview: days(7, 3) };
    const jobs = planCatchupTurns({ holes, readers, room: 10_000 });
    // room for every hole: the 0.3.42 order (oldest expiry first) holds, nothing is reordered
    expect(jobs[0]?.reader).toBe("item_lists");
    expect(jobs.find((j) => j.reader === "shop_totals")?.days).toEqual(days(7, 3));
    const all = jobs.filter((j) => j.reader === "item_lists").flatMap((j) => j.days);
    expect(all).toEqual(days(1, 12, "11"));
  });

  it("oldest hole first within the settling datasets; ads_campaign_daily counts too", () => {
    const holes = { shop_overview: ["2026-12-09", "2026-12-07"], ads_campaign_daily: ["2026-12-08"], item_performance: ["2026-11-20"] };
    const jobs = planCatchupTurns({ holes, readers, room: 10 + 1 + 7, measured: { shop_totals: 1, ads: 7, item_lists: 10 } });
    expect(jobs.map((j) => j.reader)).not.toContain("item_lists");
    expect(jobs.find((j) => j.reader === "shop_totals")?.days).toEqual(["2026-12-07", "2026-12-09"]);
  });

  it("without a settling hole the 0.3.42 order is unchanged (oldest expiry first)", () => {
    const holes = { item_performance: ["2026-11-20"], affiliate_shop_period: ["2026-11-25"] };
    const jobs = planCatchupTurns({ holes, readers: ["item_lists", "affiliate_dashboard"], room: 10_000 });
    expect(jobs.map((j) => j.reader)).toEqual(["item_lists", "affiliate_dashboard"]);
  });
});
