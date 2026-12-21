// @vitest-environment jsdom
// batch-1220-w3 ETL-G2 gap 8: the shop voucher of an order lands BEFORE its settlement.
// The order page shows "Thanh toán của Người Mua › Mã giảm giá của Shop" while the order is still in
// transit (capture 2026-12-21, view only; order-level; VND with "." thousands). The Connector reads
// that block for in-transit orders (one page each, at most BUYER_VOUCHER_MAX_PER_RUN a run, after
// every income / SKU read) and for completed orders whose income is not final yet, and posts it as
// an order_income row carrying ONLY the buyer vouchers (no payout, no fee). A missing block never
// blocks anything: the order is dropped from the queue (its completion read gets the block again).
// Structure and labels follow the capture; every amount and id is synthetic.
import { describe, expect, it } from "vitest";
import { RAW_ORDER_ID } from "../src/platforms/shopee/affiliate-map";
import { ReaderScheduler, type SchedulerDeps, incomePicks, jobOutcome, orderPageJob, withBuyerReads } from "../src/platforms/shopee/background/scheduler";
import type { IncomeQueued } from "../src/platforms/shopee/background/state";
import { BUYER_VOUCHER_MAX_PER_RUN } from "../src/platforms/shopee/config";
import { buyerItemsIn, incomeItemsIn, pageItemsIn } from "../src/platforms/shopee/order-page-dom";
import { buyerVoucherOrders, incomeReadIds, mapOrderIncome, trimOrderDetail } from "../src/platforms/shopee/orders-map";
import { mapReaderJob } from "../src/platforms/shopee/reader-map";
import { BUYER_NOT_SHOWN, pollingWaitFor, type ReaderEnv, type ReaderResponse, runReaderJob } from "../src/platforms/shopee/reader";
import { Pacer } from "../src/platforms/shopee/runner";

const SC = "https://banhang.shopee.vn";
const NOW = Date.UTC(2026, 11, 21, 3, 0, 0);

const productLine = `
  <div class="product-item product">
    <div class="product-detail">
      <div class="product-name">Sản phẩm mẫu</div>
      <div class="product-meta"><div>Phân loại: Xanh</div><div>SKU phân loại: SKU-1</div></div>
    </div>
    <div class="price">₫100.000</div><div class="qty">1</div><div class="subtotal">₫100.000</div>
  </div>`;
const incomeRow = (label: string, value: string) =>
  `<div class="income-item"><div class="income-label"><div class="income-label-text">${label}</div></div><div class="income-value">${value}</div></div>`;
/** An in-transit order page: income rows without "Doanh Thu Đơn Hàng" (an estimate), the buyer block. */
function inTransitPage(buyerRows: [string, string][]): Document {
  document.body.innerHTML = `
    ${productLine}
    <div class="income-container">
      ${incomeRow("Giá sản phẩm", "₫100.000")}
      ${incomeRow("Phí cố định", "-₫10.000")}
      ${incomeRow("Doanh thu ước tính", "₫90.000")}
    </div>
    <div class="buyer-payment">
      <div class="title"><span>Thanh toán của Người Mua</span></div>
      <div class="row"><span>Tổng tiền sản phẩm</span><span>₫100.000</span></div>
      ${buyerRows.map(([label, value]) => `<div class="row"><span>${label}</span><span>${value}</span></div>`).join("")}
      <div class="row"><span>Tổng tiền Thanh toán</span><span>₫80.000</span></div>
    </div>`;
  return document;
}

function envFor(doc: Document): ReaderEnv {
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
    template: () => undefined,
    waitFor: pollingWaitFor(sleep, () => clock),
    fetch: async () => {
      throw new Error("nothing is requested");
    },
    orderPageIncome: () => incomeItemsIn(doc),
    orderPageItems: () => pageItemsIn(doc),
    orderPageBuyer: () => buyerItemsIn(doc),
  };
}

const detail = (sn: string, status: string, extra: Record<string, unknown> = {}): ReaderResponse => ({
  endpoint: "order_detail",
  url: "u",
  status: 200,
  capturedAt: NOW,
  source: "replay",
  body: trimOrderDetail({ code: 0, data: { order_sn: sn, order_id: Number(sn.replace(/\D/g, "")), status_info: { status }, create_time: Math.floor(NOW / 1000) - 86_400, ...extra } }),
});

