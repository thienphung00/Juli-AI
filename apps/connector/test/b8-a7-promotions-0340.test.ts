// batch 8 (Connector 0.3.40, A7): per-programme promotion rows and Flash Sale per slot. Synthetic ids
// and values; field names as the 2026-11-19 performance-list / flash-sale overview captures (shapes only).
import { describe, expect, it } from "vitest";
import { gmt7DateStart } from "../src/core/time";
import { mapCapturedAll } from "../src/platforms/shopee/map";
import {
  FLASH_PASS_COST,
  FLASH_SALE_RANKING_PATH,
  FLASH_SALE_RANKINGS_PER_JOB,
  FLASH_SALE_SLOT_PARAMS,
  FLASH_SALE_SLOTS_PATH,
  mapFlashSaleProducts,
  mapFlashSaleSlots,
  mapVoucherPerformance,
  settledRankings,
  settledThrough,
  VOUCHER_PERFORMANCE_PATH,
  voucherPerformanceParams,
} from "../src/platforms/shopee/promotion-map";
import { mapTrafficJob } from "../src/platforms/shopee/reader-map";
import { type FetchedReaderResponse, pollingWaitFor, type ReaderEnv, type ReaderRequest, type ReaderResponse, runReaderJob } from "../src/platforms/shopee/reader";
import { Pacer } from "../src/platforms/shopee/runner";

const SC = "https://banhang.shopee.vn";
const T0 = Date.UTC(2026, 10, 18, 3, 0, 0);
const DAYSTART = gmt7DateStart("2026-11-17");

describe("promotion_programme_daily: one row per programme, raw type id", () => {
  const url = (orderType: string) =>
    `${SC}/api/mydata/marketing/new-discount/performance-list/?start_time=${DAYSTART}&end_time=${DAYSTART + 86_400}&period=day&promotion_type=1&order_type=${orderType}`;
  const programme = (over: Record<string, unknown>) => ({ promotion_id: 9001, promotion_name: "Giảm giá thử", promotion_type: 2, status: 1, create_time: DAYSTART - 99, start_time: DAYSTART - 86_400, end_time: DAYSTART + 86_400 * 5, units: 4, orders: 3, buyers: 2, sales: 400_000, sales_per_buyer: 200_000, ...over });
  const answer = (orderType: string, result: unknown) => mapCapturedAll({ url: url(orderType), body: { code: 0, result }, capturedAt: T0 });

  it("keeps the answer's own field names; type 4 stays a number with no label", () => {
    const posts = answer("confirmed", [programme({}), programme({ promotion_id: 9002, promotion_type: 4, promotion_name: "Thử 4", sales: 50_000, orders: 1, units: 1, buyers: 1, sales_per_buyer: 50_000 }), programme({})]);
    const per = posts.find((p) => p.dataset === "promotion_programme_daily");
    expect(per).toMatchObject({ date: "2026-11-17", orderType: "confirmed", drift: null });
    expect(per?.rows).toEqual([
      { date: "2026-11-17", promotion_id: "9001", promotion_type: 2, sales: 400_000, orders: 3, units: 4, buyers: 2, sales_per_buyer: 200_000, promotion_name: "Giảm giá thử", start_time: DAYSTART - 86_400, end_time: DAYSTART + 86_400 * 5 },
      { date: "2026-11-17", promotion_id: "9002", promotion_type: 4, sales: 50_000, orders: 1, units: 1, buyers: 1, sales_per_buyer: 50_000, promotion_name: "Thử 4", start_time: DAYSTART - 86_400, end_time: DAYSTART + 86_400 * 5 },
    ]);
    expect(JSON.stringify(per?.rows)).not.toContain("Mua Kèm");
  });

  it("no programmes, no per-programme post (the day total still posts zeros)", () => {
    const posts = answer("placed", null);
    expect(posts.some((p) => p.dataset === "promotion_programme_daily")).toBe(false);
    expect(posts.some((p) => p.dataset === "promotion_daily")).toBe(true);
  });
});

