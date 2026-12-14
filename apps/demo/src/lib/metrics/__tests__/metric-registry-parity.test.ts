import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

import {
  CAPABILITY_IDS,
  COMPARISON_KINDS,
  DERIVATION_VERSION,
  METRIC_DEFS,
} from "../registry.generated";

// `contracts/parity/metric_registry.json` is emitted by the backend producer
// scripts/contracts/producers/parity_metric_registry.py. A registry change without a run of
// scripts/gen_metric_contract.py fails here.
const PARITY = JSON.parse(
  readFileSync(resolve(__dirname, "../../../../../../contracts/parity/metric_registry.json"), "utf-8"),
) as {
  capability_ids: string[];
  comparison_kinds: string[];
  derivation_version: string;
  metrics: { id: string; label_vi: string; unit: string; rounding: string; summable: boolean }[];
};

describe("registry.generated.ts equals the backend metric registry", () => {
  it("has the same metric ids in the same order, keyed by their own id", () => {
    expect(Object.keys(METRIC_DEFS)).toEqual(PARITY.metrics.map((m) => m.id));
    for (const [key, def] of Object.entries(METRIC_DEFS)) expect(def.id).toBe(key);
  });

  it("carries label, unit, rounding and the per-day rule of every metric", () => {
    for (const m of PARITY.metrics) {
      const def = METRIC_DEFS[m.id as keyof typeof METRIC_DEFS];
      expect(def.label_vi).toBe(m.label_vi);
      expect(def.unit).toBe(m.unit);
      expect(def.rounding).toBe(m.rounding);
      expect(def.summable).toBe(m.summable);
      expect(def.perDayAllowed).toBe(m.summable);
    }
  });

  it("has the same capability ids, comparison kinds and derivation version", () => {
    expect([...CAPABILITY_IDS]).toEqual(PARITY.capability_ids);
    expect([...COMPARISON_KINDS]).toEqual(PARITY.comparison_kinds);
    expect(DERIVATION_VERSION).toBe(PARITY.derivation_version);
  });

  it("lists bmsm and bundle apart", () => {
    expect(CAPABILITY_IDS).toContain("promo_bmsm");
    expect(CAPABILITY_IDS).toContain("bundle");
  });
});
