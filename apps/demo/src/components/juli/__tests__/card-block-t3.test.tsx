/**
 * T3 (owner #124 Q6/Q7): a Chat card the engine cannot estimate reads "—" and its
 * one line of why; a card with no versions has no Send; a lever's Shopee steps render as text.
 */
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { JuliCardData } from "@juli/contracts";

import { CardBlock } from "../card-block";


const base: JuliCardData = {
  draft_ref: "d_t3",
  kind: "ads_budget",
  kind_vi: "Đổi ngân sách ngày",
  title_vi: "Đổi ngân sách ngày — Chiến dịch nhóm",
  versions: [],
  recommendation_vi: "— Chưa đủ số liệu của shop để tính phương án này.",
};

function show(card: JuliCardData) {
  return render(<CardBlock card={card} readOnly={false} onSend={vi.fn()} onDismiss={vi.fn()} />);
}

describe("T3 Chat card fields", () => {
  it("an unestimable card reads — + the reason, with no Send when it has no versions", () => {
    show({ ...base, estimable: false, not_estimable_reason_vi: "Chưa đủ số liệu của shop để tính phương án này.", profit_p50: null });
    const line = screen.getByTestId("juli-card-not-estimable");
    expect(line).toHaveTextContent(/^— Chưa đủ số liệu/);
    expect(line).not.toHaveTextContent("ước tính");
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

  it("a version with no estimate but a cost text shows the cost and dashes", () => {
    show({
      ...base,
      estimable: true,
      versions: [{ label_vi: "B", recommended: false, estimable: false, days: 30, gmv_p50: null, profit_p50: null, cost_text_vi: "120.000 đ", margin_before_pct: null, margin_after_pct: null } as unknown as JuliCardData["versions"][number]],
    });
    const cost = document.querySelector('[data-col="cost"]');
    expect(cost).toHaveTextContent("120.000 đ");
    for (const col of ["gmv", "profit", "margin"]) expect(document.querySelector(`[data-col="${col}"]`)?.textContent).toMatch(/—$/);
    expect(screen.queryByText("Chưa đủ dữ liệu")).toBeNull();
  });

  it("a lone version with no estimate and no cost text shows the reason only", () => {
    show({
      ...base,
      versions: [{ label_vi: "B", recommended: false, estimable: false, days: 30, gmv_p50: null, profit_p50: null, cost_text_vi: "", margin_before_pct: null, margin_after_pct: null } as unknown as JuliCardData["versions"][number]],
    });
    expect(screen.queryByText("Chưa đủ dữ liệu")).toBeNull();
    expect(screen.queryByRole("radiogroup")).toBeNull();
    expect(screen.getByText(base.recommendation_vi)).toBeInTheDocument();
  });

  it("the card's window line shows under the title", () => {
    show({ ...base, window_vi: "01/11–24/11" });
    expect(screen.getByTestId("juli-card-window")).toHaveTextContent("01/11–24/11");
  });

  it("a card whose every option is — shows the reason only: no table, no Send", () => {
    const dash = { estimable: false, gmv_p50: null, profit_p50: null, cost_text_vi: "", days: 14, recommended: false } as Record<string, unknown>;
    show({
      ...base,
      versions: [{ ...dash, label_vi: "Giảm 2 %" }, { ...dash, label_vi: "Giảm 5 %" }] as unknown as JuliCardData["versions"],
      recommendation_vi: "Nhập %GIẢM từ 17 % trở lên",
    });
    expect(screen.getByText("Nhập %GIẢM từ 17 % trở lên")).toBeInTheDocument();
    expect(screen.queryByRole("radiogroup")).toBeNull();
    expect(screen.queryByRole("button", { name: "Gửi vào Đề xuất" })).toBeNull();
    expect(screen.getByRole("button", { name: "Bỏ qua" })).toBeInTheDocument();
  });

  it("a card with one real option still shows its table", () => {
    const dash = { estimable: false, gmv_p50: null, profit_p50: null, cost_text_vi: "", days: 14, recommended: false } as Record<string, unknown>;
    const real = { estimable: true, gmv_p50: 100000, profit_p50: 20000, cost_text_vi: "10.000 đ", margin_before_pct: null, margin_after_pct: null, days: 14, recommended: true } as Record<string, unknown>;
    show({ ...base, versions: [{ ...dash, label_vi: "Giảm 2 %" }, { ...real, label_vi: "Giảm 20 %" }] as unknown as JuliCardData["versions"], recommendation_vi: "x" });
    expect(screen.getByRole("radiogroup")).toBeInTheDocument();
  });
});
