// batch-1204 T2 (T2-1, T2-2): the returns list (/portal/sale/returnrefundcancel) read from the page's own
// get_exceptional_case_list answer, BY DATE RANGE (owner #319). Shapes per the 04/12 + 05/12 captures (names
// and counts only); every value is synthetic. The Connector keeps ONLY order_sn, return_id,
// request_solution_text, display_refund_amount, header.status_text_key, entity_type and the two state
// fields of return_info: never buyer.*, product names or reasons.
import { describe, expect, it } from "vitest";
import { HELD_DATASETS, READER_DATASETS, READER_IDS, READERS_ACTIVE, FRESH_LANE_CAPS, RETURNS_MAX_PAGES } from "../src/platforms/shopee/config";
import { READER_ENDPOINTS, READER_PAGES, readerEndpointOf } from "../src/platforms/shopee/endpoints";
import { pollingWaitFor, type ReaderEnv, returnsRange, runReaderJob, trimCaptured } from "../src/platforms/shopee/reader";
import { mapReaderJob } from "../src/platforms/shopee/reader-map";
import { mapReturnList, RETURN_GOODS_ARRIVED, RETURN_GOODS_COMING, returnCombo, returnStatusOf, trimReturnList } from "../src/platforms/shopee/return-map";
import { Pacer } from "../src/platforms/shopee/runner";

const SC = "https://banhang.shopee.vn";
const NOW = Date.UTC(2026, 11, 5, 3, 0, 0);

interface Case {
  entity_type: number;
  order_sn: string;
  return_id?: string;
  solution: string;
  key: string;
  refund?: string;
  return_info?: Record<string, unknown>;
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
  ...(c.return_info ? { return_info: { reason: "SYNTHETIC_REASON", real_return_reason: "SYNTHETIC_REASON", return_channel_id: 1, ...c.return_info } } : {}),
  buyer: { portrait: "p", shop_id: 1, id: 2, name: "SYNTHETIC_BUYER_NAME" },
  product_items: [{ status: 5, amount: 1, product: { id: 7, name: "SYNTHETIC_PRODUCT", images: ["i"] } }],
});
// synthetic logistics codes (the capture did not record the real values): "T_ARRIVED" / "T_COMING"
const CASES: Case[] = [
  { entity_type: 1, order_sn: "SN-CANCEL", solution: "Hoan tien ngay", key: "request_refunded", refund: "100000" },
  { entity_type: 2, order_sn: "SN-RET-ARRIVED", return_id: "R1", solution: "Tra hang & Hoan tien", key: "request_refunded", refund: "250000", return_info: { status: "S1", logistics_status: "T_ARRIVED" } },
  { entity_type: 2, order_sn: "SN-RET-COMING", return_id: "R5", solution: "Tra hang & Hoan tien", key: "request_refunded", return_info: { status: "S1", logistics_status: "T_COMING" } },
  { entity_type: 2, order_sn: "SN-RET-UNSEEN", return_id: "R6", solution: "Tra hang & Hoan tien", key: "request_refunded", return_info: { status: "S1", logistics_status: "T_OTHER" } },
  { entity_type: 2, order_sn: "SN-IMMEDIATE", return_id: "R2", solution: "Hoan tien ngay", key: "request_refunded", refund: "90000", return_info: { status: "S1", logistics_status: "T_ARRIVED" } },
  { entity_type: 2, order_sn: "SN-WITHDRAWN", return_id: "R3", solution: "Tra hang & Hoan tien", key: "request_cancelled", return_info: { status: "S2" } },
  { entity_type: 2, order_sn: "SN-REJECTED", return_id: "R4", solution: "Tra hang & Hoan tien", key: "dispute_rejected", return_info: { status: "S3" } },
  { entity_type: 3, order_sn: "SN-BACK", solution: "Tra hang & Hoan tien", key: "validation", refund: "70000" },
  { entity_type: 3, order_sn: "SN-ENDED", solution: "Tra hang & Hoan tien", key: "request_period_ended" },
  { entity_type: 3, order_sn: "SN-E3-REFUNDED", solution: "Tra hang & Hoan tien", key: "request_refunded" },
  { entity_type: 4, order_sn: "SN-E4", solution: "Tra hang", key: "request_approved" },
];
const body = { code: 0, data: { exceptional_case_list: CASES.map(item), pagination_info: { total: 700 }, total: 700, request_token: "t" } };