describe("flash_sale_slot_daily: the Flash Sale overview list", () => {
  const slot = (over: Record<string, unknown>) => ({ flash_sale_id: 7701, start_day: "2026-11-16", end_day: "2026-11-16", sales: 900_000, orders: 5, units: 6, buyers: 5, sales_per_buyer: 180_000, product_impression: 1200, product_clicks: 80, reminder_clicks: 7, conversion_rate: 0.0625, ...over });

  it("reads page 1, newest end day first, placed orders", () => {
    expect(FLASH_SALE_SLOT_PARAMS).toEqual({ page_size: "10", page_offset: "1", sort_by: "end_day.desc", order_type: "placed" });
    expect(FLASH_SALE_SLOTS_PATH).toBe("/api/mydata/v2/marketing/flash-sale/overview/");
  });

  it("one post per slot start day, one row per slot; duplicates and undated slots are left out", () => {
    const posts = mapFlashSaleSlots({ code: 0, result: { total: 4, items: [slot({}), slot({ flash_sale_id: 7702, start_day: "20261117", end_day: "20261117", sales: 100_000, orders: 1, units: 1, buyers: 1 }), slot({}), slot({ flash_sale_id: 7703, start_day: "soon" })] } });
    expect(posts.map((p) => [p.dataset, p.date, p.orderType])).toEqual([
      ["flash_sale_slot_daily", "2026-11-16", "placed"],
      ["flash_sale_slot_daily", "2026-11-17", "placed"],
    ]);
    expect(posts[0]?.rows).toEqual([
      { date: "2026-11-16", flash_sale_id: "7701", sales: 900_000, orders: 5, units: 6, buyers: 5, sales_per_buyer: 180_000, product_impression: 1200, product_clicks: 80, reminder_clicks: 7, conversion_rate: 0.0625, end_day: "2026-11-16" },
    ]);
    expect(posts[1]?.rows[0]).toMatchObject({ flash_sale_id: "7702", end_day: "2026-11-17" });
  });

  it("an error answer or an empty list is not data", () => {
    expect(mapFlashSaleSlots({ code: 10006, msg: "err" })).toEqual([]);
    expect(mapFlashSaleSlots({ code: 0, result: { total: 0, items: [] } })).toEqual([]);
  });

  it("the traffic reader maps the slot answer through mapTrafficJob", () => {
    const response = { endpoint: "flash_sale_slots", url: `${SC}${FLASH_SALE_SLOTS_PATH}?page_size=10&page_offset=1&sort_by=end_day.desc&order_type=placed`, status: 200, body: { code: 0, result: { total: 1, items: [slot({})] } }, capturedAt: T0 } as unknown as ReaderResponse;
    expect(mapTrafficJob([response]).map((m) => [m.dataset, m.date])).toEqual([["flash_sale_slot_daily", "2026-11-16"]]);
  });
});

describe("voucher_daily: the per-voucher list of one finished day", () => {
  const params = (orderType: "placed" | "confirmed" = "placed") => new URLSearchParams(voucherPerformanceParams(DAYSTART, orderType));
  const voucher = (over: Record<string, unknown>) => ({ promotion_id: 5501, voucher_name: "Voucher thử", voucher_code: "THU10", creator_type: 1, voucher_type: 1, reward_type: 0, funding_type: "self_funded", status: 1, create_time: DAYSTART - 999, start_time: DAYSTART - 86_400, end_time: DAYSTART + 86_400, buyers: 3, sales: 300_000, sales_per_buyer: 100_000, claims: 9, orders: 3, usage_rate: 0.33, cost: 30_000, units: 4, shopee_contribution: -1_000_000, seller_contribution: -1_000_000, rovi: 10, new_followers: 0, viewers: 0, follower_contribution: 0, claim_rate: 0.1, ...over });

  it("asks period=day with end = start + 86400 exactly", () => {
    expect(voucherPerformanceParams(DAYSTART, "placed")).toEqual({ start_time: String(DAYSTART), end_time: String(DAYSTART + 86_400), period: "day", order_type: "placed" });
    expect(VOUCHER_PERFORMANCE_PATH).toBe("/api/mydata/marketing/voucher/performance/");
  });

  it("one row per voucher with the answer's field names; -1000000 is sent as null; the DVHT smart voucher keeps its codes", () => {
    const posts = mapVoucherPerformance({ code: 0, result: [voucher({}), voucher({ promotion_id: 5502, voucher_name: "Thông minh", creator_type: 2, voucher_type: 13, cost: 12_000, shopee_contribution: 0 }), voucher({})] }, "2026-11-17", params("confirmed"));
    expect(posts).toHaveLength(1);
    expect(posts[0]).toMatchObject({ dataset: "voucher_daily", date: "2026-11-17", orderType: "confirmed", drift: null });
    expect(posts[0]?.rows[0]).toEqual({
      date: "2026-11-17", promotion_id: "5501", voucher_name: "Voucher thử", voucher_code: "THU10", creator_type: "1", voucher_type: "1", reward_type: "0", funding_type: "self_funded", status: "1",
      create_time: DAYSTART - 999, start_time: DAYSTART - 86_400, end_time: DAYSTART + 86_400,
      buyers: 3, sales: 300_000, sales_per_buyer: 100_000, claims: 9, orders: 3, usage_rate: 0.33, cost: 30_000, units: 4,
      shopee_contribution: null, seller_contribution: null, rovi: 10, new_followers: 0, viewers: 0, follower_contribution: 0, claim_rate: 0.1,
    });
    expect(posts[0]?.rows[1]).toMatchObject({ promotion_id: "5502", creator_type: "2", voucher_type: "13", cost: 12_000, shopee_contribution: 0 });
    expect(posts[0]?.rows).toHaveLength(2);
  });

  it("a wrong window, an error answer or an empty list is not posted", () => {
    const wrong = new URLSearchParams({ start_time: String(DAYSTART), end_time: String(DAYSTART + 86_399), period: "day", order_type: "placed" });
    expect(mapVoucherPerformance({ code: 0, result: [voucher({})] }, "2026-11-17", wrong)).toEqual([]);
    expect(mapVoucherPerformance({ code: 10006, msg: "invalid param" }, "2026-11-17", params())).toEqual([]);
    expect(mapVoucherPerformance({ code: 0, result: [] }, "2026-11-17", params())).toEqual([]);
  });
});

