// batch 9 (Connector 0.3.41, G2): the voucher list joins the A4 closed-day re-read. Made-up days only.
import { describe, expect, it } from "vitest";
import { catchupPlans, HOLE_READER_V2, parseReadDays, trafficDaysRead } from "../src/platforms/shopee/background/catchup";

describe("G2: a voucher_daily hole is read by the traffic pass", () => {
  it("maps voucher_daily to the traffic reader", () => {
    expect(HOLE_READER_V2.voucher_daily).toBe("traffic");
    expect(catchupPlans("voucher_daily", ["traffic"], new Set())).toBe(true);
    expect(catchupPlans("voucher_daily", ["ads"], new Set())).toBe(false);
    expect(catchupPlans("voucher_daily", ["traffic"], new Set(["voucher_daily"]))).toBe(false);
  });

  it("keeps the voucher days of the read-days answer", () => {
    const answer = parseReadDays({ as_of: "2026-11-21", contract: 2, datasets: { voucher_daily: { missing: ["2026-11-18", "2026-11-21"] } } }, "2026-11-21");
    expect(answer?.datasets.voucher_daily).toEqual(["2026-11-18"]); // today is never a hole
  });
});

describe("G2: the run counts a voucher day read when its list posted", () => {
  const days = ["2026-11-17", "2026-11-18", "2026-11-19"];

  it("either order type's post reads the day; an empty or failed one does not", () => {
    const posted = {
      "traffic_overview:2026-11-17:confirmed": "posted",
      "voucher_daily:2026-11-17:confirmed": "posted",
      "voucher_daily:2026-11-18:placed": "posted",
      "voucher_daily:2026-11-19:confirmed": "failed",
    };
    const read = trafficDaysRead(days, posted);
    expect(read.voucher_daily).toEqual(["2026-11-17", "2026-11-18"]);
    expect(read.traffic_overview).toEqual(["2026-11-17"]);
    expect(read.shop_traffic).toEqual(["2026-11-17"]);
  });

  it("no voucher post, no voucher day", () => {
    expect(trafficDaysRead(days, {}).voucher_daily).toEqual([]);
  });
});