describe("T2-2 status rule (owner #319: only what the meanings support; cross counts of the 05/12 capture)", () => {
  RETURN_GOODS_ARRIVED.add("T_ARRIVED");
  RETURN_GOODS_COMING.add("T_COMING");
  it("entity 1 = cancelled (612 rows)", () => expect(returnStatusOf(1, "Hoan tien ngay", "a.request_refunded")).toBe("cancelled"));
  it("entity 3 + validation = refunded_not_received (19 rows)", () => {
    expect(returnStatusOf(3, "Tra hang & Hoan tien", "a.validation")).toBe("refunded_not_received");
  });
  it("entity 2 + Tra hang & Hoan tien + request_refunded + return_info: the logistics state decides (20 rows)", () => {
    expect(returnStatusOf(2, "Tra hang & Hoan tien", "a.request_refunded", { logistics_status: "T_ARRIVED" })).toBe("returned");
    expect(returnStatusOf(2, "Tra hang & Hoan tien", "a.request_refunded", { logistics_status: "T_COMING" })).toBe("refunded_accepted");
    expect(returnStatusOf(2, "Tra hang & Hoan tien", "a.request_refunded", { logistics_status: "T_OTHER" })).toBe("unresolved");
    expect(returnStatusOf(2, "Tra hang & Hoan tien", "a.request_refunded")).toBe("unresolved");
  });
  it("a refund WITHOUT a return (Hoan tien ngay, entity 2, 13 rows) is never refunded_accepted: unresolved, whatever its logistics", () => {
    expect(returnStatusOf(2, "Hoan tien ngay", "a.request_refunded", { logistics_status: "T_COMING" })).toBe("unresolved");
    expect(returnStatusOf(2, "Hoan tien ngay", "a.request_refunded", { logistics_status: "T_ARRIVED" })).toBe("unresolved");
  });
  it("a withdrawn or rejected request ends without a refund: the order keeps its own status (6 + 2 + 1 rows)", () => {
    expect(returnStatusOf(2, "Tra hang & Hoan tien", "a.request_cancelled")).toBe("keeps_own");
    expect(returnStatusOf(2, "Tra hang & Hoan tien", "a.dispute_rejected")).toBe("keeps_own");
    expect(returnStatusOf(2, "Hoan tien ngay", "a.request_cancelled")).toBe("keeps_own");
  });
  it("what the meanings do not decide is an explicit unresolved: e3 period_ended (18) / refunded (8), e4 approved (1), unseen", () => {
    expect(returnStatusOf(3, "Tra hang & Hoan tien", "a.request_period_ended")).toBe("unresolved");
    expect(returnStatusOf(3, "Tra hang & Hoan tien", "a.request_refunded")).toBe("unresolved");
    expect(returnStatusOf(4, "Tra hang", "a.request_approved")).toBe("unresolved");
    expect(returnStatusOf(9, "x", "a.y")).toBe("unresolved");
    expect(returnStatusOf(undefined, undefined, undefined)).toBe("unresolved");
  });
  it("the combination key is stable and holds no free text", () => {
    expect(returnCombo(2, "Hoan tien ngay", "x.y.request_refunded")).toBe("2|hoan tien ngay|request_refunded");
  });
});

