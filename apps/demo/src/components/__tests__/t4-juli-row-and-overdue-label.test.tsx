import type { WorkflowRunListItem } from "@juli/contracts";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { externalChangeLines } from "../../lib/quyet-dinh/measure-model";
import type { Measurement } from "../../lib/quyet-dinh/p10-types";
import { CLOSED_REASON_TEXT } from "../../lib/quyet-dinh/lifecycle";
import { CLOSED_OVERDUE, LABEL_OVERDUE, stateText } from "../../lib/shopee-decisions/measure-lifecycle";
import type { MeasurementCard } from "../../lib/shopee-decisions/measure-types";
import { DoLuongPanel, IDLE_REVERT, type MeasureItem } from "../quyet-dinh/do-luong-panel";

/**
 * t4-own-writes (batch-1217-w1-etl-w2): (F6) the Đo lường screen with a Juli own-write history row
 * that carries a card id, next to a seller row; (D524 / D526) the "overdue" close reason reads "Quá hạn".
 * The rows below are the JSON `overlap.OverlappingChange.to_json` returns (kind, fields, occurred_at,
 * source): the backend lists only seller rows (`tests/unit/test_t4_w2_own_write_attribution.py`).
 */

afterEach(() => cleanup());

vi.mock("next/navigation", () => ({
  usePathname: () => "/decisions",
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));

const SELLER_ROW = { kind: "content", fields: ["title"], occurred_at: "2026-12-12T03:00:00", source: "reconcile" };
// What a Juli row would look like if it reached the screen: attribution "juli", the card it came from.
const JULI_ROW = { kind: "content", fields: ["title"], occurred_at: "2026-12-10T03:05:00", source: "reconcile", attribution: "juli", card_id: "card-1" };

function measurement(external: readonly unknown[]): Measurement {
  return {
    stage: "final",
    verdict: { day14: "met", affected_by_external_change: external.length > 0 },
    external_changes: external as Measurement["external_changes"],
    dates: { day7: "2026-10-16", day14: "2026-10-23" },
    target: { label: "CTR Thẻ sản phẩm", current: 0.0322, target: 0.041, progress_from: 0.033, unit: "ratio" },
    expected_gmv_per_day: 30_000,
    bands: [],
    rows: [{ key: "ctr", label: "CTR (chỉ số chính)", before: 0.0322, expected: "4,1 %", actual: 0.036, verdict: "Đang lên", tone: "ok" }],
    day7: { within_band: true, question_id: null },
    final: { label: "gan_dat", gmv_actual_per_day: 20_000, pct_of_expected: 70, calibration: { lever: "title", from: 0.5, to: 0.45 } },
  } as unknown as Measurement;
}

function item(m: Measurement): MeasureItem {
  const run = {
    id: "run-1",
    status: "completed",
    stop_reason: "final_response",
    product_name: "Sản phẩm thử",
    created_at: "2026-12-10T02:00:00Z",
    completed_at: "2026-12-10T02:10:00Z",
    running_seconds_elapsed: 60,
    latest_narration: null,
    decision_summary: null,
    awaiting: null,
    started_by_viewer: true,
  } as unknown as WorkflowRunListItem;
  return { run, card: null, changes: undefined, measurement: { status: "ready", measurement: m }, question: null, action: IDLE_REVERT };
}

describe("t4 F6: a Juli history row with a card id on the Đo lường screen", () => {
  it("the note lists one line per row the API sends, the seller's row with its date (dd/mm)", () => {
    expect(externalChangeLines(measurement([SELLER_ROW]))).toEqual(["Tiêu đề sửa ngoài Juli · 12/12"]);
  });

  it("a row that carries attribution and a card id renders without breaking the screen", () => {
    render(
      <DoLuongPanel items={[item(measurement([SELLER_ROW, JULI_ROW]))]} onKeep={vi.fn()} onOpenRun={vi.fn()} onRevert={vi.fn()} />,
    );
    const note = screen.getByTestId("external-change");
    expect(note).toHaveTextContent("Bị ảnh hưởng bởi thay đổi khác");
    expect(note).toHaveTextContent("Tiêu đề sửa ngoài Juli · 12/12");
  });

  it("a measurement whose only rows were Juli's (filtered by the API) has no note", () => {
    expect(externalChangeLines(measurement([]))).toBeNull();
  });
});

describe("t4 D524 / D526: the overdue close reason", () => {
  const closed = (over: Partial<MeasurementCard>) => ({ state: "closed", state_label: "Đã đóng", ...over }) as MeasurementCard;

  it("a card closed as overdue reads Quá hạn on the chip, not the generic Đã đóng", () => {
    expect(CLOSED_OVERDUE).toBe("overdue");
    expect(stateText(closed({ closed_reason: "overdue" }))).toBe(LABEL_OVERDUE);
    expect(LABEL_OVERDUE).toBe("Quá hạn");
  });

  it("the other close reasons keep their words", () => {
    expect(stateText(closed({ closed_reason: "khong_ket_luan" }))).toBe("Không kết luận");
    expect(stateText(closed({ closed_reason: "finished" }))).toBe("Đã đóng");
  });

  it("the Quyết định close-reason map has the same word", () => {
    expect(CLOSED_REASON_TEXT.overdue).toBe("Quá hạn");
    expect(CLOSED_REASON_TEXT.khong_ket_luan).toBe("Không kết luận");
  });
});