describe("flash_sale_product_daily: product ranking per slot, with models", () => {
  const slot = { id: "7701", start: "2026-11-16", end: "2026-11-16" };
  const ranking = { code: 0, result: [
    { sequence: 1, item_id: 3301, item_name: "Sản phẩm thử", sku: "SP-1", parent_sku: "P-1", image: "x", status: 1, campaign_stock: 20, discount_price: 99_000, orders: 4, units: 5, sales: 495_000, reminder_clicks: 3, product_impression: 400, product_clicks: 30, deleted: false,
      models: [{ model_id: 9901, model_name: "Đỏ", sku: "SP-1-R", parent_sku: "P-1", campaign_stock: 10, discount_price: 99_000, orders: 3, units: 3, sales: 297_000 }, { model_id: 9902, model_name: "Xanh", sku: "SP-1-B", parent_sku: "P-1", campaign_stock: 10, discount_price: 99_000, orders: 1, units: 2, sales: 198_000 }] },
  ] };

  it("one product row and one row per model, on the slot's start day; the image is not kept", () => {
    const posts = mapFlashSaleProducts(ranking, slot);
    expect(posts).toHaveLength(1);
    expect(posts[0]).toMatchObject({ dataset: "flash_sale_product_daily", date: "2026-11-16", orderType: "placed", endpoint: FLASH_SALE_RANKING_PATH });
    expect(posts[0]?.rows).toEqual([
      { date: "2026-11-16", flash_sale_id: "7701", item_id: "3301", end_day: "2026-11-16", sequence: 1, item_name: "Sản phẩm thử", status: "1", deleted: false, sku: "SP-1", parent_sku: "P-1", campaign_stock: 20, discount_price: 99_000, orders: 4, units: 5, sales: 495_000, reminder_clicks: 3, product_impression: 400, product_clicks: 30 },
      { date: "2026-11-16", flash_sale_id: "7701", item_id: "3301", model_id: "9901", end_day: "2026-11-16", model_name: "Đỏ", sku: "SP-1-R", parent_sku: "P-1", campaign_stock: 10, discount_price: 99_000, orders: 3, units: 3, sales: 297_000 },
      { date: "2026-11-16", flash_sale_id: "7701", item_id: "3301", model_id: "9902", end_day: "2026-11-16", model_name: "Xanh", sku: "SP-1-B", parent_sku: "P-1", campaign_stock: 10, discount_price: 99_000, orders: 1, units: 2, sales: 198_000 },
    ]);
  });

  it("A4: a ranking read counts as settled only 24 h after its end day closed (GMT+7)", () => {
    // 2026-11-16 closes at 2026-11-16 17:00 UTC; settled from 2026-11-17 17:00 UTC
    expect(settledThrough(Date.UTC(2026, 10, 17, 16, 59))).toBe("2026-11-15");
    expect(settledThrough(Date.UTC(2026, 10, 17, 17, 0))).toBe("2026-11-16");
    const at = (capturedAt: number) => ({ endpoint: "flash_sale_ranking", status: 200, body: ranking, capturedAt, flashSlot: slot });
    expect(settledRankings([at(Date.UTC(2026, 10, 17, 4, 0))])).toEqual([]);
    expect(settledRankings([at(Date.UTC(2026, 10, 17, 23, 40))])).toEqual(["7701"]);
    expect(settledRankings([{ ...at(Date.UTC(2026, 10, 17, 23, 40)), body: { code: 10006 } }])).toEqual([]);
  });
});