describe("T2-1 trim + map: no buyer data leaves the page", () => {
  it("the trim keeps only the allowlisted fields (return_info: its two state fields)", () => {
    const trimmed = JSON.stringify(trimReturnList(body));
    expect(trimmed).not.toMatch(/SYNTHETIC_BUYER_NAME|SYNTHETIC_PRODUCT|SYNTHETIC_REASON|portrait|buyer|product_items|request_reason|real_return_reason|return_channel_id/);
    expect(trimmed).toContain("SN-RET-ARRIVED");
    expect(trimmed).toContain("T_ARRIVED");
    expect(trimCaptured("return_list", body)).toEqual(trimReturnList(body));
  });
  it("maps one row per order with its status and combination, hashed id placeholder, refund amount, no buyer", () => {
    const mapped = mapReturnList([{ endpoint: "return_list", url: "u", status: 200, body: trimReturnList(body), capturedAt: NOW, source: "page" }], NOW);
    expect(mapped.dataset).toBe("order_returns");
    const rows = mapped.rows;
    expect(rows.map((r) => [r.__order_id__, r.status])).toEqual([
      ["SN-CANCEL", "cancelled"],
      ["SN-RET-ARRIVED", "returned"],
      ["SN-RET-COMING", "refunded_accepted"],
      ["SN-RET-UNSEEN", "unresolved"],
      ["SN-IMMEDIATE", "unresolved"],
      ["SN-WITHDRAWN", "keeps_own"],
      ["SN-REJECTED", "keeps_own"],
      ["SN-BACK", "refunded_not_received"],
      ["SN-ENDED", "unresolved"],
      ["SN-E3-REFUNDED", "unresolved"],
      ["SN-E4", "unresolved"],
    ]);
    expect(rows[1]).toMatchObject({ return_id: "R1", refund_amount: 250000, combo: "2|tra hang hoan tien|request_refunded" });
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
});

describe("T2-1 date-range paging (owner #319; page_number and the range are replayed from the capture's key names)", () => {
  const pageOf = (n: number, rows: number, total: number) => ({
    code: 0,
    data: {
      exceptional_case_list: Array.from({ length: rows }, (_, i) => item({ entity_type: 1, order_sn: `SN-${n}-${i}`, solution: "Hoan tien ngay", key: "request_refunded" })),
      pagination_info: { total },
    },
  });
  const envWith = (pages: Record<number, unknown>, sent: Record<string, unknown>[]): ReaderEnv => {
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
      template: (endpoint) => (endpoint === "return_list" ? { query: {}, body: { page_number: 1, page_size: 40, flow_tab: 1, create_time_range: { lower_value: null, upper_value: null } }, lastResponse: pageOf(1, 40, 700) } : undefined),
      waitFor: pollingWaitFor(sleep, () => clock),
      fetch: async (request) => {
        const sentBody = JSON.parse(String(request.body));
        sent.push(sentBody);
        expect(sentBody.flow_tab).toBe(1); // every other key replayed as the page sent it
        return { status: 200, text: async () => JSON.stringify(pages[sentBody.page_number] ?? pageOf(0, 0, 0)) } as never;
      },
    };
  };
  const pagesSent = (sent: Record<string, unknown>[]) => sent.map((b) => b.page_number);

  it("the window is the job's sinceDay (00:00 GMT+7) .. now, in epoch seconds", () => {
    expect(returnsRange(NOW, "2026-11-30")).toEqual({ lower_value: Date.UTC(2026, 10, 30) / 1000 - 7 * 3600, upper_value: NOW / 1000 });
    const dflt = returnsRange(NOW);
    expect(dflt.upper_value).toBe(NOW / 1000);
    expect(dflt.lower_value).toBeLessThan(dflt.upper_value - 29 * 86_400);
  });

  it("pages 1, 2, 3 ... inside the window until a short page; every request carries the range; answers are trimmed", async () => {
    const sent: Record<string, unknown>[] = [];
    const outcome = await runReaderJob({ id: "returns", sinceDay: "2026-11-30" }, envWith({ 1: pageOf(1, 40, 85), 2: pageOf(2, 40, 85), 3: pageOf(3, 5, 85) }, sent));
    expect(outcome.status).toBe("done");
    expect(outcome.detail).toBeUndefined();
    expect(pagesSent(sent)).toEqual([1, 2, 3]);
    expect(sent.every((b) => JSON.stringify(b.create_time_range) === JSON.stringify(returnsRange(NOW, "2026-11-30")))).toBe(true);
    expect(outcome.responses.length).toBe(3);
    expect(JSON.stringify(outcome.responses)).not.toMatch(/buyer|SYNTHETIC/);
    expect(mapReaderJob({ id: "returns" }, outcome.responses, NOW)[0]?.rows.length).toBe(85);
  });

  it("a short first page (a 30-day window holds ~12 requests) stops after one request; the stated total also stops", async () => {
    const sent: Record<string, unknown>[] = [];
    await runReaderJob({ id: "returns", sinceDay: "2026-11-05" }, envWith({ 1: pageOf(1, 12, 12) }, sent));
    expect(pagesSent(sent)).toEqual([1]);
    const sent2: Record<string, unknown>[] = [];
    await runReaderJob({ id: "returns", sinceDay: "2026-11-05" }, envWith({ 1: pageOf(1, 40, 40) }, sent2));
    expect(pagesSent(sent2)).toEqual([1]);
  });

  it("hitting the safety stop with a full page is REPORTED (partial:page_cap), never silent", async () => {
    const sent: Record<string, unknown>[] = [];
    const pages: Record<number, unknown> = {};
    for (let n = 1; n <= 30; n += 1) pages[n] = pageOf(n, 40, 5000);
    const outcome = await runReaderJob({ id: "returns", sinceDay: "2026-11-05" }, envWith(pages, sent));
    expect(sent.length).toBe(RETURNS_MAX_PAGES);
    expect(outcome.detail).toBe("partial:page_cap");
  });
});
