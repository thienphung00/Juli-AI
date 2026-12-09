import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { OpsMe, ProposalResult, ShopProposalRow } from "../../../lib/ops/types";
import { OpsCycle } from "../cycle/ops-cycle";

/** ADR-118 "Chu kỳ": synthetic proposals only. */

const OPERATOR: OpsMe = { email: "op@example.test", role: "operator", role_label: "Vận hành" };
const VIEWER: OpsMe = { email: "v@example.test", role: "viewer", role_label: "Xem" };

function row(id: string, status: string, over: Partial<ShopProposalRow> = {}): ShopProposalRow {
  return {
    id,
    revision: 1,
    cycle: "Đợt A",
    kind: "price",
    subject_type: "shop",
    item_id: null,
    subject_label: `Đề xuất ${id}`,
    change_before: { text: "100" },
    change_after: { text: "90" },
    reason: "Lý do thử",
    planned_start: null,
    status,
    platform: "shopee",
    supersedes_id: null,
    sent_at: null,
    created_at: "2026-11-01T01:00:00Z",
    approvals: [],
    executions: [],
    ...over,
  };
}

function result(metric: string, verdict: string, over: Partial<ProposalResult> = {}): ProposalResult {
  return {
    metric,
    verdict,
    value: null,
    comparison: null,
    band: null,
    pre_from: "2026-02-10",
    pre_to: "2026-03-09",
    post_from: "2026-03-11",
    post_to: "2026-03-17",
    data_through: "2026-03-17",
    computed_at: "2026-03-18T02:00:00Z",
    ...over,
  };
}

const STATUSES: ReadonlyArray<[string, string]> = [
  ["draft", "Nháp"],
  ["sent", "Đã gửi, chờ duyệt"],
  ["approved", "Đã duyệt"],
  ["rejected", "Bị từ chối"],
  ["executed", "Đã thực hiện"],
  ["measured", "Đã đo kết quả"],
];

