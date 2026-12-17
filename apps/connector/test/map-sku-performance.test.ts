import { describe, expect, it } from "vitest";
import { mapCapturedAll } from "../src/platforms/shopee/map";

// R0.N2: models[] of /api/mydata/v4/product/performance/ become sku_performance rows (synthetic fixture,
// shaped like evidence/dc-fields.json: 21 SKU fields, `models` null on a product without variations).
const DAY = Date.UTC(2026, 11, 10, 17, 0, 0) / 1000; // 2026-12-11 00:00 GMT+7
const URL =
  `https://banhang.shopee.vn/api/mydata/v4/product/performance/?period=day&start_time=${DAY}&end_time=${DAY + 86_400}` +
  "&category_type=shopee&category_id=-1&page_size=10&page_num=1&order_type=confirmed";

const model = (id: number, over: Record<string, unknown> = {}) => ({
  id,
  name: `Model ${id}`,
  status: "normal",
  display_tag_label: null,
  add_to_cart_units: 4,
  add_to_cart_buyers: 3,
  placed_sales: 500000,
  placed_units: 5,
  placed_buyers: 4,
  paid_sales: 400000,
  paid_units: 4,
  paid_buyers: 3,
  confirmed_sales: 300000,
  confirmed_units: 3,
  confirmed_buyers: 2,
  paid_sales_per_buyers: 133333,
  placed_to_paid_buyers_rate: 0.75,
  placed_to_confirmed_buyers_rate: 0.5,
  repeat_placed_order_rate: 0.1,
  average_days_to_repeat_placed_order: 6,
  repeat_paid_order_rate: 0,
  average_days_to_repeat_paid_order: 0,
  repeat_confirmed_order_rate: 0,
  average_days_to_repeat_confirmed_order: 0,
  ...over,
});
const body = (items: unknown[]) => ({ code: 0, msg: "ok", result: { total: items.length, items, need_upload_item: false } });
const sku = (items: unknown[]) => mapCapturedAll({ url: URL, body: body(items), capturedAt: Date.now() }).find((m) => m.dataset === "sku_performance");

describe("R0.N2 sku_performance from models[]", () => {
  it("emits one row per (item, model, day) and leaves the item rows as they were", () => {
    const all = mapCapturedAll({
      url: URL,
      body: body([
        { id: 1001, name: "A", confirmed_sales: 10, models: [model(11), model(12)] },
        { id: 1002, name: "B", confirmed_sales: 20, models: null },
        { id: 1003, name: "C", confirmed_sales: 30, models: [model(31)] },
      ]),
      capturedAt: Date.now(),
    });
    const item = all.find((m) => m.dataset === "item_performance");
    expect(item?.rows.map((r) => r.item_id)).toEqual(["1001", "1002", "1003"]);
    const skus = all.find((m) => m.dataset === "sku_performance");
    expect(skus?.date).toBe("2026-12-11");
    expect(skus?.rows.map((r) => `${r.item_id}:${r.model_id}`)).toEqual(["1001:11", "1001:12", "1003:31"]);
    expect(skus?.rows[0]).toMatchObject({ date: "2026-12-11", model_name: "Model 11", status: "normal", confirmed_sales: 300000, paid_sales_per_buyers: 133333, placed_to_confirmed_buyers_rate: 0.5 });
  });

  it("has no orders, clicks, impressions or visitors at SKU level, and a missing value is absent, never 0", () => {
    const skus = sku([{ id: 1, name: "A", models: [model(9, { paid_units: null, confirmed_buyers: "-" })] }]);
    const row = skus?.rows[0] as Record<string, unknown>;
    for (const name of ["orders", "placed_orders", "clicks", "product_clicks", "impressions", "uv", "pv"]) expect(row).not.toHaveProperty(name);
    expect(row).not.toHaveProperty("paid_units");
    expect(row).not.toHaveProperty("confirmed_buyers");
  });

  it("keeps the repeat-order rates and days in extra", () => {
    const row = sku([{ id: 1, models: [model(9)] }])?.rows[0] as { extra?: Record<string, unknown> };
    expect(row.extra).toMatchObject({ repeat_placed_order_rate: 0.1, average_days_to_repeat_placed_order: 6 });
  });

  it("posts nothing for a page without variations (null / empty / missing models)", () => {
    expect(sku([{ id: 1, models: null }, { id: 2, models: [] }, { id: 3 }])).toBeUndefined();
  });

  it("skips a model without an id", () => {
    expect(sku([{ id: 1, models: [{ name: "no id" }] }])).toBeUndefined();
  });
});

