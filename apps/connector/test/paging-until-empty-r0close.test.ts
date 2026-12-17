// R0-paging-until-empty (D469 D16): product pages are read until an EMPTY page (safety cap 100); a short page in the
// middle of the list no longer ends the read. Synthetic fixtures, made-up ids.
import { describe, expect, it } from "vitest";
import { Pacer, runDay, type DayRequest } from "../src/platforms/shopee/runner";
import { buildBackfillDayPlan } from "../src/platforms/shopee/sync";

const NOW = Date.UTC(2026, 11, 15, 3, 0, 0);
const itemRows = (ids: number[]) => ({ code: 0, msg: "ok", result: { item: ids.map((id) => ({ item_id: id, name: `P${id}`, sales: 1 })) } });

async function runItemPerformance(pageSizes: number[]) {
  const plan = buildBackfillDayPlan("2026-12-10", NOW, new Set(["traffic_overview", "shop_traffic", "product_overview", "item_by_source"] as const), true).filter((p) => p.dataset === "item_performance");
  const requests: DayRequest[] = plan.map((p) => ({ dataset: p.dataset, url: `u?page=${p.params.page_num}`, publicUrl: "u", ...(p.page ? { page: p.page } : {}) }));
  const sent: number[] = [];
  let rows = 0;
  const fetchImpl = async (url: string) => {
    const page = Number(url.split("=")[1]);
    sent.push(page);
    const n = pageSizes[page - 1] ?? 0;
    rows += n;
    return { status: 200, text: async () => JSON.stringify(itemRows(Array.from({ length: n }, (_, i) => page * 100 + i))) };
  };
  let t = 0;
  const pacer = new Pacer({ sleep: async (ms) => void (t += ms), now: () => t, random: () => 0 });
  await runDay(requests, pacer, fetchImpl, () => t);
  return { sent, rows };
}

describe("D16 item_performance pages until an empty page", () => {
  it("a short page in the middle does not end the read; the first empty page does", async () => {
    const r = await runItemPerformance([10, 4, 10, 3]);
    expect(r.rows).toBe(27);
    expect(r.sent).toEqual([1, 2, 3, 4, 5]);
  });
  it("a shop with no products costs one request", async () => {
    expect((await runItemPerformance([])).sent).toEqual([1]);
  });
});

