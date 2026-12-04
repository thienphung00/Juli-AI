// batch-1204 T2 (T2-1, T2-2): the returns list (/portal/sale/returnrefundcancel) read from the page's own
// get_exceptional_case_list answer. Shapes per the 04/12 capture (names only); every value is synthetic.
// The Connector keeps ONLY order_sn, return_id, request_solution_text, display_refund_amount,
// header.status_text_key and entity_type: never buyer.* or the product names.
import { describe, expect, it } from "vitest";
import { HELD_DATASETS, READER_DATASETS, RETURNS_MAX_PAGES, READER_IDS, READERS_ACTIVE, FRESH_LANE_CAPS } from "../src/platforms/shopee/config";
import { READER_ENDPOINTS, READER_PAGES, readerEndpointOf } from "../src/platforms/shopee/endpoints";
import { pollingWaitFor, type ReaderEnv, runReaderJob, trimCaptured } from "../src/platforms/shopee/reader";
import { mapReaderJob } from "../src/platforms/shopee/reader-map";
import { mapReturnList, returnStatusOf, trimReturnList } from "../src/platforms/shopee/return-map";
import { Pacer } from "../src/platforms/shopee/runner";

const SC = "https://banhang.shopee.vn";
const NOW = Date.UTC(2026, 11, 4, 3, 0, 0);

interface Case {
  entity_type: number;
  order_sn: string;
  return_id?: string;
  solution: string;
  key: string;
  refund?: string;
}
const item = (c: Case) => ({
  entity_type: c.entity_type,
  order_id: 111,
  order_sn: c.order_sn,
  ...(c.return_id ? { return_id: c.return_id } : {}),
  display_refund_amount: c.refund ?? "0",
  display_compensation_amount: "0",
  request_solution_text: c.solution,
  request_reason_text: "synthetic reason",
  rr_request_type: 0,
  header: { status_text_key: `x.${c.key}`, status_text: "synthetic", hint_text: "synthetic" },
  buyer: { portrait: "p", shop_id: 1, id: 2, name: "SYNTHETIC_BUYER_NAME" },
  product_items: [{ status: 5, amount: 1, product: { id: 7, name: "SYNTHETIC_PRODUCT", images: ["i"] } }],
});
const CASES: Case[] = [
  { entity_type: 1, order_sn: "SN-CANCEL", solution: "Hoan tien ngay", key: "request_refunded", refund: "100000" },
  { entity_type: 2, order_sn: "SN-RETURNED", return_id: "R1", solution: "Tra hang & Hoan tien", key: "request_refunded", refund: "250000" },
  { entity_type: 2, order_sn: "SN-IMMEDIATE", return_id: "R2", solution: "Hoan tien ngay", key: "request_refunded", refund: "90000" },
  { entity_type: 2, order_sn: "SN-WITHDRAWN", return_id: "R3", solution: "Tra hang & Hoan tien", key: "request_cancelled" },
  { entity_type: 2, order_sn: "SN-REJECTED", return_id: "R4", solution: "Tra hang & Hoan tien", key: "dispute_rejected" },
  { entity_type: 3, order_sn: "SN-BACK", solution: "Tra hang & Hoan tien", key: "validation", refund: "70000" },
  { entity_type: 3, order_sn: "SN-ENDED", solution: "Tra hang & Hoan tien", key: "request_period_ended" },
  { entity_type: 4, order_sn: "SN-BACK4", solution: "Tra hang", key: "validation" },
];
const body = { code: 0, data: { exceptional_case_list: CASES.map(item), pagination_info: { total: 700 }, total: 700, request_token: "t" } };