describe("gap 8: which orders are read for their buyer block", () => {
  it("in-transit orders are; unpaid, cancelled and completed ones are not", () => {
    const picks = buyerVoucherOrders([
      detail("SN1001", "Đang giao"),
      detail("SN1002", "Chờ lấy hàng"),
      detail("SN1003", "Chờ thanh toán"),
      detail("SN1004", "Đã hủy"),
      detail("SN1005", "Hoàn thành", { complete_time: Math.floor(NOW / 1000) }),
    ]);
    expect(picks.map((o) => o.sn)).toEqual(["SN1001", "SN1002"]);
    expect(picks[0]).toEqual({ id: "1001", sn: "SN1001" });
  });

  it("they join the queue after every income / SKU order, for the buyer block only, capped per run", () => {
    const queue: IncomeQueued[] = [{ id: "9", completedAt: 1 }];
    const many = Array.from({ length: BUYER_VOUCHER_MAX_PER_RUN + 5 }, (_, i) => ({ id: String(100 + i) }));
    const out = withBuyerReads(queue, [{ id: "9" }, ...many], NOW);
    expect(out[0]).toEqual({ id: "9", completedAt: 1 });
    expect(out.length).toBe(1 + BUYER_VOUCHER_MAX_PER_RUN);
    expect(out[1]).toEqual({ id: "100", completedAt: NOW, income: false, buyer: true });
    expect(orderPageJob({ id: "order_income" }, out[1]!)).toEqual({ id: "order_income", orderIds: ["100"], orderSns: [""], incomeFor: [false], fixBodies: [null], buyerFor: [true] });
  });

  it("a day's reads take every income / SKU order before any buyer-only one", () => {
    const queue: IncomeQueued[] = [
      { id: "b1", completedAt: 1, income: false, buyer: true },
      { id: "i1", completedAt: 2 },
      { id: "b2", completedAt: 3, income: false, buyer: true },
      { id: "f1", completedAt: 4, income: false, fix: { a: 1 } },
    ];
    expect(incomePicks(queue, 3).map((o) => o.id)).toEqual(["i1", "f1", "b1"]);
  });
});

describe("gap 8: the buyer block posts before settlement", () => {
  const job = { id: "order_income" as const, orderIds: ["1001"], orderSns: ["SN1001"], incomeFor: [false], fixBodies: [null], buyerFor: [true] };

  it("an in-transit page posts only the buyer vouchers (VND, '.' thousands): no payout, no fee", async () => {
    const doc = inTransitPage([["Mã giảm giá của Shop", "-₫12.345"], ["Shopee Voucher", "-₫5.000"]]);
    const outcome = await runReaderJob(job, envFor(doc));
    expect(outcome.status).toBe("done");
    expect(outcome.responses.map((r) => r.endpoint)).toEqual(["order_income_components"]);
    const [income] = mapReaderJob(job, outcome.responses, NOW);
    expect(income!.dataset).toBe("order_income");
    expect(income!.rows).toEqual([{ [RAW_ORDER_ID]: "SN1001", order_shop_voucher: 12345, order_platform_voucher: 5000 }]);
    // never an income read: the order's income is still asked for at its completion
    expect(incomeReadIds(outcome.responses).size).toBe(0);
  });

  it("a completed page whose income is not final yet still posts its buyer vouchers, and only them", async () => {
    const doc = inTransitPage([["Mã giảm giá của Shop", "-₫12.345"]]);
    const outcome = await runReaderJob({ ...job, incomeFor: [true], buyerFor: [false] }, envFor(doc));
    const rows = mapOrderIncome(outcome.responses, NOW).rows;
    expect(rows).toEqual([{ [RAW_ORDER_ID]: "SN1001", order_shop_voucher: 12345 }]);
    expect(incomeReadIds(outcome.responses).size).toBe(0);
  });

  it("a final page posts its income with the buyer block as before (one row)", async () => {
    document.body.innerHTML = "";
    const doc = inTransitPage([["Mã giảm giá của Shop", "-₫12.345"]]);
    doc.querySelector(".income-container")!.insertAdjacentHTML("beforeend", incomeRow("Doanh Thu Đơn Hàng", "₫80.000"));
    const outcome = await runReaderJob({ ...job, incomeFor: [true], buyerFor: [false] }, envFor(doc));
    const rows = mapOrderIncome(outcome.responses, NOW).rows;
    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatchObject({ payout: 80000, order_shop_voucher: 12345 });
  });
});

