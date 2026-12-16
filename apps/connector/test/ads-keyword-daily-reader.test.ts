// R0.N4: DVHT Shop+ keywords per day (ads_keyword_daily) and their settings (ads_keyword_settings).
// Evidence: evidence/dc-fields.json (ads_keywords) + capture_cache shopee-ads-shopplus-detail; fixtures synthetic.
import { describe, expect, it } from "vitest";
import { READER_DATASETS, READER_IDS } from "../src/platforms/shopee/config";
import { READER_PAGES, readerPageUrl } from "../src/platforms/shopee/endpoints";
import { type FetchedReaderResponse, pollingWaitFor, type ReaderEnv, type ReaderRequest, runReaderJob, type Template } from "../src/platforms/shopee/reader";
import { mapReaderJob } from "../src/platforms/shopee/reader-map";
import { Pacer } from "../src/platforms/shopee/runner";
import { shopKeywordReport, shopKeywordSettings } from "./fixtures/readers/ads_types";

const SC = "https://banhang.shopee.vn";
const DAYS = ["2026-11-03", "2026-11-04", "2026-11-05"];

type Handler = (request: ReaderRequest) => { status?: number; body?: unknown };

function harness(handler: Handler, budget?: { left: number }) {
  let clock = Date.UTC(2026, 10, 6, 3, 0, 0); // 2026-11-06 10:00 GMT+7
  const sent: ReaderRequest[] = [];
  const sleep = async (ms: number) => {
    clock += ms;
  };
  const now = () => clock;
  const env: ReaderEnv = {
    origin: SC,
    pacer: new Pacer({ sleep, now, random: () => 0 }),
    now,
    session: () => ({ SPC_CDS: "s", SPC_CDS_VER: "2" }),
    hasSession: () => true,
    template: (): Template | undefined => undefined,
    waitFor: pollingWaitFor(sleep, now),
    fetch: async (request): Promise<FetchedReaderResponse> => {
      sent.push(request);
      const answer = handler(request);
      return { status: answer.status ?? 200, text: async () => JSON.stringify(answer.body ?? null) };
    },
    pathname: () => "/portal/marketing/pas/shop/detail/5001",
    ...(budget ? { budget } : {}),
  };
  return { env, sent };
}
const body = (r: ReaderRequest) => JSON.parse(r.body as string) as Record<string, unknown>;
const ok = (r: ReaderRequest) => ({ body: r.endpoint === "ads_shop_keywords" ? shopKeywordSettings : shopKeywordReport });

describe("R0.N4 ads_keywords reader wiring", () => {
  it("is a planned reader on the Shop+ detail page, with the contract's two datasets", () => {
    expect(READER_IDS).toContain("ads_keywords");
    expect(READER_DATASETS.ads_keywords).toEqual(["ads_keyword_daily", "ads_keyword_settings"]);
    expect(READER_PAGES.ads_keywords.path).toBe("/portal/marketing/pas/shop/detail/");
    expect(readerPageUrl({ id: "ads_keywords", campaignIds: ["5001", "5002"] })).toBe("/portal/marketing/pas/shop/detail/5001");
  });
});

describe("R0.N4 one report call per day", () => {
  it("reads the settings once per campaign, then one report call per campaign and day with day bounds", async () => {
    const h = harness(ok);
    const outcome = await runReaderJob({ id: "ads_keywords", days: DAYS, campaignIds: ["5001", "5002"] }, h.env);
    expect(outcome.status).toBe("done");
    expect(h.sent.filter((r) => r.endpoint === "ads_shop_keywords")).toHaveLength(2);
    const reports = h.sent.filter((r) => r.endpoint === "ads_report");
    expect(reports).toHaveLength(2 * DAYS.length); // one call per day and campaign, never a window
    for (const r of reports) {
      const b = body(r);
      expect(b).toMatchObject({ campaign_type: "shop", agg_type: "keyword", need_ratio: false });
      expect((b.end_time as number) - (b.start_time as number)).toBe(86_399);
    }
    expect(new Set(reports.map((r) => body(r).start_time)).size).toBe(DAYS.length);
  });

  it("maps daily rows (one post per day) and a settings snapshot", async () => {
    const h = harness(ok);
    const outcome = await runReaderJob({ id: "ads_keywords", days: DAYS, campaignIds: ["5001"] }, h.env);
    const posts = mapReaderJob({ id: "ads_keywords", days: DAYS, campaignIds: ["5001"] }, outcome.responses, Date.UTC(2026, 10, 6, 3));
    const daily = posts.filter((p) => p.dataset === "ads_keyword_daily");
    expect(daily.map((p) => p.date)).toEqual(DAYS);
    expect(daily[0]?.granularity ?? "day").toBe("day");
    expect(daily[0]?.rows[0]).toMatchObject({ date: DAYS[0], campaign_id: "5001", keyword: "áo thun nam", match_type: "exact", impression: 800, click: 30, cost: 40_000, broad_gmv: 160_000, broad_order: 2, direct_gmv: 80_000, direct_order: 1 });
    const settings = posts.find((p) => p.dataset === "ads_keyword_settings");
    expect(settings?.granularity).toBe("period");
    expect(settings?.rows[0]).toMatchObject({ campaign_id: "5001", keyword: "áo thun nam", match_type: "exact", bid_price: 1_500, recommended_price: 1_800, keyword_state: "normal" });
  });

  it("a day is complete only when every campaign answered it: a budget stop leaves the cut day unposted", async () => {
    const budget = { left: 1 + 1 + 1 + 1 }; // 2 settings + 2 reports of day 1 (campaign 5001, 5002); nothing for day 2
    const h = harness(ok, budget);
    const outcome = await runReaderJob({ id: "ads_keywords", days: DAYS, campaignIds: ["5001", "5002"] }, h.env);
    expect(outcome.status).not.toBe("error");
    const posts = mapReaderJob({ id: "ads_keywords", days: DAYS, campaignIds: ["5001", "5002"] }, outcome.responses, Date.UTC(2026, 10, 6, 3));
    expect(posts.filter((p) => p.dataset === "ads_keyword_daily").map((p) => p.date)).toEqual([DAYS[0]]);
  });

  it("a soft refusal stops the job's keyword reads, never a block", async () => {
    const h = harness((r) => (r.endpoint === "ads_report" ? { status: 403, body: { code: 403, msg: "no" } } : ok(r)));
    const outcome = await runReaderJob({ id: "ads_keywords", days: DAYS, campaignIds: ["5001", "5002"] }, h.env);
    expect(outcome.status).toBe("done");
    expect(h.sent.filter((r) => r.endpoint === "ads_report")).toHaveLength(1);
  });

  it("a rate limit (429) stops the job as before", async () => {
    const h = harness((r) => (r.endpoint === "ads_report" ? { status: 429, body: null } : ok(r)));
    const outcome = await runReaderJob({ id: "ads_keywords", days: DAYS, campaignIds: ["5001"] }, h.env);
    expect(outcome.status).not.toBe("done");
  });

  it("no campaign, no request", async () => {
    const h = harness(ok);
    const outcome = await runReaderJob({ id: "ads_keywords", days: DAYS, campaignIds: [] }, h.env);
    expect(outcome.status).toBe("done");
    expect(h.sent).toHaveLength(0);
  });
});
