import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

import { CHANGE_STRENGTH_LABELS, changeStrength } from "../change-strength";

// `contracts/parity/change_strength.json` is emitted by the backend producer
// scripts/contracts/producers/parity_change_strength.py (cases + seller-facing labels).
const PARITY = JSON.parse(
  readFileSync(resolve(__dirname, "../../../../../contracts/parity/change_strength.json"), "utf-8"),
) as {
  cases: { name: string; change: number | null; a: number | null; b: number | null; expected: string | null }[];
  labels: Record<string, string>;
};

describe("change strength parity with the backend", () => {
  it.each(PARITY.cases.map((c) => [c.name, c] as const))("%s", (_name, c) => {
    expect(changeStrength(c.change, c.a, c.b)).toBe(c.expected);
  });

  it("uses the backend's labels", () => {
    expect(CHANGE_STRENGTH_LABELS).toEqual(PARITY.labels);
  });
});
