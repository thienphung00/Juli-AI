import { describe, expect, it } from "vitest";

import { aggRows } from "../plan-model";
import { plan } from "./plan-fixtures";

/** R4 T3: a window with no gold commission day has an unknown chi; the server sends the chi and
 * the cap verdict as null. The rows show a dash, never a 0 and never "Trong trần". */
describe("R4 T3: unknown shop chi on the plan", () => {
  const unknown = () => {
    const p = plan();
    const c = p.aggregate!.cost!;
    return { ...p, aggregate: { ...p.aggregate!, cost: { ...c, per_day_before: null, per_day_after: null, per_month_after: null, over_cap: null } } };
  };

  it("the per-day row shows a dash for the chi and for the cap verdict", () => {
    const row = aggRows(unknown()).find((r) => r.key === "chiday")!;
    expect([row.today, row.after, row.d, row.tone, row.bad]).toEqual(["—", "—", "—", "plain", false]);
  });

  it("the per-month row shows a dash, not a figure made from 0", () => {
    const row = aggRows(unknown()).find((r) => r.key === "chi")!;
    expect([row.today, row.after]).toEqual(["—", "—"]);
  });

  it("a known chi under the cap still reads Trong trần", () => {
    const row = aggRows(plan()).find((r) => r.key === "chiday")!;
    expect(row.d).toMatch(/^Trong trần /);
  });
});
