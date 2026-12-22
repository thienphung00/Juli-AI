import { describe, expect, it } from "vitest";

import { externalChangeLines } from "../measure-model";
import type { Measurement } from "../p10-types";

/**
 * GAP-demo-external-juli-guard (batch-1219-w2-etl-followups): the backend never sends a Juli own-write
 * row in `external_changes`, but if one arrived it must not read "sửa ngoài Juli".
 */

const SELLER = { kind: "content", fields: ["title"], occurred_at: "2026-12-12T03:00:00", source: "reconcile" };
const JULI_ATTRIBUTION = { ...SELLER, occurred_at: "2026-12-10T03:00:00", attribution: "juli" };
const JULI_SOURCE = { ...SELLER, occurred_at: "2026-12-11T03:00:00", source: " Juli " };

function measurement(external: readonly unknown[], flag = external.length > 0): Measurement {
  return {
    stage: "final",
    verdict: { day14: "met", affected_by_external_change: flag },
    external_changes: external as Measurement["external_changes"],
    dates: { day7: "2026-10-16", day14: "2026-10-23" },
  } as unknown as Measurement;
}

describe("externalChangeLines: a Juli row is never an outside edit", () => {
  it("drops a row whose attribution is juli (case-insensitive)", () => {
    expect(externalChangeLines(measurement([{ ...JULI_ATTRIBUTION, attribution: " JULI " }]))).toBeNull();
  });

  it("drops a row whose source is juli (trimmed, case-insensitive)", () => {
    expect(externalChangeLines(measurement([JULI_SOURCE]))).toBeNull();
  });

  it("keeps the seller row of a mixed list and lists only it", () => {
    expect(externalChangeLines(measurement([JULI_ATTRIBUTION, SELLER, JULI_SOURCE]))).toEqual(["Tiêu đề sửa ngoài Juli · 12/12"]);
  });

  it("keeps rows with another attribution", () => {
    expect(externalChangeLines(measurement([{ ...SELLER, attribution: "seller_change" }]))).toEqual(["Tiêu đề sửa ngoài Juli · 12/12"]);
  });

  it("unchanged: no rows and the flag set still gives an empty list; no rows and no flag gives null", () => {
    expect(externalChangeLines(measurement([], true))).toEqual([]);
    expect(externalChangeLines(measurement([]))).toBeNull();
  });
});
