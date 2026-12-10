import { fireEvent, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { DoLuongView } from "../do-luong";
import { fakeReco } from "../../../lib/shopee-decisions/__tests__/fixtures";
import { base, lifecycleStates } from "../../../lib/shopee-decisions/__tests__/measure-lifecycle-fixtures";
import { openChatWithCard, subscribeChatCard, takePendingCard } from "../../../lib/shopee-decisions/chat-handoff";
import { buildOptimizePayload, optimizeText } from "../../../lib/shopee-decisions/measure-lifecycle";
import { renderReco } from "./harness";

const OLD = ["Giữ", "Tăng", "Quay lại", "Thử phiên bản mới", "Nhờ Juli tối ưu"];

describe("Đo lường lifecycle", () => {
  it("M1: a finished card has exactly one action, Tối ưu", async () => {
    renderReco(<DoLuongView />, fakeReco({ measurements: lifecycleStates() }));
    const row = await screen.findByTestId("sd-dl-xong");
    expect(within(row).getAllByRole("button")).toHaveLength(1);
    expect(within(row).getByRole("button", { name: "Tối ưu" })).toBeEnabled();
    for (const label of OLD) expect(screen.queryByText(label)).toBeNull();
    expect(within(screen.getByTestId("sd-dl-dang")).queryByRole("button", { name: "Tối ưu" })).toBeNull();
  });

  it("M2: Tối ưu hands the card (kind, expected, measured) to the open Chat, no navigation", async () => {
    const openChat = vi.fn();
    const navigate = vi.fn();
    renderReco(<DoLuongView />, fakeReco({ measurements: lifecycleStates() }), { openChat, navigate });
    fireEvent.click(within(await screen.findByTestId("sd-dl-xong")).getByRole("button", { name: "Tối ưu" }));
    expect(openChat).toHaveBeenCalledTimes(1);
    const p = openChat.mock.calls[0]![0];
    expect(p).toMatchObject({ card_id: "xong", kind: "min_spend_voucher", expected_lift: 0.1, verdict: "Trong khoảng" });
    expect(p.figures).toEqual([{ metric: "gmv", expected: null, measured: 9_000_000, baseline: 8_000_000 }]);
    expect(navigate).not.toHaveBeenCalled();
    const text = optimizeText(p);
    expect(text).toContain("Dự kiến: +10.0 %");
    expect(text).toContain("thực tế 9,000,000 đ");
  });

  it("M2: the hand-off reaches a mounted chat, else waits for /juli", () => {
    const got = vi.fn();
    const off = subscribeChatCard(got);
    const p = buildOptimizePayload(base({ card_id: "z" }), null);
    openChatWithCard(p);
    expect(got).toHaveBeenCalledWith(p);
    off();
    const navigate = vi.fn();
    openChatWithCard(p, navigate);
    expect(navigate).toHaveBeenCalledWith("/juli");
    expect(takePendingCard()).toEqual(p);
    expect(takePendingCard()).toBeNull();
  });

  it("M3: closed cards sit in the closed list, each with Tối ưu", async () => {
    renderReco(<DoLuongView />, fakeReco({ measurements: lifecycleStates() }));
    const list = await screen.findByTestId("sd-dl-closed");
    expect(within(list).getByTestId("sd-dl-dong")).toBeInTheDocument();
    expect(within(list).queryByTestId("sd-dl-xong")).toBeNull();
    expect(within(screen.getByTestId("sd-do-luong")).queryByTestId("sd-dl-dong")).toBeNull();
    expect(within(list).getByTestId("sd-dl-closed-dong")).toHaveTextContent("09/12");
    expect(within(list).getByTestId("sd-dl-closed-dong")).not.toHaveTextContent("finished");
    expect(within(list).getByTestId("sd-dl-kkl")).toBeInTheDocument();
    expect(within(list).getAllByRole("button", { name: "Tối ưu" })).toHaveLength(2);
  });

  it("M4: state labels, and the re-plan entry only when can_replan", async () => {
    renderReco(<DoLuongView />, fakeReco({ measurements: lifecycleStates() }));
    await screen.findByTestId("sd-dl-dang");
    expect(screen.getByTestId("sd-dl-state-dang")).toHaveTextContent("Đang đo");
    expect(screen.getByTestId("sd-dl-state-xong")).toHaveTextContent("Đã đo");
    expect(screen.getByTestId("sd-dl-state-qh1")).toHaveTextContent("Quá hạn");
    expect(screen.getByTestId("sd-dl-state-qh1")).toHaveTextContent("02/12");
    expect(screen.getByTestId("sd-dl-state-kkl")).toHaveTextContent("Không kết luận");
    expect(screen.getByTestId("sd-dl-state-kkl")).not.toHaveTextContent("Đã đóng");
    expect(screen.getByTestId("sd-dl-state-dong")).toHaveTextContent("Đã đóng");
    expect(within(screen.getByTestId("sd-dl-qh1")).getByRole("link", { name: "Sửa kế hoạch" })).toBeInTheDocument();
    expect(within(screen.getByTestId("sd-dl-qh0")).queryByRole("link", { name: "Sửa kế hoạch" })).toBeNull();
    expect(within(screen.getByTestId("sd-dl-kkl")).queryByRole("link", { name: "Sửa kế hoạch" })).toBeNull();
  });

  it("renders the server's state_label, and falls back to the lifecycle map without it", async () => {
    const cards = [base({ card_id: "srv", state: "overdue", state_label: "Từ máy chủ" }), base({ card_id: "fb", state: "overdue", state_label: null })];
    renderReco(<DoLuongView />, fakeReco({ measurements: { platform: "shopee", cards } }));
    expect(await screen.findByTestId("sd-dl-state-srv")).toHaveTextContent("Từ máy chủ");
    expect(screen.getByTestId("sd-dl-state-fb")).toHaveTextContent("Quá hạn");
  });

  it("an unknown state value renders without a crash, using state_label when given", async () => {
    const cards = [base({ card_id: "u1", state: "zzz" as never, state_label: "Nhãn máy chủ" }), base({ card_id: "u2", state: "zzz" as never, state_label: null })];
    renderReco(<DoLuongView />, fakeReco({ measurements: { platform: "shopee", cards } }));
    expect(await screen.findByTestId("sd-dl-state-u1")).toHaveTextContent("Nhãn máy chủ");
    expect(screen.getByTestId("sd-dl-u2")).toBeInTheDocument();
  });

  it("M5: Ngày đo reads the data-day field, a dash without it", async () => {
    const cards = [base({ card_id: "with", data_days_measured: 7, days_measured: 30 }), base({ card_id: "without", days_measured: 30 })];
    renderReco(<DoLuongView />, fakeReco({ measurements: { platform: "shopee", cards } }));
    expect(await screen.findByTestId("sd-dl-days-with")).toHaveTextContent("7/30");
    expect(screen.getByTestId("sd-dl-days-without")).toHaveTextContent("—");
    expect(screen.getByTestId("sd-dl-days-without")).not.toHaveTextContent("30");
  });

  it("Ops read-only view: Tối ưu is disabled", async () => {
    renderReco(<DoLuongView />, fakeReco({ measurements: lifecycleStates() }), { readOnly: true });
    expect(within(await screen.findByTestId("sd-dl-xong")).getByRole("button", { name: "Tối ưu" })).toBeDisabled();
  });
});
