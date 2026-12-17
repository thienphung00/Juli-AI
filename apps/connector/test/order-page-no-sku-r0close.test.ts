// @vitest-environment jsdom
// B10-shopee-order-income-unmatched: Ops showed order_income "0_rows:page_lines_unmatched:page_1:answer_1". With one
// plain line on each side the only failing path is a page line that shows no "SKU phân loại" (a product listed
// without a SKU): the page states the line has none, so waiting for later reads (PAGE_FIX_MAX_FAILS) cannot name it.
// Made-up ids and values; DOM classes from the 2026-11-23 capture (order-page-dom.ts).
import { describe, expect, it } from "vitest";
import { pageItemsIn } from "../src/platforms/shopee/order-page-dom";
import { mapOrderLines, trimOrderDetail } from "../src/platforms/shopee/orders-map";
import { pollingWaitFor, type ReaderEnv, runReaderJob } from "../src/platforms/shopee/reader";
import { Pacer } from "../src/platforms/shopee/runner";

const SC = "https://banhang.shopee.vn";
const NOW = Date.UTC(2026, 11, 11, 3, 0, 0);

const line = (meta: string, qty = `<div class="qty">1</div>`, total = `<div class="subtotal">₫100.000</div>`) => `
  <div class="product-item product">
    <div class="product-detail"><div class="product-name">Sản phẩm mẫu</div><div class="product-meta">${meta}</div></div>
    <div class="price">₫100.000</div>${qty}${total}
  </div>`;

function page(html: string): Document {
  document.body.innerHTML = html;
  return document;
}

/** A plain one-line get_one_order answer whose line names no SKU. */
function plainAnswer(): unknown {
  return trimOrderDetail({
    code: 0,
    data: {
      order_id: 7001,
      order_sn: "261211PLAIN001",
      status_info: { status: "Hoàn thành" },
      create_time: Math.floor(NOW / 1000) - 86_400,
      complete_time: Math.floor(NOW / 1000),
      order_items: [{ amount: 1, order_price: "100000", item_id: 501, model_id: 0 }],
    },
  });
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
    orderPageIncome: () => [],
    orderPageItems: () => pageItemsIn(doc),
  } as ReaderEnv;
}

const job = { id: "order_income" as const, orderIds: ["7001"], orderSns: [""], incomeFor: [false], fixBodies: [plainAnswer()], fixLast: [false] };

describe("an order line the page shows without a SKU (B10-shopee-order-income-unmatched)", () => {
  it("is posted on the first read without a SKU, never a made-up one, and not read again", async () => {
    const outcome = await runReaderJob(job, envFor(page(line(`<div>Phân loại: Mặc định</div>`))));
    expect(outcome.detail).toBe("page_lines_given_up");
    const rows = mapOrderLines(outcome.responses, NOW).rows;
    expect(rows).toHaveLength(1);
    expect(rows[0]?.variation_sku ?? null).toBeNull();
    expect(rows[0]?.sku ?? null).toBeNull();
  });

  it("a page line still drawing (no quantity or total yet) is not taken as 'no SKU'", async () => {
    const outcome = await runReaderJob(job, envFor(page(line(`<div>Phân loại: Mặc định</div>`, "", ""))));
    expect(outcome.responses).toEqual([]);
    expect(outcome.detail).toBe("page_lines_unmatched:page_1:answer_1");
  });

  it("a page line that shows its SKU still names the line", async () => {
    const outcome = await runReaderJob(job, envFor(page(line(`<div>Phân loại: Mặc định</div><div>SKU phân loại: SKU-A1</div>`))));
    expect(outcome.detail).toBeUndefined();
    expect(mapOrderLines(outcome.responses, NOW).rows[0]?.variation_sku).toBe("SKU-A1");
  });
});
