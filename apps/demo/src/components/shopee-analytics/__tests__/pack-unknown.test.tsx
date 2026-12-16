import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { fakeApi, product } from "../../../lib/shopee-analytics/__tests__/fixtures";
import type { ProductPage, SkuCost } from "../../../lib/shopee-analytics/types";
import { ProductPageView } from "../product-page";
import { params, renderWith } from "./harness";

/** R1.P6 (D487): an unresolved pack shows the label only, with no caption. */

function withPack(sku: string, cost: Record<string, unknown>): ProductPage {
  const base = product();
  const skus = base.cost_and_floor.skus.map(
    (s) => (s.sku === sku ? { ...s, cost: { ...s.cost, ...cost } } : s) as SkuCost,
  );
  return { ...base, cost_and_floor: { ...base.cost_and_floor, skus } };
}

const page = (p: ProductPage) =>
  renderWith(<ProductPageView id="BEP-S5" params={params("tab=cp")} />, fakeApi({ product: p }));

describe("Chi phí & giá sàn: pack unknown (R1.P6)", () => {
  it("shows Chưa rõ hệ số gói when the backend marks the pack unknown", async () => {
    page(withPack("BEP-S5-QT", { pack_count: 1, pack_source: "unknown", pack_label: "Chưa rõ hệ số gói" }));
    const user = userEvent.setup();
    const tab = await screen.findByTestId("sa-tab-cp");
    await user.click(within(tab).getByRole("button", { name: "BEP-S5-QT" }));
    expect(within(tab).getByTestId("sa-pack-unknown")).toHaveTextContent("Chưa rõ hệ số gói");
  });

  it("shows nothing when the pack is known", async () => {
    page(withPack("BEP-S5-QT", { pack_count: 3, pack_source: "name", pack_label: null }));
    const user = userEvent.setup();
    const tab = await screen.findByTestId("sa-tab-cp");
    await user.click(within(tab).getByRole("button", { name: "BEP-S5-QT" }));
    expect(within(tab).queryByTestId("sa-pack-unknown")).toBeNull();
  });
});
