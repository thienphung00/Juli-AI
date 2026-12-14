import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

// P10 wire types vs the backend FastAPI models. `contracts/parity/p10_wire.json` is emitted by
// scripts/contracts/producers/parity_p10_wire.py. Interfaces are erased at runtime, so the TS side
// is read as source text (field names only; types are checked by tsc).

const ROOT = resolve(__dirname, "../../../../../..");
const P10_TYPES = resolve(__dirname, "../p10-types.ts");
const REASONS_TS = resolve(__dirname, "../reasons.ts");
const API_CLIENT = resolve(__dirname, "../api-client.ts");
const AGENT_RUNS_TS = resolve(ROOT, "packages/contracts/src/agent-runs.ts");
const PARITY = JSON.parse(readFileSync(resolve(ROOT, "contracts/parity/p10_wire.json"), "utf-8")) as {
  awaiting_values: string[];
  card_kpi_fields: string[];
  card_payload_fields: string[];
  cooldown_response_fields: Record<string, string[]>;
  instructions_fields: string[];
  photo_check_fields: string[];
  reason_codes: Record<string, string[]>;
  run_detail_fields: string[];
  workflow_run_list_item_fields: string[];
};

const read = (path: string) => readFileSync(path, "utf-8");

/** Top-level property names of `export interface <name> { ... }`. */
function tsFields(path: string, name: string): string[] {
  const source = read(path);
  const match = new RegExp(`export interface ${name}\\b[^{]*\\{`).exec(source);
  if (!match) throw new Error(`interface ${name} not found in ${path}`);
  let depth = 1;
  let index = match.index + match[0].length;
  let lineStart = true;
  const fields = new Set<string>();
  while (depth && index < source.length) {
    const char = source[index];
    if (char === "{" || char === "(") depth += 1;
    else if (char === "}" || char === ")") depth -= 1;
    else if (depth === 1 && lineStart) {
      const prop = /^\s*(?:readonly\s+)?([a-z_][a-z0-9_]*)\??\s*:/.exec(source.slice(index, index + 200));
      if (prop?.[1]) fields.add(prop[1]);
    }
    lineStart = char === "\n" || (lineStart && /\s/.test(char ?? ""));
    index += 1;
  }
  return [...fields].sort();
}

function tsUnion(path: string, name: string): string[] {
  const match = new RegExp(`export type ${name}\\s*=([^;]+);`).exec(read(path));
  if (!match?.[1]) throw new Error(`type ${name} not found in ${path}`);
  return [...match[1].matchAll(/"([a-z_]+)"/g)].map((m) => m[1] as string).sort();
}

function tsReasonCodes(constName: string): string[] {
  const match = new RegExp(`export const ${constName}[^=]*=\\s*\\[([\\s\\S]*?)\\];`).exec(read(REASONS_TS));
  if (!match?.[1]) throw new Error(constName);
  return [...match[1].matchAll(/code:\s*"([a-z_]+)"/g)].map((m) => m[1] as string);
}

describe("P10 wire types equal the backend models", () => {
  it.each(["REJECT_REASONS", "DECLINE_REASONS", "REVERT_REASONS"])("%s match in order", (constName) => {
    expect(tsReasonCodes(constName)).toEqual(PARITY.reason_codes[constName]);
  });

  it("card payload fields match", () => {
    expect(tsFields(P10_TYPES, "RecommendationCardPayload")).toEqual(PARITY.card_payload_fields);
    expect(tsFields(P10_TYPES, "CardKpi")).toEqual(PARITY.card_kpi_fields);
  });

  it("photo check and instructions fields match", () => {
    expect(tsFields(P10_TYPES, "PhotoCheck")).toEqual(PARITY.photo_check_fields);
    expect(tsFields(P10_TYPES, "SellerInstructions")).toEqual(PARITY.instructions_fields);
  });

  it("the run detail fields the UI reads are sent", () => {
    const sent = new Set(PARITY.run_detail_fields);
    for (const field of tsFields(P10_TYPES, "RunDetail")) expect(sent.has(field), field).toBe(true);
  });

  it("the runs list mirror matches", () => {
    expect(tsFields(AGENT_RUNS_TS, "WorkflowRunListItem")).toEqual(PARITY.workflow_run_list_item_fields);
  });

  it("awaiting values match", () => {
    expect(tsUnion(P10_TYPES, "RunAwaiting")).toEqual(PARITY.awaiting_values);
  });

  it("reason responses carry status and cooldown", () => {
    const expected = ["cooldown_until", "status"];
    expect(PARITY.cooldown_response_fields.decision_reject).toEqual(expected);
    expect(PARITY.cooldown_response_fields.run_decline).toEqual(expected);
    expect(read(API_CLIENT).split("{ status: string; cooldown_until: string | null }").length - 1).toBe(2);
  });

  it("reads nested interfaces only at top level", () => {
    const fields = tsFields(P10_TYPES, "RunDetail");
    expect(fields).toContain("photo");
    expect(fields).not.toContain("before_url");
  });
});
