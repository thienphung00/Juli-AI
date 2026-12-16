// R0.N5: every daily dataset is read again once its day has settled (A4: captured >= 24 h after the day closed, GMT+7).
// Table-driven over DAILY_DATASETS with a fake clock. Days made up.
import { describe, expect, it } from "vitest";
import { DAILY_DATASETS, earlyReadHoles, mergeEarlyHoles, noteEarlyReads, parseReadDays } from "../src/platforms/shopee/background/catchup";

const at = (day: string, hourGmt7: number) => Date.parse(`${day}T00:00:00+07:00`) + hourGmt7 * 3_600_000;
const DAY = "2026-12-10";

describe("R0.N5 a day read before it settled is read again (every daily dataset)", () => {
  it("the daily datasets include the contract's new ones and the 0.3.42 three", () => {
    for (const ds of ["shop_overview", "ads_campaign_daily", "voucher_daily", "item_performance", "sku_performance", "ads_keyword_daily"]) expect(DAILY_DATASETS).toContain(ds);
  });

  it.each(DAILY_DATASETS.map((ds) => [ds]))("%s: a read at 05:00 of day+1 is a hole on day+2; a settled read clears it", (dataset) => {
    const early = at("2026-12-11", 5);
    const ledger = noteEarlyReads(undefined, { [dataset]: [DAY] }, early);
    expect(ledger[dataset]).toEqual([DAY]);
    // same day (day+1, 20:00): not settled yet -> no hole
    expect(earlyReadHoles(ledger, at("2026-12-11", 20), "2026-12-11")).toEqual({});
    // day+2 05:00: settled -> read again
    const due = earlyReadHoles(ledger, at("2026-12-12", 5), "2026-12-12");
    expect(due).toEqual({ [dataset]: [DAY] });
    // a settled read at day+2 05:00 clears the ledger
    expect(noteEarlyReads(ledger, { [dataset]: [DAY] }, at("2026-12-12", 5))).toEqual({});
  });

  it("a read of a settled day never enters the ledger", () => {
    expect(noteEarlyReads(undefined, { shop_overview: [DAY] }, at("2026-12-12", 5))).toEqual({});
  });

  it("the backend's freshness.reread_days become holes for every dataset it names, inside the window, before today", () => {
    const parsed = parseReadDays(
      {
        contract: 3,
        datasets: { shop_overview: { missing: ["2026-12-01"] } },
        windows: { sku_performance: 30 },
        freshness: {
          shop_overview: { reread_days: ["2026-12-09", "2026-12-14"] }, // 12-14 is today: left out
          sku_performance: { reread_days: ["2026-12-10", "2026-10-01"] }, // 10-01 is outside the 30-day window
          ads_keyword_daily: { reread_days: ["2026-12-12"] },
          item_performance: { reread_days: ["not-a-day", 5] },
        },
      },
      "2026-12-14",
    );
    expect(parsed?.datasets).toEqual({
      shop_overview: ["2026-12-01", "2026-12-09"],
      sku_performance: ["2026-12-10"],
      ads_keyword_daily: ["2026-12-12"],
    });
  });

  it("an old backend (no contract 2) sends no freshness: nothing is merged", () => {
    const parsed = parseReadDays({ datasets: { shop_overview: { missing: [] } }, freshness: { shop_overview: { reread_days: ["2026-12-09"] } } }, "2026-12-14");
    expect(parsed?.datasets).toEqual({});
  });

  it("mergeEarlyHoles keeps a day once", () => {
    expect(mergeEarlyHoles({ shop_overview: ["2026-12-09"] }, { shop_overview: ["2026-12-09", "2026-12-10"] })).toEqual({ shop_overview: ["2026-12-09", "2026-12-10"] });
  });
});
