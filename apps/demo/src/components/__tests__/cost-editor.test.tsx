import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { BuilderApi, CostEditorData, PickerProduct } from "../../lib/shopee-decisions/builder-api";
import { CostEditor, parseCost } from "../shop-inputs/cost-editor";

/** T6: the picker-driven cost row. Synthetic products only. */

const PRODUCT = {
  item_id: "11",
  name: "Găng tay",
  image_url: null,
  orders_30d: 1,
  orders_90d: 1,
  gmv_30d: 1,
  gmv_90d: 1,
  price: 150000,
  stock: 1,
  variation_count: 2,
  has_cost: false,
  missing_cost_chip: "thiếu giá vốn",
  excluded: false,
  exclude_reason: null,
} as PickerProduct;

const NO_ACTOR = { set_by: null, set_by_user_id: null, set_at: null } as const;

const DATA: CostEditorData = {
  name: "Găng tay",
  item_id: "11",
  product_cost: null,
  product_cost_actor: NO_ACTOR,
  variations: [
    { variation_id: "a", name: "Hộp 10", sku: "G-A", list_price: 150000, pack_count: 10, pack_source: "set", has_cost: true, cost_source: "variation", unit_cost: 10200, total: 102000, set_by: "seller", set_by_user_id: "0a1b2c3d-0000", set_at: "2026-12-05T10:30:00" },
    { variation_id: "b", name: "Hộp 1", sku: "G-B", list_price: 20000, pack_count: 1, pack_source: "single", has_cost: false, cost_source: null, unit_cost: null, total: null, ...NO_ACTOR },
  ],
};

function fakeApi(over: Partial<BuilderApi> = {}): BuilderApi {
  return {
    products: vi.fn().mockResolvedValue({ products: [PRODUCT] }),
    costRows: vi.fn().mockResolvedValue(DATA),
    costPreview: vi.fn().mockResolvedValue({
      previews: [
        { variation_id: "a", pack_count: 10, pack_source: "set", bom: false, total: 70000, applies: true, list_price: 150000 },
        { variation_id: "b", pack_count: 1, pack_source: "single", bom: false, total: 7000, applies: true, list_price: 20000 },
      ],
    }),
    saveCost: vi.fn().mockResolvedValue({ saved: [], previews: [] }),
    clearCost: vi.fn().mockResolvedValue(undefined),
    ...over,
  } as unknown as BuilderApi;
}

async function open(api: BuilderApi) {
  render(<CostEditor api={api} />);
  const select = await screen.findByLabelText("Sản phẩm");
  await waitFor(() => expect(within(select).getByRole("option", { name: "Găng tay" })).toBeTruthy());
  await userEvent.selectOptions(select, "11");
  await screen.findAllByTestId("cost-row");
}

