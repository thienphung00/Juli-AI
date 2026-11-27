// Owner #124 Q8: our own-product figure with Shopee's beside it when they differ; equal -> one figure.
import { describe, expect, it } from "vitest";

import { shopeeOf, withShopee } from "../option-result";

describe("withShopee", () => {
  it("shows both only when the shown figures differ", () => {
    expect(withShopee("4.0", "5.8")).toBe("4.0 (Shopee: 5.8)");
    expect(withShopee("4.0", "4.0")).toBe("4.0");
    expect(withShopee("4.0", null)).toBe("4.0");
    expect(withShopee("2,220,980 đ", "3,227,860 đ")).toBe("2,220,980 đ (Shopee: 3,227,860 đ)");
  });

  it("reads Shopee's figure from the ads block, null for results stored before it", () => {
    const shopee = { roas: { now: 5.81, after: 5.5 }, gmv: { now: 3227860, after: null }, orders: { now: 55, after: 60 } };
    expect(shopeeOf({ shopee }, "roas", "now")).toBe(5.81);
    expect(shopeeOf({ shopee }, "gmv", "after")).toBeNull();
    expect(shopeeOf({}, "roas", "now")).toBeNull();
  });
});
