import { describe, expect, it } from "vitest";

import type { AuditEntry } from "../../../lib/ops/types";
import { auditWhat } from "../audit-text";

/** D853: the Ops audit row of the bottleneck engine switch reads as a sentence (Nhật ký). */
function entry(before: { on: boolean }, after: { on: boolean }): AuditEntry {
  return {
    id: "a",
    at: "2026-12-31T03:20:00",
    actor_email: "operator@example.com",
    shop_id: "00000000-0000-4000-8000-000000000001",
    action: "bottleneck_engine_set",
    kind: "config",
    merged_count: 1,
    before,
    after,
  };
}

describe("bottleneck_engine_set", () => {
  it("shows turning it on, before -> after", () => {
    expect(auditWhat(entry({ on: false }, { on: true }))).toBe(
      "Bật phân tích điểm nghẽn mới · Tắt → Bật",
    );
  });

  it("shows turning it off, before -> after", () => {
    expect(auditWhat(entry({ on: true }, { on: false }))).toBe(
      "Tắt phân tích điểm nghẽn mới · Bật → Tắt",
    );
  });
});