describe("Chu kỳ", () => {
  it("lists each proposal with its status", async () => {
    const proposals = vi.fn().mockResolvedValue({ proposals: STATUSES.map(([s]) => row(s, s)) });
    render(<OpsCycle api={{ proposals }} me={OPERATOR} shopId="s1" />);
    for (const [s, label] of STATUSES) {
      const card = await screen.findByTestId(`proposal-${s}`);
      expect(within(card).getByTestId("status")).toHaveTextContent(label);
    }
  });

  it("shows an empty state", async () => {
    render(<OpsCycle api={{ proposals: vi.fn().mockResolvedValue({ proposals: [] }) }} me={OPERATOR} shopId="s1" />);
    expect(await screen.findByText("Chưa có đề xuất nào cho shop này.")).toBeInTheDocument();
  });

  it("creates a proposal with the right payload and reloads", async () => {
    const proposals = vi.fn().mockResolvedValue({ proposals: [] });
    const createProposal = vi.fn().mockResolvedValue({ proposal: row("n", "draft") });
    render(<OpsCycle api={{ proposals, createProposal }} me={OPERATOR} shopId="s1" />);
    fireEvent.click(await screen.findByRole("button", { name: "+ Tạo đề xuất" }));
    fireEvent.change(screen.getByLabelText("Đợt"), { target: { value: " Đợt A " } });
    fireEvent.change(screen.getByLabelText("Đối tượng"), { target: { value: "item" } });
    fireEvent.change(screen.getByLabelText("Mã sản phẩm Shopee"), { target: { value: "555" } });
    fireEvent.change(screen.getByLabelText("Tên hiển thị"), { target: { value: "Mẫu A" } });
    fireEvent.change(screen.getByLabelText("Đề xuất đổi thành"), { target: { value: "90" } });
    fireEvent.change(screen.getByLabelText("Lý do (khách hàng đọc được)"), { target: { value: "Giá cạnh tranh" } });
    fireEvent.click(screen.getByRole("button", { name: "Lưu nháp" }));
    await waitFor(() => expect(createProposal).toHaveBeenCalled());
    expect(createProposal).toHaveBeenCalledWith("s1", {
      cycle: "Đợt A",
      kind: "price",
      subject_type: "item",
      item_id: "555",
      subject_label: "Mẫu A",
      change_before: {},
      change_after: { text: "90" },
      reason: "Giá cạnh tranh",
      planned_start: null,
    });
    await waitFor(() => expect(proposals).toHaveBeenCalledTimes(2));
  });

  it("records an approval with channel and evidence", async () => {
    const proposals = vi.fn().mockResolvedValue({ proposals: [row("p1", "sent")] });
    const recordApproval = vi.fn().mockResolvedValue({ proposal_id: "p1", status: "approved" });
    render(<OpsCycle api={{ proposals, recordApproval }} me={OPERATOR} shopId="s1" />);
    fireEvent.click(await screen.findByRole("button", { name: "Ghi quyết định của khách" }));
    fireEvent.change(screen.getByLabelText("Kênh"), { target: { value: "document" } });
    fireEvent.change(screen.getByLabelText("Nơi lưu bằng chứng"), { target: { value: "hop-dong-01.pdf" } });
    fireEvent.change(screen.getByLabelText("Khách quyết định lúc"), { target: { value: "2026-11-02T09:30" } });
    fireEvent.click(screen.getByRole("button", { name: "Lưu quyết định" }));
    await waitFor(() => expect(recordApproval).toHaveBeenCalled());
    const [shopId, pid, body] = recordApproval.mock.calls[0];
    expect([shopId, pid]).toEqual(["s1", "p1"]);
    expect(body).toMatchObject({ decision: "approved", channel: "document", evidence_ref: "hop-dong-01.pdf", note: null });
    expect(new Date(body.decided_at).getTime()).toBe(new Date("2026-11-02T09:30").getTime());
  });

  it("records an execution on an approved proposal", async () => {
    const proposals = vi.fn().mockResolvedValue({ proposals: [row("p1", "approved")] });
    const recordExecution = vi.fn().mockResolvedValue({});
    render(<OpsCycle api={{ proposals, recordExecution }} me={OPERATOR} shopId="s1" />);
    fireEvent.click(await screen.findByRole("button", { name: "Ghi việc đã thực hiện" }));
    fireEvent.change(screen.getByLabelText("Thực hiện lúc"), { target: { value: "2026-11-03T10:00" } });
    fireEvent.click(screen.getByRole("button", { name: "Lưu việc đã làm" }));
    await waitFor(() => expect(recordExecution).toHaveBeenCalled());
    expect(recordExecution.mock.calls[0][2]).toMatchObject({ executor_role: "client_representative", evidence_ref: null });
  });

  it("shows recorded decisions and executions", async () => {
    const proposals = vi.fn().mockResolvedValue({
      proposals: [
        row("p1", "executed", {
          approvals: [{ id: "a", decision: "approved", channel: "email", evidence_ref: "thu-01", note: null, decided_at: "2026-11-02T02:00:00Z" }],
          executions: [{ id: "e", executed_at: "2026-11-03T03:00:00Z", executor_role: "client_representative", channel: "ops", evidence_ref: null, verified_at: null, verified_how: null }],
        }),
      ],
    });
    render(<OpsCycle api={{ proposals }} me={OPERATOR} shopId="s1" />);
    expect(await screen.findByText(/Quyết định: Duyệt · Email · bằng chứng: thu-01/)).toBeInTheDocument();
    expect(screen.getByText(/Đã thực hiện: Đại diện khách hàng/)).toBeInTheDocument();
  });

  it("gives a viewer no forms or buttons", async () => {
    const api = {
      proposals: vi.fn().mockResolvedValue({ proposals: [row("a", "draft"), row("b", "sent"), row("c", "approved")] }),
      createProposal: vi.fn(),
      sendProposal: vi.fn(),
      recordApproval: vi.fn(),
      recordExecution: vi.fn(),
      withdrawProposal: vi.fn(),
    };
    render(<OpsCycle api={api} me={VIEWER} shopId="s1" />);
    await screen.findByTestId("proposal-a");
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("shows the verdict, before and after values and the data-through day of a measured proposal", async () => {
    const results = [
      result("impressions", "chua_ket_luan", { comparison: 2000, value: 2100 }),
      result("clicks", "chua_ket_luan", { comparison: 103, value: 120 }),
      result("ctr", "dat", { comparison: 0.0515, value: 0.06 }),
    ];
    const proposals = vi.fn().mockResolvedValue({ proposals: [row("p1", "measured", { results })] });
    render(<OpsCycle api={{ proposals }} me={OPERATOR} shopId="s1" />);
    const card = await screen.findByTestId("proposal-p1");
    expect(within(card).getByTestId("verdict")).toHaveTextContent("Đạt");
    expect(within(card).getByTestId("results")).toHaveTextContent(/dữ liệu đến/);
    expect(within(card).getByTestId("result-ctr")).toHaveTextContent("5.15 % → 6.00 %");
    expect(within(card).getByTestId("result-clicks")).toHaveTextContent("103 /ngày → 120 /ngày");
  });

  it("shows a failed verdict and an inconclusive one as such", async () => {
    const proposals = vi.fn().mockResolvedValue({
      proposals: [
        row("f", "measured", { results: [result("ctr", "khong_dat", { comparison: 0.05, value: 0.04 })] }),
        row("o", "executed", { results: [result("clicks", "chua_ket_luan", { comparison: 100, value: 105, data_through: "2026-03-13" })] }),
      ],
    });
    render(<OpsCycle api={{ proposals }} me={OPERATOR} shopId="s1" />);
    expect(within(await screen.findByTestId("proposal-f")).getByTestId("verdict")).toHaveTextContent("Không đạt");
    expect(within(screen.getByTestId("proposal-o")).getByTestId("verdict")).toHaveTextContent("Chưa kết luận");
  });

  it("says so when an executed proposal has no result yet", async () => {
    const proposals = vi.fn().mockResolvedValue({ proposals: [row("p1", "executed")] });
    render(<OpsCycle api={{ proposals }} me={OPERATOR} shopId="s1" />);
    expect(await screen.findByText("Chưa có số liệu sau thay đổi.")).toBeInTheDocument();
  });

  it("lets an operator recompute an executed proposal and reloads", async () => {
    const proposals = vi.fn().mockResolvedValue({ proposals: [row("p1", "executed")] });
    const measureProposal = vi.fn().mockResolvedValue({ proposal_id: "p1", written: 3, measured: 0 });
    render(<OpsCycle api={{ proposals, measureProposal }} me={OPERATOR} shopId="s1" />);
    fireEvent.click(await screen.findByRole("button", { name: "Tính lại" }));
    await waitFor(() => expect(measureProposal).toHaveBeenCalledWith("s1", "p1"));
    await waitFor(() => expect(proposals).toHaveBeenCalledTimes(2));
  });

  it("offers no recompute to a viewer or on a proposal that is not executed", async () => {
    const measureProposal = vi.fn();
    const viewerApi = { proposals: vi.fn().mockResolvedValue({ proposals: [row("e", "executed")] }), measureProposal };
    const { unmount } = render(<OpsCycle api={viewerApi} me={VIEWER} shopId="s1" />);
    await screen.findByTestId("proposal-e");
    expect(screen.queryByRole("button", { name: "Tính lại" })).toBeNull();
    unmount();
    const operatorApi = { proposals: vi.fn().mockResolvedValue({ proposals: [row("m", "measured")] }), measureProposal };
    render(<OpsCycle api={operatorApi} me={OPERATOR} shopId="s1" />);
    await screen.findByTestId("proposal-m");
    expect(screen.queryByRole("button", { name: "Tính lại" })).toBeNull();
  });

  it("takes the decision and execution times as dd/mm/yyyy HH:mm in an en-US browser and sends the matching instants", async () => {
    vi.spyOn(window.navigator, "language", "get").mockReturnValue("en-US");
    const proposals = vi.fn().mockResolvedValue({ proposals: [row("p1", "sent")] });
    const recordApproval = vi.fn().mockResolvedValue({ proposal_id: "p1", status: "approved" });
    render(<OpsCycle api={{ proposals, recordApproval }} me={OPERATOR} shopId="s1" />);
    fireEvent.click(await screen.findByRole("button", { name: "Ghi quyết định của khách" }));
    fireEvent.change(screen.getByLabelText("Nơi lưu bằng chứng"), { target: { value: "thu-01" } });
    const when = screen.getByLabelText("Khách quyết định lúc");
    expect(when).toHaveAttribute("type", "text");
    fireEvent.change(when, { target: { value: "02/11/2026 09:30" } });
    expect(when).toHaveValue("02/11/2026 09:30");
    fireEvent.click(screen.getByRole("button", { name: "Lưu quyết định" }));
    await waitFor(() => expect(recordApproval).toHaveBeenCalled());
    expect(recordApproval.mock.calls[0][2].decided_at).toBe(new Date("2026-11-02T09:30").toISOString());
  });

  it("an impossible time keeps the save button off", async () => {
    const proposals = vi.fn().mockResolvedValue({ proposals: [row("p1", "approved")] });
    render(<OpsCycle api={{ proposals, recordExecution: vi.fn() }} me={OPERATOR} shopId="s1" />);
    fireEvent.click(await screen.findByRole("button", { name: "Ghi việc đã thực hiện" }));
    fireEvent.change(screen.getByLabelText("Thực hiện lúc"), { target: { value: "31/02/2026 10:00" } });
    expect(screen.getByRole("button", { name: "Lưu việc đã làm" })).toBeDisabled();
  });
});
