import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ClosedCardsList, LifecycleBadge, StartDatePicker } from "../../../components/quyet-dinh/lifecycle-ui";
import { approveWithStart, fetchCardLifecycle } from "../api-client";
import {
  closedCards,
  formatDdMm,
  formatDdMmYyyy,
  lifecycleByRun,
  parseDdMmYyyy,
  parseLifecycleList,
  showReplan,
  vnTodayIso,
  type CardLifecycle,
} from "../lifecycle";

const base: CardLifecycle = {
  action_card_id: "card-1",
  run_ids: ["run-1"],
  planned_start: "2026-12-12",
  planned_end: "2026-12-19",
  write_method: "api",
  state: "scheduled",
  state_label: "Đã lên lịch",
  state_since: "2026-12-10",
  closed_at: null,
  closed_reason: null,
  can_replan: false,
  executed_at: null,
  outside_changes: [],
};

describe("tb6 lifecycle model", () => {
  it("shows dates as dd/mm/yyyy and parses them back", () => {
    expect(formatDdMmYyyy("2026-12-05")).toBe("05/12/2026");
    expect(formatDdMmYyyy(null)).toBe("");
    expect(parseDdMmYyyy("05/12/2026")).toBe("2026-12-05");
    expect(parseDdMmYyyy("31/02/2026")).toBeNull();
    expect(parseDdMmYyyy("2026-12-05")).toBeNull();
  });

  it("today is the Vietnamese day (UTC+7)", () => {
    expect(vnTodayIso(Date.parse("2026-12-09T17:30:00Z"))).toBe("2026-12-10");
    expect(vnTodayIso(Date.parse("2026-12-09T16:59:00Z"))).toBe("2026-12-09");
  });

  it("indexes by run and keeps the closed cards apart", () => {
    const closed = { ...base, action_card_id: "card-2", run_ids: ["run-2"], state: "closed", closed_reason: "finished" };
    expect(lifecycleByRun([base, closed]).get("run-2")?.state).toBe("closed");
    expect(closedCards([base, closed]).map((c) => c.action_card_id)).toEqual(["card-2"]);
  });

  it("offers Sửa kế hoạch only when overdue and replannable", () => {
    expect(showReplan({ ...base, state: "overdue", can_replan: true })).toBe(true);
    expect(showReplan({ ...base, state: "overdue", can_replan: false })).toBe(false);
    expect(showReplan({ ...base, state: "approved", can_replan: true })).toBe(false);
  });

  it("keeps the stored execution moment", () => {
    const row = { ...base, executed_at: "2026-12-11T00:40:58Z" };
    expect(parseLifecycleList({ data: [row] })[0]?.executed_at).toBe("2026-12-11T00:40:58Z");
  });

  it("reads the list body and drops malformed rows", () => {
    expect(parseLifecycleList({ data: [base, { nope: 1 }] })).toEqual([base]);
    expect(parseLifecycleList(null)).toEqual([]);
  });
});

describe("tb6 lifecycle api", () => {
  it("GETs the stored lifecycle list", async () => {
    const fetchImpl = vi.fn<typeof fetch>(
      async () => new Response(JSON.stringify({ success: true, data: [base] }), { status: 200 }),
    );
    const items = await fetchCardLifecycle({ token: "t", shopId: "s", fetchImpl });
    expect(items).toEqual([base]);
    expect(String(fetchImpl.mock.calls[0][0])).toBe("/v1/demo/decisions/lifecycle");
  });

  it("POSTs the planned start with Duyệt", async () => {
    const fetchImpl = vi.fn<typeof fetch>(
      async () => new Response(JSON.stringify({ data: { run_id: "run-9" } }), { status: 202 }),
    );
    const out = await approveWithStart("card-1", { token: "t", shopId: "s", fetchImpl, plannedStart: "2026-12-12" });
    expect(out).toEqual({ runId: "run-9" });
    const [url, init] = fetchImpl.mock.calls[0];
    expect(String(url)).toBe("/v1/demo/decisions/card-1/approve");
    expect(JSON.parse(String(init?.body))).toEqual({ planned_start: "2026-12-12" });
  });
});

describe("tb6 lifecycle ui", () => {
  it("labels the state and offers an unwired Sửa kế hoạch when overdue", () => {
    render(<LifecycleBadge lifecycle={{ ...base, state: "overdue", state_label: "Quá hạn", can_replan: true }} />);
    expect(screen.getByText("Quá hạn")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Sửa kế hoạch" })).toBeTruthy();
  });

  it("no Sửa kế hoạch on a scheduled card", () => {
    render(<LifecycleBadge lifecycle={base} />);
    expect(screen.getByText("Đã lên lịch")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Sửa kế hoạch" })).toBeNull();
  });

  it("the start picker shows today as dd/mm/yyyy", () => {
    render(<StartDatePicker onChange={() => {}} todayIso="2026-12-10" value="2026-12-10" />);
    expect((screen.getByLabelText("Ngày bắt đầu") as HTMLInputElement).value).toBe("10/12/2026");
  });

  it("lists closed cards with their close date", () => {
    render(
      <ClosedCardsList
        items={[{ ...base, state: "closed", state_label: "Đã đóng", closed_at: "2026-12-27T01:00:00Z", closed_reason: "khong_ket_luan" }]}
        titleFor={() => "Áo thun"}
      />,
    );
    expect(screen.getByText("Áo thun")).toBeTruthy();
    expect(screen.getByText(/27\/12\/2026/)).toBeTruthy();
  });
});

describe("tb6 follow-up: seller change before the start (Q114 / D420 F1)", () => {
  const seller = { field: "title", value: "Tiêu đề người bán", at: "2026-12-11T18:30:00", planned: "Áo thun mới" };

  it("reads the outside changes from the list body", () => {
    const [row] = parseLifecycleList({ data: [{ ...base, outside_changes: [seller, { field: 3 }] }] });
    expect(row?.outside_changes).toEqual([seller]);
    expect(parseLifecycleList({ data: [{ ...base, outside_changes: undefined }] })[0]?.outside_changes).toEqual([]);
  });

  it("dd/mm of the Vietnamese day", () => {
    expect(formatDdMm("2026-12-11T18:30:00")).toBe("12/12");
    expect(formatDdMm(null)).toBe("");
  });

  it("shows the seller's value next to Juli's planned value on the card", () => {
    render(<LifecycleBadge lifecycle={{ ...base, outside_changes: [seller] }} />);
    const line = screen.getByTestId("lifecycle-outside");
    expect(line.textContent).toContain("Tiêu đề");
    expect(line.textContent).toContain("12/12");
    expect(line.textContent).toContain("Tiêu đề người bán");
    expect(line.textContent).toContain("Juli: Áo thun mới");
    expect(line.textContent).not.toMatch(/ước tính/i);
  });

  it("no planned value yet reads Juli: —; no change shows nothing", () => {
    render(<LifecycleBadge lifecycle={{ ...base, outside_changes: [{ ...seller, field: "price", value: "120000", planned: null }] }} />);
    expect(screen.getByTestId("lifecycle-outside").textContent).toContain("Giá");
    expect(screen.getByTestId("lifecycle-outside").textContent).toContain("Juli: —");
  });

  it("a card with no outside change has no line", () => {
    render(<LifecycleBadge lifecycle={base} />);
    expect(screen.queryByTestId("lifecycle-outside")).toBeNull();
  });
});
