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

  // 0.3.47 (GAP-g2-ads-hourly-day-bucket, capture shopee-ads-time-graph-agg-1222): agg_interval counts
  // 15-minute steps; Shopee answers every bucket of the range. A day coarser than one hour is no hour data.
  const graphOf = (keys: number[]) => ({
    code: 0,
    data: { report_by_time: keys.map((at, index) => bucket(at, { impression: 10 + index, click: 1, cost: (100 + index) * VND })) },
  });

  it("0.3.47: a one-day-bucket answer (agg_interval 96: one bucket at 00:00) posts no ads_hourly", () => {
    expect(mapAdsHourly([response("ads_time_graph", graphOf([START]))])).toEqual([]);
    // the 31-day view of the capture: one bucket a day, the next day's never counted -> still one bucket
    expect(mapAdsHourly([response("ads_time_graph", graphOf([START - 86_400, START, START + 86_400]))])).toEqual([]);
  });

  it("0.3.47: a 3-hour-bucket answer (agg_interval 12) posts no ads_hourly", () => {
    const keys = Array.from({ length: 8 }, (_, i) => START + i * 10_800);
    expect(mapAdsHourly([response("ads_time_graph", graphOf(keys))])).toEqual([]);
  });

  it("0.3.47: one-hour buckets (agg_interval 4, the capture's 24 points) give one row per hour", () => {
    const keys = Array.from({ length: 24 }, (_, i) => START + i * 3_600);
    const [post, ...more] = mapAdsHourly([response("ads_time_graph", graphOf(keys))]);
    expect(more).toEqual([]);
    expect(post!.rows.map((r) => r.hour)).toEqual(Array.from({ length: 24 }, (_, i) => i));
    expect(post!.rows[5]).toEqual({ date: DAY, hour: 5, impression: 15, click: 1, cost: 105 });
    const cost = post!.rows.reduce((sum, r) => sum + (r.cost as number), 0);
    expect(cost).toBe(keys.reduce((sum, _, i) => sum + 100 + i, 0));
  });

  it("0.3.47: one-hour buckets with gaps (hours 00, 01, 05 only) still map as hours (smallest step 3600 s)", () => {
    const [post] = mapAdsHourly([response("ads_time_graph", graphOf([START, START + 3_600, START + 5 * 3_600]))]);
    expect(post!.rows.map((r) => r.hour)).toEqual([0, 1, 5]);
  });

  it("0.3.47: a coarse graph never blocks the ads day: the campaign day posts, no hourly post (G-NOBLOCK)", () => {
    const job = { id: "ads" } as Parameters<typeof mapReaderJob>[0];
    const posts = mapReaderJob(job, [response("ads_homepage", adsHome, { page: 1, usePaidGmv: false }), response("ads_time_graph", graphOf([START]))], NOW);
    expect(posts.filter((p) => p.dataset === "ads_campaign_daily")).toHaveLength(1);
    expect(posts.map((p) => p.dataset)).not.toContain("ads_hourly");
  });

  it("the ads reader names ads_hourly among its datasets", () => {
    expect(READER_DATASETS.ads).toContain("ads_hourly");
  });
});
