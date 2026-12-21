// batch-1220-w3 ETL-G2 gap 4 (owner Q206 = R1, 2026-12-21): Shopee order lines follow Seller Centre's
// CONFIRMED basis. On get_one_order, `shipping_confirm_time > 0` = Shopee confirmed the order (capture
// 2026-12-21, two families of cancelled orders, status 5 both; status_ext does not separate them):
//   (a) confirmed, then cancelled: keeps paid_at on its placed day, as before;
//   (b) cancelled before confirmation: no paid_at (never a sale) and `extra.unconfirmed`, so the
//       backend clears a paid_at an earlier read stored (a NULL alone never clears one).
// Key names follow the capture; every id, time and amount is synthetic.
import { describe, expect, it } from "vitest";
import { mapOrderLines, trimOrderDetail } from "../src/platforms/shopee/orders-map";
import type { ReaderResponse } from "../src/platforms/shopee/reader";
import { gmt7DateStart } from "../src/core/time";

const NOW = Date.UTC(2026, 11, 21, 3, 0, 0);
const CREATED = gmt7DateStart("2026-11-20") + 9 * 3600;
const line = { amount: 1, order_price: "100000", item_id: 9001, model_id: 9101, item_model: { sku: "SKU-A1", model_id: 9101 } };

const detail = (sn: string, order: Record<string, unknown>): ReaderResponse => ({
  endpoint: "order_detail",
  url: "u",
  status: 200,
  body: trimOrderDetail({ code: 0, data: { order_id: Number(sn.replace(/\D/g, "")), order_sn: sn, create_time: CREATED, status: 5, order_items: [line], ...order } }),
  capturedAt: NOW,
  source: "replay",
  orderId: sn.replace(/\D/g, ""),
});

const rowOf = (r: ReaderResponse) => mapOrderLines([r], NOW).rows[0]!;

describe("gap 4: a cancelled Shopee order counts as a sale only when Shopee confirmed it", () => {
  it("get_one_order's shipping_confirm_time passes the allowlist", () => {
    const trimmed = trimOrderDetail({ code: 0, data: { order_sn: "SN1", shipping_confirm_time: CREATED + 60, buyer_address_name: "x" } }) as { data: Record<string, unknown> };
    expect(trimmed.data.shipping_confirm_time).toBe(CREATED + 60);
    expect(trimmed.data.buyer_address_name).toBeUndefined();
  });

  it("(a) confirmed, then cancelled: paid_at on its placed day, as before", () => {
    const row = rowOf(detail("SN2001", { status_info: { status: "Người mua hủy sau khi bạn nhấn Chuẩn bị hàng" }, shipping_confirm_time: CREATED + 60, is_buyercancel_toship: true }));
    expect(row.status).toBe("cancelled");
    expect(row.paid_at).toBe("2026-11-20T09:00:00");
    expect(row.extra).not.toHaveProperty("unconfirmed");
  });

  it("(b) cancelled before confirmation (buyer or Shopee system): no paid_at, marked unconfirmed", () => {
    for (const text of ["Đã hủy bởi Người mua", "Đã hủy tự động bởi hệ thống Shopee"]) {
      const row = rowOf(detail("SN2002", { status_info: { status: text } }));
      expect(row.status).toBe("cancelled");
      expect(row.paid_at).toBeUndefined();
      expect((row.extra as Record<string, unknown>).unconfirmed).toBe(true);
    }
    // a 0 is Shopee's "none"
    expect(rowOf(detail("SN2003", { status_info: { status: "Đã hủy bởi Người mua" }, shipping_confirm_time: 0 })).paid_at).toBeUndefined();
  });

  it("an order that is not cancelled keeps paid_at without a confirmation time (COD, not shipped yet)", () => {
    const row = rowOf(detail("SN2004", { status_info: { status: "Chờ lấy hàng" } }));
    expect(row.paid_at).toBe("2026-11-20T09:00:00");
    expect(row.extra).not.toHaveProperty("unconfirmed");
  });

  it("a card-list order (no get_one_order answer, so no confirmation key) is left as before", () => {
    const card: ReaderResponse = {
      endpoint: "order_cards",
      url: "u",
      status: 200,
      capturedAt: NOW,
      source: "replay",
      body: { code: 0, data: { list: [{ order_sn: "SN2005", order_id: 2005, create_time: CREATED, status: "Đã hủy", items: [{ item_id: 1, quantity: 1, original_price: 90_000, order_price: 90_000 }] }] } },
    };
    const row = mapOrderLines([card], NOW).rows[0]!;
    expect(row.status).toBe("cancelled");
    expect(row.paid_at).toBe("2026-11-20T09:00:00");
  });
});
