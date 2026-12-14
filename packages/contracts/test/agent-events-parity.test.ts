import { describe, expect, it } from "vitest";

import parity from "../../../contracts/parity/agent_events.json";
import {
  AGENT_EVENT_TYPES,
  PAYLOAD_FIELDS,
  STOP_REASONS,
  WORKFLOW_FAILED_STOP_REASON_TO_STATUS,
  WORKFLOW_RUN_STATUSES,
  validateAgentEvent,
} from "../src/agent-events";

// `contracts/parity/agent_events.json` is emitted by the backend producer
// scripts/contracts/producers/parity_agent_events.py from the Pydantic `WorkflowRunEvent` union
// (ADR-074 decision 2) and the golden fixtures the backend owns (tests/fixtures/agent_events).
// This file proves the TypeScript mirror agrees, per event type.

type Invalid = { accepted_by_backend: boolean; event: unknown };
const invalid = parity.invalid as unknown as Record<string, Invalid>;
const golden = parity.golden as unknown as Record<string, unknown>;

function errorOf(event: unknown): string | null {
  try {
    validateAgentEvent(event);
    return null;
  } catch (err) {
    return String((err as Error)?.message ?? err);
  }
}

describe("agent events: TypeScript mirror vs the backend union", () => {
  it("agree on the set of nine event types", () => {
    expect(new Set(AGENT_EVENT_TYPES)).toEqual(new Set(parity.event_types));
    expect(parity.event_types).toHaveLength(9);
    expect(new Set(Object.keys(golden))).toEqual(new Set(parity.event_types));
  });

  it.each(Object.keys(parity.payload_fields))("%s: payload field sets match", (eventType) => {
    const ts = [...PAYLOAD_FIELDS[eventType as keyof typeof PAYLOAD_FIELDS]].sort();
    expect(ts).toEqual((parity.payload_fields as Record<string, string[]>)[eventType]);
  });

  it("the status union equals the backend enum exactly", () => {
    expect([...WORKFLOW_RUN_STATUSES].sort()).toEqual(parity.run_statuses);
    expect(new Set(WORKFLOW_RUN_STATUSES).size).toBe(WORKFLOW_RUN_STATUSES.length);
  });

  it("the stop_reason vocabulary equals the backend enum exactly", () => {
    expect([...STOP_REASONS].sort()).toEqual(parity.stop_reasons);
  });

  it("the failed stop_reason mapping equals the backend's for all thirteen members", () => {
    expect(Object.keys(parity.failed_stop_reason_to_status)).toHaveLength(13);
    expect(WORKFLOW_FAILED_STOP_REASON_TO_STATUS).toEqual(parity.failed_stop_reason_to_status);
  });

  it.each(Object.keys(golden))("%s: the golden fixture parses to the same shape", (eventType) => {
    expect(validateAgentEvent(golden[eventType])).toEqual(golden[eventType]);
  });

  it("pins the envelope version to 1", () => {
    expect(validateAgentEvent(parity.envelope_v1_snapshot).v).toBe(1);
    const message = errorOf(invalid.wrong_envelope_version.event);
    expect(invalid.wrong_envelope_version.accepted_by_backend).toBe(false);
    expect(message).toContain("v must be the literal 1");
  });

  it("rejects an assistant.text.delta without block_id, naming it", () => {
    const message = errorOf(invalid.assistant_text_delta_missing_block_id.event);
    expect(invalid.assistant_text_delta_missing_block_id.accepted_by_backend).toBe(false);
    expect(message).toContain("assistant.text.delta");
    expect(message).toContain("block_id");
  });

  it("rejects what only the backend accepts (a numeric string sequence_number), naming the type", () => {
    expect(invalid.python_only_valid_workflow_started.accepted_by_backend).toBe(true);
    expect(errorOf(invalid.python_only_valid_workflow_started.event)).toMatch(/^workflow\.started:/);
  });

  it("accepts what only the TypeScript validator accepts (a non-ISO timestamp)", () => {
    expect(invalid.ts_only_valid_tool_started.accepted_by_backend).toBe(false);
    expect(errorOf(invalid.ts_only_valid_tool_started.event)).toBeNull();
  });

  it("accepts a pre-#1221 approval_required row without options", () => {
    const legacy = parity.legacy_no_options as { payload: Record<string, unknown> };
    expect("options" in legacy.payload).toBe(false);
    expect("options" in (validateAgentEvent(legacy) as { payload: Record<string, unknown> }).payload).toBe(false);
  });

  it("accepts a status line without status_code", () => {
    const legacy = parity.legacy_no_code as { payload: Record<string, unknown> };
    expect("status_code" in legacy.payload).toBe(false);
    expect("status_code" in (validateAgentEvent(legacy) as { payload: Record<string, unknown> }).payload).toBe(false);
  });

  it("rejects model prose in a coded status", () => {
    expect(invalid.coded_status_with_prose.accepted_by_backend).toBe(false);
    expect(errorOf(invalid.coded_status_with_prose.event)).toContain('unexpected field "text"');
  });
});
