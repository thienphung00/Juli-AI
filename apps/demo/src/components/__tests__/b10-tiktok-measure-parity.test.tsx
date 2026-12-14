import type { WorkflowRunListItem } from "@juli/contracts";
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { CardLifecycle } from "../../lib/quyet-dinh/lifecycle";
import { subscribeChatCard } from "../../lib/shopee-decisions/chat-handoff";
import { StaticReviewerProvider } from "../../lib/reviewer/mode";
import { DoLuongPanel, IDLE_REVERT, type MeasureItem } from "../quyet-dinh/do-luong-panel";
import { SellerViewProvider } from "../seller-view-context";

/**
 * B10 (D153): TikTok Đo lường uses the Shopee rows. One test per live defect of 11/12:
 * (1) the card's own title, (2) one row per card, (3) Tối ưu, (4) no sandbox caption, (5) chip from the state.
 */

afterEach(() => cleanup());

const SANDBOX = { platform: "shopee", expiresAt: "2099-11-13T00:00:00Z", mode: "sandbox", writesEnabled: true } as const;

function lifecycle(over: Partial<CardLifecycle> = {}): CardLifecycle {
  return {
    action_card_id: "card-1",
    run_ids: ["run-1"],
    planned_start: "2026-12-01",
    planned_end: "2026-12-15",
    write_method: "api",
    state: "measuring",
    state_label: "Đang đo",
    state_since: "2026-12-02",
    closed_at: null,
    closed_reason: null,
    can_replan: false,
    outside_changes: [],
    ...over,
  };
}

function item(id = "run-1", name = "Khuyến mãi Bình nước"): MeasureItem {
  const run = {
    id,
    status: "completed",
    stop_reason: "final_response",
    product_name: name,
    created_at: "2026-12-01T02:00:00Z",
    completed_at: "2026-12-01T02:10:00Z",
    running_seconds_elapsed: 60,
    latest_narration: null,
    decision_summary: null,
    awaiting: null,
    started_by_viewer: true,
  } as unknown as WorkflowRunListItem;
  return { run, card: null, changes: undefined, measurement: undefined, question: null, action: IDLE_REVERT };
}

function panel(over: Partial<React.ComponentProps<typeof DoLuongPanel>> = {}) {
  return <DoLuongPanel items={[]} onKeep={vi.fn()} onOpenRun={vi.fn()} onRevert={vi.fn()} {...over} />;
}

describe("B10 TikTok Đo lường parity", () => {
  it("1: a closed row carries the card's own title, never 'Thẻ đã duyệt'", () => {
    const closed = lifecycle({ action_card_id: "card-9", run_ids: ["run-9"], state: "closed", state_label: "Đã đóng", closed_at: "2026-12-10T03:00:00Z", closed_reason: "finished" });
    render(panel({ closedCards: [{ lifecycle: closed, title: "Giảm giá Bình nước 12 %" }] }));
    const list = screen.getByTestId("sd-dl-closed");
    expect(within(list).getByRole("link", { name: "Giảm giá Bình nước 12 %" })).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent("Thẻ đã duyệt");
    expect(screen.getByRole("heading", { level: 3, name: "Đã đóng" })).toBeInTheDocument();
  });

  it("2: a promotion is listed once, in the closed list only", () => {
    const closed = lifecycle({ state: "closed", state_label: "Đã đóng", closed_at: "2026-12-10T03:00:00Z", closed_reason: "finished" });
    render(panel({ items: [item()], lifecycleFor: () => closed, closedCards: [{ lifecycle: closed, title: "Khuyến mãi Bình nước" }] }));
    expect(screen.getAllByTestId("sd-dl-card-1")).toHaveLength(1);
    expect(within(screen.getByTestId("sd-dl-closed")).getByTestId("sd-dl-card-1")).toBeInTheDocument();
    expect(within(screen.getByTestId("sd-do-luong")).queryByTestId("sd-dl-card-1")).toBeNull();
  });

  it("3: a finished card gets Tối ưu (Chat handoff), disabled when read-only", async () => {
    const got = vi.fn();
    const off = subscribeChatCard(got);
    const done = lifecycle({ state: "measured", state_label: "Đã đo" });
    const { unmount } = render(panel({ items: [item()], lifecycleFor: () => done }));
    await userEvent.click(within(screen.getByTestId("sd-dl-opt-card-1")).getByRole("button", { name: "Tối ưu" }));
    expect(got).toHaveBeenCalledWith(expect.objectContaining({ card_id: "card-1", title: "Khuyến mãi Bình nước" }));
    off();
    unmount();
    render(
      <SellerViewProvider readOnly>{panel({ items: [item()], lifecycleFor: () => done })}</SellerViewProvider>,
    );
    expect(within(screen.getByTestId("sd-dl-opt-card-1")).getByRole("button", { name: "Tối ưu" })).toBeDisabled();
  });

  it("3b: a card still being measured has no Tối ưu", () => {
    render(panel({ items: [item()], lifecycleFor: () => lifecycle() }));
    expect(screen.queryByTestId("sd-dl-opt-card-1")).toBeNull();
  });

  it("4: the sandbox shop shows no explanation line; a card with no reading shows the plain verdict", () => {
    render(<StaticReviewerProvider reviewer={SANDBOX}>{panel({ items: [{ ...item(), run: { ...item().run, confirmed_write: { kind: "create_promotion", tiktok_id: "7699", confirmed_at: "2026-12-01T02:09:00Z", discount_pct: 12, fields: [] } } as WorkflowRunListItem }] })}</StaticReviewerProvider>);
    const list = screen.getByTestId("measure-list");
    expect(list).not.toHaveTextContent("Shop sandbox không có người mua thật");
    expect(list).not.toHaveTextContent("không đo");
    expect(list).not.toHaveTextContent("Không đo");
    expect(screen.getByTestId(/^sd-dl-verdict-/)).toHaveTextContent("Đang đo");
  });

  it("5: the status chip comes from the lifecycle state, with Shopee's words", () => {
    const states: [string, string][] = [
      ["approved", "Đã duyệt"],
      ["executing", "Đang thực hiện"],
      ["overdue", "Quá hạn"],
    ];
    for (const [state, word] of states) {
      cleanup();
      render(panel({ items: [item()], lifecycleFor: () => lifecycle({ state, state_label: word }) }));
      expect(screen.getByTestId("sd-dl-state-card-1")).toHaveTextContent(word);
    }
    cleanup();
    // no lifecycle: no state chip is invented
    render(panel({ items: [item()] }));
    expect(screen.queryByTestId(/^sd-dl-state-/)).toBeNull();
  });
});