describe("CostEditor", () => {
  it("parses what the seller types as whole dong", () => {
    expect(parseCost("10.200")).toBe(10200);
    expect(parseCost("")).toBeNull();
  });

  it("refuses decimals instead of reading them as a 10x larger cost", () => {
    expect(parseCost("10.5")).toBeNull();
    expect(parseCost("1,5")).toBeNull();
    expect(parseCost("1.234.567")).toBe(1234567);
  });

  it("picks a product from the list, with no id field, and shows unit x pack per variation", async () => {
    await open(fakeApi());
    const rows = screen.getAllByTestId("cost-row");
    expect(rows).toHaveLength(2);
    expect(within(rows[0]!).getByTestId("cost-total").textContent).toMatch(/102[.,]000/);
    expect(within(rows[0]!).getByText("×10")).toBeTruthy();
    expect(screen.queryByPlaceholderText(/mã/i)).toBeNull();
    expect(screen.getByText(/Người bán · 0a1b2c3d · 05\/12\/2026/)).toBeTruthy();
  });

  it("applies one cost to every selected variation in a single save", async () => {
    const api = fakeApi();
    await open(api);
    await userEvent.click(screen.getByLabelText("Chọn Hộp 10"));
    await userEvent.click(screen.getByLabelText("Chọn Hộp 1"));
    await userEvent.type(screen.getByLabelText("Giá vốn 1 đơn vị"), "7000");
    await waitFor(() => expect(api.costPreview).toHaveBeenCalledWith("11", ["a", "b"], 7000));
    await waitFor(() => expect(within(screen.getAllByTestId("cost-row")[0]!).getByTestId("cost-total").textContent).toMatch(/70[.,]000/));
    expect(within(screen.getAllByTestId("cost-row")[1]!).getByTestId("cost-total").textContent).toMatch(/7[.,]000/);
    await userEvent.click(screen.getByRole("button", { name: "Lưu" }));
    await waitFor(() => expect(api.saveCost).toHaveBeenCalledTimes(1));
    expect(api.saveCost).toHaveBeenCalledWith("11", ["a", "b"], 7000);
  });

  it("selects every variation with Chọn tất cả and clears the selection again", async () => {
    const api = fakeApi();
    await open(api);
    await userEvent.click(screen.getByLabelText("Chọn tất cả"));
    expect((screen.getByLabelText("Chọn Hộp 10") as HTMLInputElement).checked).toBe(true);
    expect((screen.getByLabelText("Chọn Hộp 1") as HTMLInputElement).checked).toBe(true);
    await userEvent.type(screen.getByLabelText("Giá vốn 1 đơn vị"), "5000");
    await userEvent.click(screen.getByRole("button", { name: "Lưu" }));
    await waitFor(() => expect(api.saveCost).toHaveBeenCalledWith("11", ["a", "b"], 5000));
    await userEvent.click(screen.getByLabelText("Chọn tất cả"));
    expect((screen.getByLabelText("Chọn Hộp 10") as HTMLInputElement).checked).toBe(false);
  });

  it("does not save with every row unticked and shows no warning text", async () => {
    const api = fakeApi();
    await open(api);
    await userEvent.click(screen.getByLabelText("Chọn tất cả"));
    await userEvent.click(screen.getByLabelText("Chọn tất cả"));
    await userEvent.type(screen.getByLabelText("Giá vốn 1 đơn vị"), "100000");
    expect((screen.getByRole("button", { name: "Lưu" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByRole("alert")).toBeNull();
    expect(api.saveCost).not.toHaveBeenCalled();
  });

  it("saves per product when the scope is the whole product", async () => {
    const api = fakeApi();
    await open(api);
    await userEvent.click(screen.getByRole("button", { name: "Cả sản phẩm" }));
    await userEvent.type(screen.getByLabelText("Giá vốn 1 đơn vị"), "5000");
    await userEvent.click(screen.getByRole("button", { name: "Lưu" }));
    await waitFor(() => expect(api.saveCost).toHaveBeenCalledWith("11", null, 5000));
  });

  it("deletes the stored cost of the selected variations", async () => {
    const api = fakeApi();
    await open(api);
    await userEvent.click(screen.getByLabelText("Chọn Hộp 10"));
    await userEvent.click(screen.getByRole("button", { name: "Xoá" }));
    await waitFor(() => expect(api.clearCost).toHaveBeenCalledWith("11", ["a"]));
  });

  it("D488: typing one unit cost pre-ticks every readable row and one save accepts them all", async () => {
    const api = fakeApi();
    await open(api);
    await userEvent.type(screen.getByLabelText("Giá vốn 1 đơn vị"), "7000");
    expect((screen.getByLabelText("Chọn Hộp 10") as HTMLInputElement).checked).toBe(true);
    expect((screen.getByLabelText("Chọn Hộp 1") as HTMLInputElement).checked).toBe(true);
    await waitFor(() => expect(within(screen.getAllByTestId("cost-row")[0]!).getByTestId("cost-total").className).toMatch(/muted/));
    expect(api.saveCost).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Lưu" }));
    await waitFor(() => expect(api.saveCost).toHaveBeenCalledWith("11", ["a", "b"], 7000));
  });

  it("D488: unticking a pre-ticked row overrides the suggestion", async () => {
    const api = fakeApi();
    await open(api);
    await userEvent.type(screen.getByLabelText("Giá vốn 1 đơn vị"), "7000");
    await userEvent.click(screen.getByLabelText("Chọn Hộp 1"));
    await userEvent.click(screen.getByRole("button", { name: "Lưu" }));
    await waitFor(() => expect(api.saveCost).toHaveBeenCalledWith("11", ["a"], 7000));
  });

  it("D488: a total typed on a row with a known pack is sent for that row only", async () => {
    const api = fakeApi({ saveCostTotal: vi.fn().mockResolvedValue({ saved: [], previews: [] }) } as Partial<BuilderApi>);
    await open(api);
    await userEvent.type(screen.getByLabelText("Giá cả gói Hộp 10"), "32940{Enter}");
    await waitFor(() => expect(api.saveCostTotal).toHaveBeenCalledWith("11", "a", 32940));
    expect(api.saveCost).not.toHaveBeenCalled();
  });

  it("D488: an unknown pack shows the label, gets no suggestion and saves the pack with its own field", async () => {
    const unknownRow = { ...DATA.variations[1]!, variation_id: "c", name: "Mặc định", sku: "G-C", pack_source: "unknown" };
    const data = { ...DATA, variations: [DATA.variations[0]!, unknownRow] };
    const savePack = vi.fn().mockResolvedValue({});
    const api = fakeApi({ costRows: vi.fn().mockResolvedValue(data), savePack } as Partial<BuilderApi>);
    await open(api);
    const rows = screen.getAllByTestId("cost-row");
    expect(within(rows[1]!).getByText("Chưa rõ hệ số gói")).toBeTruthy();
    expect(within(rows[1]!).queryByText("×1")).toBeNull();
    expect(screen.queryByLabelText("Chọn Mặc định")).toBeNull();
    await userEvent.type(screen.getByLabelText("Giá vốn 1 đơn vị"), "7000");
    expect((screen.getByLabelText("Chọn Hộp 10") as HTMLInputElement).checked).toBe(true);
    await userEvent.type(screen.getByLabelText("Hệ số gói Mặc định"), "12");
    await userEvent.click(screen.getByRole("button", { name: "Lưu hệ số" }));
    await waitFor(() => expect(savePack).toHaveBeenCalledWith("11", "c", 12));
  });
  // ETL-G3 (B10-bento-cogs-input-x): a pack-unknown row (a name such as "30 hộp" beside siblings
  // that state a pack) must still take a giá vốn from the seller. Shape-neutral: any save of a cost
  // that names the row counts (saveCost with the row in its ids, or saveCostTotal for the row).
  const savedFor = (api: BuilderApi, vid: string) =>
    [
      ...(api.saveCost as ReturnType<typeof vi.fn>).mock.calls.filter((c) => (c[1] as string[] | null)?.includes(vid)),
      ...(api.saveCostTotal as ReturnType<typeof vi.fn>).mock.calls.filter((c) => c[1] === vid),
    ].length;

  it("ETL-G3: the seller can enter and save a giá vốn for a pack-unknown row next to a readable one", async () => {
    const unknownRow = { ...DATA.variations[1]!, variation_id: "v30", name: "30 hộp", sku: "G-30", pack_source: "unknown" };
    const one = { ...DATA.variations[1]!, variation_id: "v1", name: "1 hộp", sku: "G-1", pack_source: "unknown" };
    const data = { ...DATA, variations: [one, unknownRow] };
    const api = fakeApi({
      costRows: vi.fn().mockResolvedValue(data),
      saveCostTotal: vi.fn().mockResolvedValue({}),
    } as Partial<BuilderApi>);
    await open(api);
    const row = screen.getAllByTestId("cost-row")[1]!;
    const input = within(row).queryByRole("textbox", { name: /^Giá/ });
    expect(input).not.toBeNull();
    await userEvent.type(input!, "49410{Enter}");
    await waitFor(() => expect(savedFor(api, "v30")).toBeGreaterThan(0));
  });

  it("ETL-G3: a listing whose every row is pack-unknown still offers a giá vốn input per row", async () => {
    const rows = ["30 hộp", "60 hộp"].map((name, i) => ({
      ...DATA.variations[1]!,
      variation_id: `u${i}`,
      name,
      sku: `G-U${i}`,
      pack_source: "unknown",
    }));
    const api = fakeApi({ costRows: vi.fn().mockResolvedValue({ ...DATA, variations: rows }) } as Partial<BuilderApi>);
    await open(api);
    for (const row of screen.getAllByTestId("cost-row")) {
      expect(within(row).queryByRole("textbox", { name: /^Giá/ })).not.toBeNull();
    }
  });
  it("ETL-G3: a pack-unknown row saves the pack before the cost, Enter in the pack box saves, and a cost-only row says the pack is still needed", async () => {
    const unknownRow = { ...DATA.variations[1]!, variation_id: "v30", name: "30 hộp", sku: "G-30", pack_source: "unknown" };
    const data = { ...DATA, variations: [DATA.variations[0]!, unknownRow] };
    const savePack = vi.fn().mockResolvedValue({});
    const api = fakeApi({ costRows: vi.fn().mockResolvedValue(data), savePack } as Partial<BuilderApi>);
    await open(api);
    const row = screen.getAllByTestId("cost-row")[1]!;
    expect(within(row).getByRole("button", { name: "Lưu hệ số" })).toBeTruthy();
    await userEvent.type(within(row).getByLabelText("Giá vốn 1 đơn vị 30 hộp"), "1647");
    expect(within(row).getByRole("button", { name: "Lưu giá vốn" })).toBeTruthy();
    await userEvent.type(within(row).getByLabelText("Hệ số gói 30 hộp"), "30{Enter}");
    await waitFor(() => expect(api.saveCost).toHaveBeenCalledWith("11", ["v30"], 1647));
    expect(savePack).toHaveBeenCalledWith("11", "v30", 30);
    expect(savePack.mock.invocationCallOrder[0]!).toBeLessThan((api.saveCost as ReturnType<typeof vi.fn>).mock.invocationCallOrder[0]!);
  });

  it("ETL-G3: the button names both when both are filled, and a stored cost on an unknown row shows Cần hệ số gói", async () => {
    const stored = { ...DATA.variations[1]!, variation_id: "v30", name: "30 hộp", sku: "G-30", pack_source: "unknown", unit_cost: 1647, cost_source: "variation" as const };
    const api = fakeApi({ costRows: vi.fn().mockResolvedValue({ ...DATA, variations: [stored] }) } as Partial<BuilderApi>);
    await open(api);
    const row = screen.getAllByTestId("cost-row")[0]!;
    expect(within(row).getByTestId("pack-needed").textContent).toBe("Cần hệ số gói");
    await userEvent.type(within(row).getByLabelText("Giá vốn 1 đơn vị 30 hộp"), "1647");
    await userEvent.type(within(row).getByLabelText("Hệ số gói 30 hộp"), "30");
    expect(within(row).getByRole("button", { name: "Lưu hệ số và giá vốn" })).toBeTruthy();
  });
});
