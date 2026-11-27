/**
 * T3 (owner #124 Q6/Q7): a Chat card the engine cannot estimate reads "Chưa ước tính được" and its
 * one line of why; a card with no versions has no Send; a lever's Shopee steps render as text.
 */
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { JuliCardData } from "@juli/contracts";

import { CardBlock } from "../card-block";

const NOT_ESTIMABLE_TEXT = "Chưa ước tính được";

const base: JuliCardData = {
  draft_ref: "d_t3",
  kind: "ads_budget",
  kind_vi: "Đổi ngân sách ngày",
  title_vi: "Đổi ngân sách ngày — Chiến dịch nhóm",
  versions: [],
  recommendation_vi: "Chưa ước tính được. Chưa đủ số liệu của shop để tính phương án này.",
};

function show(card: JuliCardData) {
  return render(<CardBlock card={card} readOnly={false} onSend={vi.fn()} onDismiss={vi.fn()} />);
}

describe("T3 Chat card fields", () => {
  it("an unestimable card reads Chưa ước tính được + the reason, with no Send when it has no versions", () => {
    show({ ...base, estimable: false, not_estimable_reason_vi: "Chưa đủ số liệu của shop để tính phương án này.", profit_p50: null });
    const line = screen.getByTestId("juli-card-not-estimable");
    expect(line).toHaveTextContent(NOT_ESTIMABLE_TEXT);
    expect(line).toHaveTextContent("Chưa đủ số liệu của shop để tính phương án này.");
    expect(screen.queryByRole("button", { name: "Gửi vào Đề xuất" })).toBeNull();
    expect(screen.getByRole("button", { name: "Bỏ qua" })).toBeInTheDocument();
    expect(screen.queryByRole("radiogroup")).toBeNull();
  });

  it("the Shopee steps render as text", () => {
    show({ ...base, steps_vi: ["Mở Kênh Người Bán › Quảng cáo.", "Đổi ngân sách ngày.", "Bấm Lưu."] });
    const steps = screen.getByTestId("juli-card-steps");
    expect(steps).toHaveTextContent("Mở Kênh Người Bán › Quảng cáo.");
    expect(steps).toHaveTextContent("Bấm Lưu.");
  });

  it("an estimable card with versions keeps its Send", () => {
    show({
      ...base,
      estimable: true,
      profit_p50: 150000,
      recommendation_vi: "Juli gợi ý: A.",
      versions: [
        {
          label_vi: "A",
          recommended: true,
          estimable: true,
          days: 30,
          gmv_p50: 300000,
          profit_p50: 150000,
          cost_text_vi: "0 đ",
          margin_before_pct: 0.2,
          margin_after_pct: 0.21,
        } as unknown as JuliCardData["versions"][number],
      ],
    });
    expect(screen.getByRole("button", { name: "Gửi vào Đề xuất" })).toBeInTheDocument();
    expect(screen.queryByTestId("juli-card-not-estimable")).toBeNull();
  });
});
