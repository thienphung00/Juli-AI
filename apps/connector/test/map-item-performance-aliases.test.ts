import { describe, expect, it } from "vitest";
import aliases from "../../../contracts/parity/connector_item_aliases.json";
import { ITEM_PERFORMANCE_ALIASES, mapItemPerformance } from "../src/platforms/shopee/map";

// R0.N3 / R0.C3: the five real traffic names set the canonical fields and no longer also sit in `extra`.
const item = {
  id: 1001,
  name: "Synthetic item",
  product_card_clicks: 40,
  product_card_impressions: 900,
  add_to_cart_units: 7,
  add_to_cart_buyers: 5,
  uv_to_add_to_cart_rate: 0.125,
  unique_product_card_clicks: 31,
  confirmed_sales: 120000,
};

describe("R0.N3 item performance aliases", () => {
  it("uses the contract's alias list (one list, both sides)", () => {
    expect(ITEM_PERFORMANCE_ALIASES).toEqual(aliases);
  });

  it("sets the canonical names and keeps them out of extra", () => {
    const { rows, drift } = mapItemPerformance({ items: [item] }, "2026-12-10", "confirmed");
    expect(drift).toBeNull();
    const row = rows[0] as Record<string, unknown>;
    expect(row).toMatchObject({
      product_clicks: 40,
      product_impressions: 900,
      atc_units: 7,
      atc_uv: 5,
      atc_rate: 0.125,
      sales: 120000,
    });
    const extra = (row.extra ?? {}) as Record<string, unknown>;
    for (const name of Object.keys(aliases)) expect(extra).not.toHaveProperty(name);
    // a name the contract does not alias stays where it was
    expect(extra.unique_product_card_clicks).toBe(31);
  });

  it("a missing value stays absent, never 0", () => {
    const { rows } = mapItemPerformance({ items: [{ id: 5, name: "x" }] }, "2026-12-10", "confirmed");
    const row = rows[0] as Record<string, unknown>;
    for (const name of ["product_clicks", "product_impressions", "atc_units", "atc_uv", "atc_rate"]) expect(row).not.toHaveProperty(name);
  });
});
