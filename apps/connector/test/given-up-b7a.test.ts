// Batch 7 G5-1 (Connector 0.3.39): a line the last order-page read gave up naming is posted with
// `extra.sku_given_up`, so Juli files it out of the daily re-read hand-out. Made-up values only.
import { describe, expect, it } from "vitest";
import { mapOrderLines, PAGE_SKU_GIVEN_UP, withUnresolvedSkus } from "../src/platforms/shopee/orders-map";
import type { ReaderResponse } from "../src/platforms/shopee/reader";

const NOW = Date.UTC(2026, 11, 8, 3, 0, 0);
const answer = (items: Record<string, unknown>[]) => ({ code: 0, data: { order_id: 7001, order_sn: "261208AAAAAAAA", create_time: 1_764_000_000, items } });
const posted = (body: unknown): ReaderResponse[] => [{ endpoint: "order_detail", url: "u", status: 200, body, capturedAt: NOW, source: "page", orderId: "7001" }];

describe("G5-1: given-up lines carry the backend signal", () => {
  it("marks only the SKU-less lines of the last read and posts extra.sku_given_up", () => {
    const fixed = withUnresolvedSkus(answer([
      { amount: 1, order_price: 1000, sub_items: [{ x: 1 }] },
      { amount: 1, order_price: 2000, model_sku: "M1" },
    ])) as { data: { items: Record<string, unknown>[] } };
    expect(fixed.data.items[0]![PAGE_SKU_GIVEN_UP]).toBe(true);
    expect(fixed.data.items[0]!.sub_items).toBeUndefined();
    expect(fixed.data.items[1]![PAGE_SKU_GIVEN_UP]).toBeUndefined();
    const rows = mapOrderLines(posted(fixed), NOW).rows;
    expect(rows).toHaveLength(2);
    expect(rows[0]!.extra).toEqual({ sku_given_up: true });
    expect(rows[0]!.sku ?? null).toBeNull();
    expect((rows[1]!.extra as Record<string, unknown> | undefined)?.sku_given_up).toBeUndefined();
  });

  it("a SKU-less line not yet given up (a list or detail read) carries no signal", () => {
    const rows = mapOrderLines(posted(answer([{ amount: 1, order_price: 1000 }])), NOW).rows;
    expect(rows).toHaveLength(1);
    expect(rows[0]!.extra).toBeUndefined();
  });

  it("a line that names a SKU never carries the signal, even when marked", () => {
    const rows = mapOrderLines(posted(answer([{ amount: 1, order_price: 1000, item_sku: "G1", [PAGE_SKU_GIVEN_UP]: true }])), NOW).rows;
    expect(rows[0]!.extra).toBeUndefined();
  });
});