describe("the traffic reader's Flash Sale pass (overview paged, then rankings)", () => {
  function harness(handler: (request: ReaderRequest) => unknown, budget?: number) {
    let clock = Date.UTC(2026, 10, 18, 0, 0);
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
      template: () => undefined,
      waitFor: pollingWaitFor(sleep, now),
      mydataHeaders: () => ({ "x-sap-ri": "r" }),
      fetch: async (request): Promise<FetchedReaderResponse> => {
        sent.push(request);
        return { status: 200, text: async () => JSON.stringify(handler(request) ?? { code: 0, result: null }) };
      },
      pathname: () => "/datacenter/traffic/overview",
      ...(budget !== undefined ? { budget: { left: budget } } : {}),
    };
    return { env, sent };
  }
  const page = (n: number, count: number, total: number) => ({
    code: 0,
    result: { total, items: Array.from({ length: count }, (_, i) => ({ flash_sale_id: 8000 + (n - 1) * 10 + i, start_day: "2026-11-10", end_day: "2026-11-10", sales: 0, orders: 0, units: 0, buyers: 0 })) },
  });
  const handler = (total: number) => (request: ReaderRequest) => {
    const url = new URL(request.url);
    if (url.pathname === FLASH_SALE_SLOTS_PATH) {
      const n = Number(url.searchParams.get("page_offset"));
      return page(n, Math.max(0, Math.min(10, total - (n - 1) * 10)), total);
    }
    if (url.pathname === FLASH_SALE_RANKING_PATH) return { code: 0, result: [] };
    return { code: 0, result: null };
  };
  const paths = (sent: ReaderRequest[], path: string) => sent.filter((r) => new URL(r.url).pathname === path);

  it("stops paging once a full ranking quota is found, then reads FLASH_SALE_RANKINGS_PER_JOB rankings, newest first", async () => {
    const h = harness(handler(25));
    const outcome = await runReaderJob({ id: "traffic", days: ["2026-11-17"] }, h.env);
    expect(outcome.status).toBe("done");
    expect(paths(h.sent, FLASH_SALE_SLOTS_PATH).map((r) => new URL(r.url).searchParams.get("page_offset"))).toEqual(["1"]);
    const ranked = paths(h.sent, FLASH_SALE_RANKING_PATH).map((r) => new URL(r.url).searchParams.get("promotion_id"));
    expect(ranked).toHaveLength(FLASH_SALE_RANKINGS_PER_JOB);
    expect(ranked[0]).toBe("8000");
    expect(paths(h.sent, VOUCHER_PERFORMANCE_PATH).map((r) => new URL(r.url).searchParams.get("order_type"))).toEqual(["placed", "confirmed"]);
  });

  it("slots read settled are skipped; older pages are still reached when the newer ones are all settled", async () => {
    const settled = Array.from({ length: 20 }, (_, i) => String(8000 + i));
    const h = harness(handler(25));
    await runReaderJob({ id: "traffic", days: ["2026-11-17"], flashRead: settled }, h.env);
    expect(paths(h.sent, FLASH_SALE_SLOTS_PATH)).toHaveLength(3);
    expect(paths(h.sent, FLASH_SALE_RANKING_PATH).map((r) => new URL(r.url).searchParams.get("promotion_id"))).toEqual(["8020", "8021", "8022", "8023", "8024"]);
    const all = harness(handler(25));
    await runReaderJob({ id: "traffic", days: ["2026-11-17"], flashRead: [...settled, "8020", "8021", "8022", "8023", "8024"] }, all.env);
    expect(paths(all.sent, FLASH_SALE_SLOTS_PATH)).toHaveLength(3);
    expect(paths(all.sent, FLASH_SALE_RANKING_PATH)).toHaveLength(0);
  });

  it("G8: a job told flash=false sends no Flash Sale request (the run's pass was another job's)", async () => {
    const h = harness(handler(25));
    await runReaderJob({ id: "traffic", days: ["2026-11-17"], flash: false }, h.env);
    expect(paths(h.sent, FLASH_SALE_SLOTS_PATH)).toHaveLength(0);
    expect(paths(h.sent, FLASH_SALE_RANKING_PATH)).toHaveLength(0);
    expect(paths(h.sent, VOUCHER_PERFORMANCE_PATH)).toHaveLength(2);
    expect(FLASH_PASS_COST).toBe(25);
  });

  it("stops the Flash Sale pass when the job's budget is spent, and the job still ends done", async () => {
    const h = harness(handler(25), 12);
    const outcome = await runReaderJob({ id: "traffic", days: ["2026-11-17"] }, h.env);
    expect(outcome.status).toBe("done");
    expect(h.sent).toHaveLength(12);
  });
});