// R0-sku-perf-invalid-rows: one bad SKU row refused the whole post (invalid_rows).
describe("sku_performance rows the backend would refuse", () => {
  const rowsOf = (items: unknown[]) => (sku(items)?.rows ?? []) as Record<string, unknown>[];

  it("drops a percent-scaled rate (75 meaning 0.75) and keeps the counts", () => {
    const [row] = rowsOf([{ id: 1, models: [model(9, { placed_to_paid_buyers_rate: 75, placed_to_confirmed_buyers_rate: 140 })] }]);
    expect(row).not.toHaveProperty("placed_to_paid_buyers_rate");
    expect(row).not.toHaveProperty("placed_to_confirmed_buyers_rate");
    expect(row).toMatchObject({ placed_buyers: 4, paid_buyers: 3, confirmed_buyers: 2 });
  });

  it("keeps a rate that is already a fraction, 0 and 1 included", () => {
    const rows = rowsOf([{ id: 1, models: [model(1, { placed_to_paid_buyers_rate: 0.75 }), model(2, { placed_to_paid_buyers_rate: 1, placed_to_confirmed_buyers_rate: 0 })] }]);
    expect(rows[0]).toMatchObject({ placed_to_paid_buyers_rate: 0.75, placed_to_confirmed_buyers_rate: 0.5 });
    expect(rows[1]).toMatchObject({ placed_to_paid_buyers_rate: 1, placed_to_confirmed_buyers_rate: 0 });
  });

  it("keeps the first of a repeated (item, model) in one answer", () => {
    const rows = rowsOf([
      { id: 1, models: [model(11, { placed_units: 5 }), model(12)] },
      { id: 1, models: [model(11, { placed_units: 99 })] },
    ]);
    expect(rows.map((r) => `${r.item_id}:${r.model_id}`)).toEqual(["1:11", "1:12"]);
    expect(rows[0]?.placed_units).toBe(5);
  });
});

describe("R0-sku-perf-invalid-rows: a busy day's models never refuse the whole post", () => {
  it("drops a negative count or amount (the backend allows >= 0 only) and keeps the rest of the row", () => {
    const row = sku([{ id: 1, models: [model(9, { placed_sales: -50000, paid_units: -1, confirmed_buyers: -2 })] }])?.rows[0] as Record<string, unknown>;
    expect(row).not.toHaveProperty("placed_sales");
    expect(row).not.toHaveProperty("paid_units");
    expect(row).not.toHaveProperty("confirmed_buyers");
    expect(row).toMatchObject({ placed_units: 5, paid_sales: 400000, confirmed_sales: 300000 });
  });

  it("the 12-15 shape (rate above 1, repeated model, a negative amount) maps to rows the backend rules accept", () => {
    const skus = sku([
      { id: 1, models: [model(9, { placed_to_paid_buyers_rate: 1.4, placed_to_confirmed_buyers_rate: 75 }), model(9), model(10, { paid_sales: -1 })] },
    ]);
    expect(skus?.rows.map((r) => `${r.item_id}:${r.model_id}`)).toEqual(["1:9", "1:10"]);
    for (const row of skus?.rows ?? []) {
      for (const [field, value] of Object.entries(row)) {
        if (typeof value !== "number") continue;
        expect(value, field).toBeGreaterThanOrEqual(0);
        if (field.endsWith("_rate")) expect(value, field).toBeLessThanOrEqual(1);
      }
    }
  });
});
