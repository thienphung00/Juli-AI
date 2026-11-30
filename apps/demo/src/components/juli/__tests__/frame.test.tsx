/**
 * Owner #128 step 5 on the Chat page, laid out as the approved mock (#137, 30/11): a block with
 * column headers is a headed table whatever its row count; the details are folded under their
 * link ("Xem chi tiết"); the cards are cards linked to their card; the assumptions are one plain
 * line; no empty heading; the figures exactly as the backend formatted them ("ROAS x (Shopee:
 * y)"), never computed here; an unknown block kind shows its text. Fixtures are the backend's own
 * frame output (`frame-fixtures.json`, kept equal by tests/unit/analytics_agent/frames/test_frames.py).
 */
import { render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { JuliAgentEvent, JuliFrameBlock, JuliFrameData } from "@juli/contracts";
import { parseJuliEvent } from "@juli/contracts";

import { reduceAnswer } from "../../../lib/juli/reduce";
import * as F from "../../../lib/juli/fixtures";
import type { ChatMessage } from "../../../lib/juli/use-juli-chat";
import { MessagePair, type AnswerActions } from "../answer";
import { Frame, FrameBlock, TABLE_MIN_ROWS, blockText, cardRowHref } from "../frame";
import FIXTURES from "./frame-fixtures.json";

type Raw = { readonly type: "frame" } & JuliFrameData;
const ADS = FIXTURES["mock-ads"] as unknown as Raw;
const VOUCHER = FIXTURES["mock-voucher-plan"] as unknown as Raw;
const WEEK = FIXTURES["mock-week"] as unknown as Raw;
const ANALYSIS = FIXTURES["mock-voucher-analysis"] as unknown as Raw;
const NEXT = FIXTURES["frame-next-steps"] as unknown as Raw;

const block = (frame: Raw, name: string): JuliFrameBlock => {
  const b = frame.blocks.find((x) => x.name === name);
  if (!b) throw new Error(`no block ${name}`);
  return b;
};

function actions(): AnswerActions {
  return {
    platform: "shopee",
    templates: F.TEMPLATES,
    readOnly: false,
    cardStates: {},
    onSendCard: vi.fn(),
    onDismissCard: vi.fn(),
    onChoose: vi.fn(),
    onOther: vi.fn(),
    onTemplate: vi.fn(),
    onMore: vi.fn(),
    onRetry: vi.fn(),
    onAskAgain: vi.fn(),
  };
}

describe("frame blocks", () => {
  it("a headed block is a table with its header even with 2 rows; figures as the backend wrote them", () => {
    const b = block(ADS, "ads_main");
    expect(b.rows!.length).toBeLessThan(TABLE_MIN_ROWS);
    render(<FrameBlock block={b} />);
    const table = screen.getByRole("table");
    expect(within(table).getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["Chiến dịch", "ROAS", "Hoà vốn", "Lãi sau QC"]);
    for (const row of b.rows!) for (const cell of row) expect(within(table).getAllByText(cell).length).toBeGreaterThan(0);
  });

  it("no empty heading and no numbered title", () => {
    const { container } = render(<Frame frame={ADS} />);
    for (const h of Array.from(container.querySelectorAll("h4"))) {
      expect(h.textContent).not.toBe("");
      expect(h.textContent).not.toMatch(/^\d+\. /);
    }
  });

  it("ROAS x (Shopee: y) comes through untouched, and only where the backend wrote it", () => {
    render(<FrameBlock block={block(ADS, "ads_main")} />);
    expect(screen.getByText("4.26 (Shopee: 4.64)")).toBeTruthy();
    expect(screen.queryByText(/3\.48 \(Shopee/)).toBeNull();
  });

  it("the details are folded under their link, closed", () => {
    const { container } = render(<FrameBlock block={block(ADS, "ads_detail")} />);
    const details = container.querySelector("details");
    expect(details).not.toBeNull();
    expect(details!.open).toBe(false);
    expect(details!.querySelector("summary")!.textContent).toBe("Xem chi tiết");
    expect(within(details as HTMLElement).getByRole("table", { hidden: true })).toBeTruthy();
    const how = render(<FrameBlock block={block(VOUCHER, "vp_groups")} />).container.querySelector("summary");
    expect(how!.textContent).toBe("Xem cách tính");
  });

  it("the cards are cards linked to their card: a draft in the answer, an open card by code", () => {
    const { container } = render(<FrameBlock block={block(NEXT, "next_cards")} />);
    expect(container.querySelectorAll(".juli-frame__card")).toHaveLength(2);
    const links = screen.getAllByRole("link");
    expect(links[0]!.getAttribute("href")).toBe("#juli-card-d_x");
    expect(links[1]!.getAttribute("href")).toBe(cardRowHref("JC-0001-0002"));
    expect(cardRowHref(null)).toBeNull();
  });

  it("the voucher options are one card with its versions, an open card beside it", () => {
    render(<FrameBlock block={block(VOUCHER, "vp_cards")} />);
    expect(screen.getByText("Mã Giảm Giá · 2 phương án")).toBeTruthy();
    expect(screen.getByText("Nháp · A / B")).toBeTruthy();
    expect(screen.getByRole("link", { name: "JC-0000-0290" }).getAttribute("href")).toBe(cardRowHref("JC-0000-0290"));
  });

  it("the assumptions are one plain line", () => {
    const b = block(VOUCHER, "assumption_line");
    const { container } = render(<FrameBlock block={b} />);
    expect(container.querySelector("details")).toBeNull();
    expect(container.textContent).toBe(b.lines!.join(" "));
  });

  it("the voucher analysis shows only the columns with figures", () => {
    render(<FrameBlock block={block(ANALYSIS, "va_main")} />);
    expect(screen.getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["Mã", "Ngày", "Lượt dùng"]);
    expect(screen.queryByText("100.0 % GMV")).toBeNull();
  });

  it("the week is the shop picture, not the ads table", () => {
    const { container } = render(<Frame frame={WEEK} />);
    expect(container.querySelector('[data-frame="week"]')).not.toBeNull();
    expect(screen.getAllByRole("columnheader").map((h) => h.textContent)).toContain("Tuần trước");
  });

  it("an unknown block kind falls back to its text", () => {
    const odd: JuliFrameBlock = { name: "new_one", kind: "sparkline", title: "Mới", rows: [["A", "1,000 đ"]], lines: ["Dòng"], note: "Ghi chú" };
    expect(blockText(odd)).toEqual(["A · 1,000 đ", "Dòng", "Ghi chú"]);
    const { container } = render(<FrameBlock block={odd} />);
    expect(container.querySelector('[data-kind="unknown"]')).not.toBeNull();
    expect(screen.getByText("A · 1,000 đ")).toBeTruthy();
  });

  it("no client arithmetic: every rendered figure is a string of the block", () => {
    for (const fr of [VOUCHER, ADS, WEEK, ANALYSIS]) {
      const { container, unmount } = render(<Frame frame={fr} />);
      const all = fr.blocks.flatMap((b) => [b.title, b.fold ?? "", ...(b.columns ?? []), ...(b.rows ?? []).flat(), ...(b.lines ?? []), b.note ?? ""]).join("\n");
      const cells = Array.from(container.querySelectorAll("td, th, li, p, summary")).map((e) => e.textContent ?? "");
      for (const n of cells.flatMap((c) => c.match(/[+−-]?\d[\d.,]*\s?(đ|%)/g) ?? [])) expect(all).toContain(n);
      unmount();
    }
  });

  it("the full frames render the same (snapshot)", () => {
    expect(render(<Frame frame={ADS} />).container.innerHTML).toMatchSnapshot("ads");
    expect(render(<Frame frame={VOUCHER} />).container.innerHTML).toMatchSnapshot("voucher_plan");
  });
});

describe("frame event", () => {
  it("is a known event type and the reducer keeps it on its block", () => {
    const ev = parseJuliEvent(ADS);
    expect(ev?.type).toBe("frame");
    const view = reduceAnswer([ev as JuliAgentEvent]);
    expect(view.blocks[0]!.frame?.frame).toBe("ads");
  });

  it("a kept result is never an event of the page", () => {
    expect(parseJuliEvent({ type: "kept", kept: { topic: "ads" } })).toBeNull();
  });

  it("the answer shows the frame in place of the raw data tables", () => {
    const events: JuliAgentEvent[] = [
      { type: "restated", data: { text_vi: "Đang tìm hiểu: tối ưu quảng cáo" } },
      {
        type: "data_answer",
        data: { kind: "top_products", title_vi: "Hiệu quả từng chiến dịch", window_vi: "x", fresh_vi: "y", rows: [{ label_vi: "Nhóm A", value_vi: "Lãi" }] },
      },
      parseJuliEvent(ADS) as JuliAgentEvent,
      { type: "done", data: { stop_reasons: ["data_answer"] } },
    ];
    const msg: ChatMessage = { id: "m1", question: "tối ưu quảng cáo", events, status: "done", reconnecting: false };
    const { container } = render(<MessagePair message={msg} isLast actions={actions()} />);
    expect(container.querySelector('[data-frame="ads"]')).not.toBeNull();
    expect(screen.queryByText("Hiệu quả từng chiến dịch")).toBeNull();
  });
});
