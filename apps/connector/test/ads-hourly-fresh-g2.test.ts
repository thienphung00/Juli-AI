// batch-1220-w3 ETL-G2 (verifier finding 6): adding ads_hourly to READER_DATASETS["ads"] adds no ads
// request per sync. A day with no time graph never posts ads_hourly, so Juli's freshness answer
// (`already_fresh`, `read_today`) can lack it; the ads reader is still skipped / yesterday still not
// asked again when its other datasets are fresh.
import { describe, expect, it } from "vitest";
import { planJobs } from "../src/platforms/shopee/background/scheduler";

const NOW = Date.UTC(2026, 11, 21, 3, 0, 0); // 10:00 GMT+7
const YDAY = "2026-12-20";
const base = { shopId: "s1", nowMs: NOW, stopped: new Set<never>(), adsDone: [] as string[], readers: ["ads"] as const, v2: true };

describe("ads_hourly never makes the ads reader read again", () => {
  it("Juli holding yesterday's daily rows and settings (no hourly rows) skips the ads reader, as before", () => {
    const jobs = planJobs({ ...base, alreadyFresh: new Set(["ads_campaign_daily", "ads_campaign_settings"]) });
    expect(jobs.filter((j) => j.id === "ads")).toEqual([]);
  });

  it("yesterday read today without an hourly post is not asked again", () => {
    const readToday = { ads_campaign_daily: [YDAY], ads_campaign_settings: [YDAY] };
    const jobs = planJobs({ ...base, readToday });
    expect(jobs.filter((j) => j.id === "ads")).toEqual([]);
  });

  it("an ads dataset that is NOT fresh still reads (the hourly set is optional, nothing else)", () => {
    const jobs = planJobs({ ...base, alreadyFresh: new Set(["ads_campaign_settings", "ads_hourly"]) });
    expect(jobs.some((j) => j.id === "ads")).toBe(true);
  });
});
