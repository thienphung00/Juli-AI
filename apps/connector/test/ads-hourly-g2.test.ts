// ETL-G2 gap 15 (owner Q198 A): ads hour of day from the DVHT time graph the ads reader already
// reads (POST /api/pas/v1/report/get_time_graph/, once per ads day). Captured shape (cache
// `shopee-ads-shopplus-detail`, 2026-12-08): data.report_by_time[] = {key: <bucket start, unix s>,
// metrics: {...}, *_setting}, buckets 900 s apart, money x100 000. Synthetic numbers only.
import { describe, expect, it } from "vitest";

import { READER_DATASETS } from "../src/platforms/shopee/config";
import type { ReaderResponse } from "../src/platforms/shopee/reader";
import { mapAdsHourly, mapReaderJob } from "../src/platforms/shopee/reader-map";
import { gmt7DateStart } from "../src/core/time";
import adsHome from "./fixtures/readers/ads_homepage.json";

const DAY = "2026-11-02";
const START = gmt7DateStart(DAY);
const NOW = Date.UTC(2026, 10, 3, 3, 0, 0);
const VND = 100_000;

function response(endpoint: ReaderResponse["endpoint"], body: unknown, extra: Partial<ReaderResponse> = {}): ReaderResponse {
  return { endpoint, url: `https://banhang.shopee.vn/x/${endpoint}`, status: 200, body, capturedAt: NOW, source: "replay", day: DAY, ...extra };
}

function bucket(at: number, metrics: Record<string, number>): Record<string, unknown> {
  return { key: at, metrics, roi_target_setting: null, cps_setting: {} };
}

const graph = {
  code: 0,
  msg: "",
  data: {
    key: "shop",
    report_by_time: [
      bucket(START, { impression: 100, click: 4, cost: 2_000 * VND, broad_gmv: 100_000 * VND, broad_order: 1, direct_gmv: 0, direct_order: 0 }),
      bucket(START + 900, { impression: 20, click: 2, cost: 2_500 * VND, broad_gmv: 50_000 * VND, broad_order: 1, direct_gmv: 50_000 * VND, direct_order: 1 }),
      bucket(START + 13 * 3600 + 2700, { impression: 900, click: 40, cost: 31_000 * VND, broad_gmv: 0, broad_order: 0 }),
      // the next day's first bucket: never counted on this day
      bucket(START + 86_400, { impression: 5_000, click: 1, cost: 1 * VND }),
    ],
    report_aggregate: { impression: 1_020 },
  },
};

describe("ads_hourly (ETL-G2 gap 15)", () => {
  it("sums the quarter-hour buckets into GMT+7 hours, one row per hour that has a bucket", () => {
    const [post, ...more] = mapAdsHourly([response("ads_time_graph", graph)]);
    expect(more).toEqual([]);
    expect(post).toMatchObject({ dataset: "ads_hourly", date: DAY, orderType: "placed", granularity: "day", drift: null });
    expect(post!.rows).toEqual([
      { date: DAY, hour: 0, impression: 120, click: 6, cost: 4_500, broad_gmv: 150_000, broad_order: 2, direct_gmv: 50_000, direct_order: 1 },
      { date: DAY, hour: 13, impression: 900, click: 40, cost: 31_000, broad_gmv: 0, broad_order: 0 },
    ]);
  });

  it("follows the day's order basis (paid when the ads list asked for paid orders)", () => {
    const [post] = mapAdsHourly([response("ads_time_graph", graph, { usePaidGmv: true })]);
    expect(post!.orderType).toBe("paid");
  });

  it("posts nothing for a graph that is refused, empty, or not the captured shape (never drift)", () => {
    expect(mapAdsHourly([response("ads_time_graph", graph, { status: 500 })])).toEqual([]);
    expect(mapAdsHourly([response("ads_time_graph", { code: 0, data: { report_by_time: [] } })])).toEqual([]);
    const flat = { code: 0, data: { report_by_time: [{ timestamp: START, impression: 3 }] } };
    expect(mapAdsHourly([response("ads_time_graph", flat)])).toEqual([]);
    expect(mapAdsHourly([response("ads_time_graph", graph, { day: undefined })])).toEqual([]);
  });

  it("a missing graph never blocks the ads day: the campaign day still posts, no hourly post (G-NOBLOCK)", () => {
    const job = { id: "ads" } as Parameters<typeof mapReaderJob>[0];
    const withoutGraph = mapReaderJob(job, [response("ads_homepage", adsHome, { page: 1, usePaidGmv: false })], NOW);
    expect(withoutGraph.map((p) => p.dataset)).toContain("ads_campaign_daily");
    expect(withoutGraph.map((p) => p.dataset)).not.toContain("ads_hourly");
    const withGraph = mapReaderJob(
      job,
      [response("ads_homepage", adsHome, { page: 1, usePaidGmv: false }), response("ads_time_graph", graph)],
      NOW,
    );
    expect(withGraph.filter((p) => p.dataset === "ads_hourly")).toHaveLength(1);
    expect(withGraph.filter((p) => p.dataset === "ads_campaign_daily")).toHaveLength(1);
  });

  it("the ads reader names ads_hourly among its datasets", () => {
    expect(READER_DATASETS.ads).toContain("ads_hourly");
  });
});
