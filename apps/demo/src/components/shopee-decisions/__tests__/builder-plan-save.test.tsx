import { configure, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { P_GLOVE, P_ZIP, fakeBuilder, pickerProducts } from "../../../lib/shopee-decisions/__tests__/builder-fixtures";
import { fakeReco } from "../../../lib/shopee-decisions/__tests__/fixtures";
import type { BuilderP98Api, ComboRow, KolResponse } from "../../../lib/shopee-decisions/builder-p98-api";
import { RecoHostProvider } from "../../../lib/shopee-decisions/context";
import { ComboBuilder } from "../combo-builder";
import { KOL_NOT_MEASURED, KolBuilder } from "../kol-builder";
import { hostOf } from "./harness";

configure({ asyncUtilTimeout: 4000 });

const products = pickerProducts().products;

/** Owner 2026-12-07: a Combo row and a KOL setup go to Kế hoạch as one card each. */
describe("Thêm vào kế hoạch on the Combo and KOL tabs", () => {
  it("a combo row saves its variation_set version for the 30-day plan", async () => {
    const version = { kind: "variation_set", item_id: P_ZIP, add: [{ name: "Combo 3", price: 87_000, sku: "SKU-a", stock: 40, pack_count: 3 }] };
    const row: ComboRow = { key: "a", form: "multi_pack", name: "Túi zip", option_name: "Combo 3", sku: "SKU-a", units: 3, members: [], suggested_stock: 40, stock_note: null, price: 87_000, price_per_box: 29_000, separate_total: 99_000, saving: 12_000, saving_pct: 12, margin_pct: 16, final_margin_pct: 9, profit_per_order: 13_900, margin_label: null, below_floor: false, overridden: false, notes: [], version };
    const bundle: ComboRow = { ...row, key: "b", form: "bundle", option_name: "Gói 1", version: null };
    const api = { combo: () => Promise.resolve({ as_of: "2026-11-09", count: { total: 2, kept: 2, over_cap: 0, by_form: {} }, warnings: [], floor_pct: null, rows: [row, bundle] }) } as unknown as BuilderP98Api;
    const b = fakeBuilder();
    render(
      <RecoHostProvider host={hostOf(fakeReco({}), { builder: b })}>
        <ComboBuilder api={api} products={products} variationsApi={b} />
      </RecoHostProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Túi zip thực phẩm D" }));
    fireEvent.click(await screen.findByTestId("combo-build"));
    expect(screen.getByTestId("combo-plan-b")).toBeDisabled();
    fireEvent.click(screen.getByTestId("combo-plan-a"));
    await waitFor(() => expect(screen.getByTestId("combo-done-a")).toHaveTextContent("Đã thêm vào Kế hoạch"));
    const g = b.calls.find((c) => c.name === "group")!.args[0] as { versions: unknown[]; members: number[]; days: number };
    expect(g).toMatchObject({ versions: [version], members: [0], days: 30 });
    expect(screen.getByTestId("combo-plan-a")).toBeDisabled();
  });

  it("a KOL setup saves its affiliate version; with no order yet it says when it is measured", async () => {
    const spec = { kind: "affiliate", item_id: P_GLOVE, commission_pct: 12, target_campaign: false, sample_qty: 2, sample_ship_fee: 30_000 };
    const resp: KolResponse = {
      as_of: "2026-11-09",
      labels: {},
      setups: [{ kol: { kol_key: "a7fdc4d7c3bb6", handle: null, channel: null }, commission_pct: 12, products: [{ item_id: P_GLOVE, name: "Găng tay cao su A", current_commission_rate: null, measured_note: "Chưa có đơn của KOL này với sản phẩm này" }], sample: null, result: null, spec }],
    };
    const api = { kol: () => Promise.resolve(resp) } as unknown as BuilderP98Api;
    const b = fakeBuilder();
    render(
      <RecoHostProvider host={hostOf(fakeReco({}), { builder: b })}>
        <KolBuilder api={api} kols={[{ kol_key: "a7fdc4d7c3bb6", handle: null }]} products={products} />
      </RecoHostProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: "a7fdc4d7c3bb6" }));
    expect(screen.queryByText(/a7fdc4d7c3bb6 \(%\)/)).toBeNull();
    fireEvent.click(screen.getAllByRole("button", { name: "Găng tay cao su A" })[0]!);
    expect(screen.getByLabelText("Hoa hồng Găng tay cao su A (%)")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("kol-calc"));
    expect(await screen.findByTestId("kol-unmeasured-a7fdc4d7c3bb6")).toHaveTextContent(KOL_NOT_MEASURED);
    expect(screen.queryByTestId("option-card")).toBeNull();
    fireEvent.click(screen.getByTestId("kol-plan-a7fdc4d7c3bb6"));
    await waitFor(() => expect(screen.getByTestId("kol-done-a7fdc4d7c3bb6")).toHaveTextContent("Đã thêm vào Kế hoạch"));
    const g = b.calls.find((c) => c.name === "group")!.args[0] as { versions: unknown[] };
    expect(g.versions).toEqual([spec]);
  });
});
