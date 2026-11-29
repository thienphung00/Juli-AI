/**
 * Owner #128 step 5 on the Chat page: the `frame` event renders the backend's blocks: a table
 * from 3 rows, bullets below; the card list linked to its cards; the assumptions folded; the
 * figures exactly as the backend formatted them ("ROAS x (Shopee: y)"), never computed here;
 * an unknown block kind shows its text. Fixtures are the backend's own frame output
 * (`frame-fixtures.json`, kept equal by tests/unit/analytics_agent/frames/test_frames.py).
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
const ADS = FIXTURES["frame-ads-full"] as unknown as Raw;
const VOUCHER = FIXTURES["frame-voucher-plan-full"] as unknown as Raw;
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
  it("a block of 3+ rows is a table with its header; figures as the backend wrote them", () => {
    const b = block(ADS, "ads_profit");
    expect(b.rows!.length).toBeLessThan(TABLE_MIN_ROWS); // 2 campaigns: bullets
    const facts = block(VOUCHER, "voucher_facts");
    expect(facts.rows!.length).toBeGreaterThanOrEqual(TABLE_MIN_ROWS);
    render(<FrameBlock block={facts} />);
    const table = screen.getByRole("table");
    for (const row of facts.rows!) for (const cell of row) expect(within(table).getAllByText(cell).length).toBeGreaterThan(0);
  });

  it("fewer than 3 rows read as bullets", () => {
    const b = block(ADS, "ads_roas");
    render(<FrameBlock block={b} />);
    expect(screen.queryByRole("table")).toBeNull();
    expect(screen.getAllByRole("listitem")).toHaveLength(b.rows!.length);
  });

  it("ROAS x (Shopee: y) comes through untouched, and only where the backend wrote it", () => {
    render(<FrameBlock block={block(ADS, "ads_roas")} />);
    expect(screen.getByText(/3\.99 \(Shopee: 5\.81\)/)).toBeTruthy();
    expect(screen.queryByText(/1\.80 \(Shopee/)).toBeNull();
  });

  it("the card list links each row to its card: a draft in the answer, an open card by code", () => {
    render(<FrameBlock block={block(NEXT, "next_steps")} />);
    const links = screen.getAllByRole("link");
    expect(links[0]!.getAttribute("href")).toBe("#juli-card-d_x");
    expect(links[1]!.getAttribute("href")).toBe(cardRowHref("JC-0001-0002"));
    expect(cardRowHref(null)).toBeNull();
  });

  it("the assumptions are folded", () => {
    const { container } = render(<FrameBlock block={block(VOUCHER, "assumptions")} />);
    const details = container.querySelector("details");
    expect(details).not.toBeNull();
    expect(details!.open).toBe(false);
    expect(details!.querySelector("summary")!.textContent).toContain("Giả định");
  });

  it("the slot sentence is one paragraph", () => {
    render(<FrameBlock block={block(ADS, "slot")} />);
    expect(screen.getByRole("heading", { name: "Vấn đề chính" })).toBeTruthy();
    expect(screen.getByText(/Nhóm B - Ít lượt bán đang lỗ/)).toBeTruthy();
  });

  it("an unknown block kind falls back to its text", () => {
    const odd: JuliFrameBlock = { name: "new_one", kind: "sparkline", title: "Mới", rows: [["A", "1,000 đ"]], lines: ["Dòng"], note: "Ghi chú" };
    expect(blockText(odd)).toEqual(["A · 1,000 đ", "Dòng", "Ghi chú"]);
    const { container } = render(<FrameBlock block={odd} />);
    expect(container.querySelector('[data-kind="unknown"]')).not.toBeNull();
    expect(screen.getByText("A · 1,000 đ")).toBeTruthy();
  });

  it("no client arithmetic: every rendered figure is a string of the block", () => {
    const { container } = render(<Frame frame={VOUCHER} />);
    const all = VOUCHER.blocks.flatMap((b) => [b.title, ...(b.columns ?? []), ...(b.rows ?? []).flat(), ...(b.lines ?? []), b.note ?? ""]).join("\n");
    const shown = container.textContent ?? "";
    for (const n of shown.match(/[+−-]?\d[\d.,]*\s?(đ|%)/g) ?? []) expect(all).toContain(n);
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