describe("gap 8: a missing buyer block never blocks the order sync", () => {
  const job = { id: "order_income" as const, orderIds: ["1001"], orderSns: ["SN1001"], incomeFor: [false], fixBodies: [null], buyerFor: [true] };

  it("the page read ends done with a note and posts nothing", async () => {
    const doc = inTransitPage([]);
    const outcome = await runReaderJob(job, envFor(doc));
    expect(outcome.status).toBe("done");
    expect(outcome.detail).toBe(BUYER_NOT_SHOWN);
    expect(outcome.responses).toEqual([]);
    expect(jobOutcome("order_income", {}, "", BUYER_NOT_SHOWN, outcome.responses)).toBe(`done|${BUYER_NOT_SHOWN}`);
  });

  it("a buyer-only order leaves the queue after its one read, answered or not; the others are untouched", () => {
    const scheduler = new ReaderScheduler({ now: () => NOW } as unknown as SchedulerDeps);
    const queue: IncomeQueued[] = [
      { id: "1001", completedAt: NOW, income: false, buyer: true },
      { id: "1002", completedAt: NOW, income: false, buyer: true },
      { id: "7", completedAt: 1 },
    ];
    const state = (sent: string, responses: ReaderResponse[]) =>
      (scheduler as unknown as { shopReaderState: (...a: unknown[]) => { incomeQueue?: IncomeQueued[] } }).shopReaderState(
        { adsDone: [], incomeQueue: queue },
        { day: "2026-12-21" },
        { id: "order_income", orderIds: [sent], buyerFor: [true], incomeFor: [false] },
        responses.length > 0 ? { order_income: "posted" } : {},
        responses,
        "s1",
        true,
        responses.length > 0 ? "" : BUYER_NOT_SHOWN,
      ).incomeQueue!.map((o) => o.id);
    expect(state("1001", [])).toEqual(["1002", "7"]);
    const answered: ReaderResponse = { endpoint: "order_income_components", url: "u", status: 200, capturedAt: NOW, source: "page", orderId: "1002", body: { code: 0, data: { items: [], buyer_items: [{ name: "Mã giảm giá của Shop", amount: -1000 }] } } };
    expect(state("1002", [answered])).toEqual(["1001", "7"]);
  });

  it("a completed order whose page posted only its buyer block is not counted as a failed income read", () => {
    const scheduler = new ReaderScheduler({ now: () => NOW } as unknown as SchedulerDeps);
    const buyerOnly: ReaderResponse = { endpoint: "order_income_components", url: "u", status: 200, capturedAt: NOW, source: "page", orderId: "7", body: { code: 0, data: { items: [], buyer_items: [{ name: "Mã giảm giá của Shop", amount: -1000 }] } } };
    const out = (scheduler as unknown as { shopReaderState: (...a: unknown[]) => { incomeQueue?: IncomeQueued[] } }).shopReaderState(
      { adsDone: [], incomeQueue: [{ id: "7", completedAt: 1 }] },
      { day: "2026-12-21" },
      { id: "order_income", orderIds: ["7"], incomeFor: [true] },
      { order_income: "posted" },
      [buyerOnly],
      "s1",
      true,
      "income_final_not_shown:3",
    );
    expect(out.incomeQueue).toEqual([{ id: "7", completedAt: 1 }]);
  });
});

describe("gap 8 (verifier finding 1): an in-transit order is read for its buyer block once over its life", () => {
  const inTransit = (sn: string): ReaderResponse => detail(sn, "Đang giao");
  const ordersRun = (scheduler: ReaderScheduler, sched: Record<string, unknown>, responses: ReaderResponse[]) =>
    (scheduler as unknown as { shopReaderState: (...a: unknown[]) => Record<string, unknown> }).shopReaderState(
      { adsDone: [], incomeSince: NOW - 1000, ...sched },
      { day: "2026-12-21" },
      { id: "orders" },
      { order_lines: "posted" },
      responses,
      "s1",
      true,
      "",
    );
  const incomeRun = (scheduler: ReaderScheduler, sched: Record<string, unknown>, sent: string) =>
    (scheduler as unknown as { shopReaderState: (...a: unknown[]) => Record<string, unknown> }).shopReaderState(
      { adsDone: [], ...sched },
      { day: "2026-12-21" },
      { id: "order_income", orderIds: [sent], buyerFor: [true], incomeFor: [false] },
      {},
      [],
      "s1",
      true,
      BUYER_NOT_SHOWN,
    );

  it("an order still in transit on the next orders run is not queued again", () => {
    const scheduler = new ReaderScheduler({ now: () => NOW } as unknown as SchedulerDeps);
    const first = ordersRun(scheduler, {}, [inTransit("SN1001")]);
    expect((first.incomeQueue as IncomeQueued[]).map((o) => o.id)).toEqual(["1001"]);
    // its one page read (block shown or not) records it and drops it from the queue
    const read = incomeRun(scheduler, { incomeQueue: first.incomeQueue }, "1001");
    expect(read.incomeQueue).toEqual([]);
    // the next orders run sees the same order, still in transit (3-day overlap): not queued again
    const second = ordersRun(scheduler, { incomeQueue: read.incomeQueue, buyerRead: read.buyerRead }, [inTransit("SN1001"), inTransit("SN1002")]);
    expect((second.incomeQueue as IncomeQueued[]).map((o) => o.id)).toEqual(["1002"]);
  });

  it("the record ages out with the orders window and is bounded in size", () => {
    const scheduler = new ReaderScheduler({ now: () => NOW } as unknown as SchedulerDeps);
    const old = { id: "1001", at: NOW - 31 * 86_400_000 };
    const read = incomeRun(scheduler, { incomeQueue: [{ id: "1003", completedAt: NOW, income: false, buyer: true }], buyerRead: [old] }, "1003");
    expect(read.buyerRead).toEqual([{ id: "1003", at: NOW }]);
    const many = Array.from({ length: 700 }, (_, i) => ({ id: String(5000 + i), at: NOW }));
    const capped = incomeRun(scheduler, { incomeQueue: [{ id: "1003", completedAt: NOW, income: false, buyer: true }], buyerRead: many }, "1003");
    expect((capped.buyerRead as unknown[]).length).toBeLessThanOrEqual(600);
    expect((capped.buyerRead as { id: string }[]).at(-1)!.id).toBe("1003");
  });
});
