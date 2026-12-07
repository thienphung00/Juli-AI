import { configure, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { fakePlan, plan } from "../../../lib/shopee-decisions/__tests__/plan-fixtures";
import { fakeReco } from "../../../lib/shopee-decisions/__tests__/fixtures";
import type { PlanStock, PlanStockSku } from "../../../lib/shopee-decisions/plan-types";
import { DecisionsView } from "../decisions-view";
import { params, renderReco } from "./harness";

configure({ asyncUtilTimeout: 4000 });

const sku = (over: Partial<PlanStockSku>): PlanStockSku => ({ key: "GT-A:1", model_id: "1", sku_code: "GT-DO", variation_name: "Đỏ", stock: 20, per_day: 2, card_units: 10, runs_out_on: "2026-12-15", need: 32, stopped: false, ...over });

const STOCK: PlanStock = {
  lead_days: 7,
  cover_days: 14,
  products: [
    { product_id: "GT-A", name: "Găng tay cao su A", stock: 20, per_day: 3.5, runs_out_on: "2026-12-15", need: 32, skus: [sku({}), sku({ key: "GT-A:2", model_id: "2", sku_code: "GT-XA", variation_name: "Xanh", stock: null, per_day: 1.5, runs_out_on: null, need: null })] },
    { product_id: "TR-B", name: "Trà B", stock: null, per_day: null, runs_out_on: null, need: null, skus: [sku({ key: "TR-B", model_id: "", stock: null, per_day: null, runs_out_on: null, need: null })] },
  ],
};

function open(stock: PlanStock | undefined) {
  const api = { ...fakePlan(plan()), ...(stock ? { stock: () => Promise.resolve(stock) } : {}) };
  renderReco(<DecisionsView params={params("xem=ke-hoach")} />, fakeReco(), { plan: { api } });
}

describe("Kế hoạch › Tồn kho (batch 2)", () => {
  it("shows per product Tồn hiện tại · Bán/ngày · Hết hàng khoảng · Cần nhập thêm, SKUs under a multi-SKU product", async () => {
    open(STOCK);
    const box = await screen.findByTestId("kh-stock");
    for (const h of ["Tồn hiện tại", "Bán/ngày", "Hết hàng khoảng", "Cần nhập thêm"]) expect(within(box).getByText(h)).toBeInTheDocument();
    const a = screen.getByTestId("kh-stock-GT-A");
    expect(a).toHaveTextContent("Găng tay cao su A");
    expect(a).toHaveTextContent("15/12");
    expect(within(a).getByTestId("kh-stock-GT-A-need")).toHaveTextContent("32");
    expect(screen.getByTestId("kh-stock-sku-GT-A:1")).toHaveTextContent("Đỏ · GT-DO");
    expect(within(screen.getByTestId("kh-stock-sku-GT-A:2")).getByTestId("kh-stock-sku-GT-A:2-need")).toHaveTextContent("—");
  });

  it("reads — for an unknown, never 0, and lists no SKU row for a one-SKU product", async () => {
    open(STOCK);
    const b = await screen.findByTestId("kh-stock-TR-B");
    expect(within(b).getByTestId("kh-stock-TR-B-need")).toHaveTextContent("—");
    expect(b.textContent).not.toMatch(/\b0\b/);
    expect(screen.queryByTestId("kh-stock-sku-TR-B")).toBeNull();
  });

  it("has no block without the stock route (the Ops mirror)", async () => {
    open(undefined);
    await screen.findByTestId("kh-plan");
    expect(screen.queryByTestId("kh-stock")).toBeNull();
  });
});
