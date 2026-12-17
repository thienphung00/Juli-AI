// R0.N1: item_performance pages until an empty page (D469 D16; a short page no longer ends it), at most 100 pages (was 5). Fixtures synthetic.
import { describe, expect, it } from "vitest";
import { Pacer, runDay, type DayRequest } from "../src/platforms/shopee/runner";
import { buildBackfillDayPlan, ITEM_PERFORMANCE_MAX_PAGES } from "../src/platforms/shopee/sync";

const NOW = Date.UTC(2026, 11, 15, 3, 0, 0);
const rows = (n: number, from: number) => ({ code: 0, msg: "ok", result: { item: Array.from({ length: n }, (_, i) => ({ item_id: from + i, name: `P${from + i}`, sales: 1 })) } });

async function run(products: number) {
  const plan = buildBackfillDayPlan("2026-12-10", NOW, new Set(["traffic_overview", "shop_traffic", "product_overview", "item_by_source"] as const), true).filter((p) => p.dataset === "item_performance");
  const requests: DayRequest[] = plan.map((p) => ({ dataset: p.dataset, url: `u?page=${p.params.page_num}`, publicUrl: "u", ...(p.page ? { page: p.page } : {}) }));
  const sent: number[] = [];
  const got: number[] = [];
  const fetchImpl = async (url: string) => {
    const page = Number(url.split("=")[1]);
    sent.push(page);
    const n = Math.max(0, Math.min(10, products - (page - 1) * 10));
    got.push(n);
    return { status: 200, text: async () => JSON.stringify(rows(n, (page - 1) * 10 + 1)) };
  };
  let t = 0;
  const pacer = new Pacer({ sleep: async (ms) => void (t += ms), now: () => t, random: () => 0 });
  await runDay(requests, pacer, fetchImpl, () => t);
  return { sent, got };
}

describe("R0.N1 item_performance paging", () => {
  it("a 137-product shop: 15 requests (the fifteenth is empty), 137 rows", async () => {
    const r = await run(137);
    expect(r.sent).toHaveLength(15);
    expect(r.got.reduce((a, b) => a + b, 0)).toBe(137);
  });
  it("a 50-product shop: 6 requests (the sixth is empty)", async () => {
    expect((await run(50)).sent).toHaveLength(6);
  });
  it("a small shop costs two requests (its page and the empty one, D16)", async () => {
    expect((await run(3)).sent).toHaveLength(2);
  });
  it("the cap stops at 100 pages", async () => {
    const r = await run(5000);
    expect(r.sent).toHaveLength(ITEM_PERFORMANCE_MAX_PAGES);
    expect(ITEM_PERFORMANCE_MAX_PAGES).toBe(100);
  });
});