describe("T2-2 status rule (owner 04/12: every combination explicit; capture tab-level counts)", () => {
  it("entity 1 = cancelled", () => expect(returnStatusOf(1, "Hoan tien ngay", "a.request_refunded")).toBe("cancelled"));
  it("entity 2 + Tra hang & Hoan tien + request_refunded = returned", () =>
    expect(returnStatusOf(2, "Tra hang & Hoan tien", "a.request_refunded")).toBe("returned"));
  it("entity 2 + Hoan tien ngay + request_refunded = refunded_accepted (refund granted, no goods back); return_id alone is not a return", () =>
    expect(returnStatusOf(2, "Hoan tien ngay", "a.request_refunded")).toBe("refunded_accepted"));
  it("entity 3 and 4 + validation = refunded_not_received", () => {
    expect(returnStatusOf(3, "Tra hang & Hoan tien", "a.validation")).toBe("refunded_not_received");
    expect(returnStatusOf(4, "Tra hang", "a.validation")).toBe("refunded_not_received");
  });
  it("a withdrawn or rejected request ends without a refund: the order keeps its own status", () => {
    expect(returnStatusOf(2, "Tra hang & Hoan tien", "a.request_cancelled")).toBe("keeps_own");
    expect(returnStatusOf(2, "Tra hang & Hoan tien", "a.dispute_rejected")).toBe("keeps_own");
    expect(returnStatusOf(2, "Hoan tien ngay", "a.request_cancelled")).toBe("keeps_own");
  });
  it("what the capture cannot decide is an explicit unresolved, never null, never in_transit", () => {
    expect(returnStatusOf(3, "Tra hang & Hoan tien", "a.request_period_ended")).toBe("unresolved");
    expect(returnStatusOf(3, "Tra hang & Hoan tien", "a.request_refunded")).toBe("unresolved");
    expect(returnStatusOf(4, "Tra hang", "a.request_approved")).toBe("unresolved");
    expect(returnStatusOf(9, "x", "a.y")).toBe("unresolved");
    expect(returnStatusOf(undefined, undefined, undefined)).toBe("unresolved");
  });
});

describe("T2-1 trim + map: no buyer data leaves the page", () => {
  it("the trim keeps only the six fields", () => {
    const trimmed = JSON.stringify(trimReturnList(body));
    expect(trimmed).not.toMatch(/SYNTHETIC_BUYER_NAME|SYNTHETIC_PRODUCT|portrait|buyer|product_items|request_reason/);
    expect(trimmed).toContain("SN-RETURNED");
    expect(trimCaptured("return_list", body)).toEqual(trimReturnList(body));
  });
  it("maps one row per mapped status, hashed id placeholder, refund amount, no buyer", () => {
    const mapped = mapReturnList([{ endpoint: "return_list", url: "u", status: 200, body: trimReturnList(body), capturedAt: NOW, source: "page" }], NOW);
    expect(mapped.dataset).toBe("order_returns");
    const rows = mapped.rows;
    expect(rows.map((r) => [r.__order_id__, r.status])).toEqual([
      ["SN-CANCEL", "cancelled"],
      ["SN-RETURNED", "returned"],
      ["SN-IMMEDIATE", "refunded_accepted"],
      ["SN-WITHDRAWN", "keeps_own"],
      ["SN-REJECTED", "keeps_own"],
      ["SN-BACK", "refunded_not_received"],
      ["SN-ENDED", "unresolved"],
      ["SN-BACK4", "refunded_not_received"],
    ]);
    expect(rows[1]).toMatchObject({ return_id: "R1", refund_amount: 250000 });
    expect(JSON.stringify(rows)).not.toMatch(/buyer|SYNTHETIC/);
    expect(mapped.drift).toBeNull();
  });
  it("a list that cannot be found is drift, nothing is posted", () => {
    const mapped = mapReturnList([{ endpoint: "return_list", url: "u", status: 200, body: { code: 0, data: { other: [] } }, capturedAt: NOW, source: "page" }], NOW);
    expect(mapped.rows).toEqual([]);
    expect(mapped.drift?.missing).toContain("exceptional_case_list");
  });
});

