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
  rendered_ts: string;
  metrics: { id: string; label_vi: string; unit: string; rounding: string; summable: boolean }[];
};

const GENERATED_PATH = resolve(__dirname, "../registry.generated.ts");

describe("registry.generated.ts equals the backend metric registry", () => {
  it("is byte for byte what a fresh generation from the registry gives", () => {
    expect(readFileSync(GENERATED_PATH, "utf-8")).toBe(PARITY.rendered_ts);
  });

  it("says do not edit in its header", () => {
    expect(readFileSync(GENERATED_PATH, "utf-8").split("\n")[0]).toContain("do not edit");
  });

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

  it("lists the committed ids and the summable rows exactly as the registry does", () => {
    const text = readFileSync(GENERATED_PATH, "utf-8");
    const keys = [...text.matchAll(/^  ([a-z0-9_]+): \{ id: "([a-z0-9_]+)"/gm)].map((m) => [m[1], m[2]]);
    expect(keys.map(([k]) => k)).toEqual(PARITY.metrics.map((m) => m.id));
    for (const [k, v] of keys) expect(k).toBe(v);
    for (const m of PARITY.metrics) {
      const row = text.match(new RegExp(`^  ${m.id}: (\\{.*\\}),$`, "m"));
      expect(row, m.id).not.toBeNull();
      const flag = String(m.summable);
      expect(row![1]).toContain(`unit: "${m.unit}"`);
      expect(row![1]).toContain(`rounding: "${m.rounding}"`);
      expect(row![1]).toContain(`summable: ${flag}, perDayAllowed: ${flag}`);
    }
  });

  it("lists bmsm and bundle apart", () => {
    expect(CAPABILITY_IDS).toContain("promo_bmsm");
    expect(CAPABILITY_IDS).toContain("bundle");
  });
});