describe("T2-1 reader wiring (orders pattern)", () => {
  it("is registered everywhere the orders reader is", () => {
    expect(READER_IDS).toContain("returns");
    expect(READERS_ACTIVE.returns).toBe(true);
    expect(READER_DATASETS.returns).toEqual(["order_returns"]);
    expect(FRESH_LANE_CAPS.returns).toBeGreaterThan(0);
    expect(READER_PAGES.returns.path).toBe("/portal/sale/returnrefundcancel");
    expect(readerEndpointOf("POST", "/api/v4/seller_center/return/return_list/get_exceptional_case_list")).toBe("return_list");
    expect(READER_ENDPOINTS.return_list.capture).toBe(true);
  });
  it("the dataset is accepted by the gateway (not held)", () => {
    expect(HELD_DATASETS.has("order_returns")).toBe(false);
  });
  it("runReaderJob keeps the page's own answer, trimmed, and mapReaderJob maps it", async () => {
    let clock = NOW;
    const sleep = async (ms: number) => {
      clock += ms;
    };
    const env: ReaderEnv = {
      origin: SC,
      pacer: new Pacer({ sleep, now: () => clock, random: () => 0 }),
      now: () => clock,
      session: () => ({}),
      hasSession: () => true,
      template: (endpoint) => (endpoint === "return_list" ? { query: {}, lastResponse: body } : undefined),
      waitFor: pollingWaitFor(sleep, () => clock),
      fetch: async () => {
        throw new Error("nothing is requested");
      },
    };
    const outcome = await runReaderJob({ id: "returns" }, env);
    expect(outcome.status).toBe("done");
    expect(JSON.stringify(outcome.responses)).not.toMatch(/buyer|SYNTHETIC/);
    const mapped = mapReaderJob({ id: "returns" }, outcome.responses, NOW);
    expect(mapped[0]?.rows.length).toBe(8);
  });
});

describe("T2-1 paging (page_number inferred from the capture's key name)", () => {
  const pageOf = (n: number, rows: number, total: number) => ({
    code: 0,
    data: {
      exceptional_case_list: Array.from({ length: rows }, (_, i) => item({ entity_type: 1, order_sn: `SN-${n}-${i}`, solution: "Hoan tien ngay", key: "request_refunded" })),
      pagination_info: { total },
    },
  });
  const envWith = (pages: Record<number, unknown>, sent: number[]): ReaderEnv => {
    let clock = NOW;
    const sleep = async (ms: number) => {
      clock += ms;
    };
    return {
      origin: SC,
      pacer: new Pacer({ sleep, now: () => clock, random: () => 0 }),
      now: () => clock,
      session: () => ({}),
      hasSession: () => true,
      template: (endpoint) => (endpoint === "return_list" ? { query: {}, body: { page_number: 1, page_size: 40, flow_tab: 1 }, lastResponse: pages[1] } : undefined),
      waitFor: pollingWaitFor(sleep, () => clock),
      fetch: async (request) => {
        const sentBody = JSON.parse(String(request.body));
        sent.push(sentBody.page_number);
        expect(sentBody.flow_tab).toBe(1); // every other key replayed as the page sent it
        return { status: 200, text: async () => JSON.stringify(pages[sentBody.page_number] ?? pageOf(0, 0, 0)) } as never;
      },
    };
  };

  it("replays page 2, 3 ... until a short page, every answer trimmed", async () => {
    const sent: number[] = [];
    const outcome = await runReaderJob({ id: "returns" }, envWith({ 1: pageOf(1, 40, 85), 2: pageOf(2, 40, 85), 3: pageOf(3, 5, 85) }, sent));
    expect(outcome.status).toBe("done");
    expect(sent).toEqual([2, 3]);
    expect(outcome.responses.length).toBe(3);
    expect(JSON.stringify(outcome.responses)).not.toMatch(/buyer|SYNTHETIC/);
    expect(mapReaderJob({ id: "returns" }, outcome.responses, NOW)[0]?.rows.length).toBe(85);
  });

  it("a short first page sends nothing; the stated total also stops the paging", async () => {
    const sent: number[] = [];
    await runReaderJob({ id: "returns" }, envWith({ 1: pageOf(1, 7, 7) }, sent));
    expect(sent).toEqual([]);
    const sent2: number[] = [];
    await runReaderJob({ id: "returns" }, envWith({ 1: pageOf(1, 40, 40) }, sent2));
    expect(sent2).toEqual([]);
  });

  it("never reads more than RETURNS_MAX_PAGES pages", async () => {
    const sent: number[] = [];
    const pages: Record<number, unknown> = {};
    for (let n = 1; n <= 30; n += 1) pages[n] = pageOf(n, 40, 5000);
    await runReaderJob({ id: "returns" }, envWith(pages, sent));
    expect(sent.length).toBe(RETURNS_MAX_PAGES - 1);
  });
});
