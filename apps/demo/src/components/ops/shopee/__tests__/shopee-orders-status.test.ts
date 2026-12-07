import { describe, expect, it } from "vitest";

import { ORDER_STATUS_LABEL, statusText } from "../shopee-orders-board";

describe("Đơn hàng status text", () => {
  it("shows an unknown status as a dash, never the raw word", () => {
    expect(statusText("unknown")).toBe("-");
    expect(ORDER_STATUS_LABEL.unknown).toBe("-");
  });

  it("keeps the known labels", () => {
    expect(statusText("delivered")).toBe("Đã giao");
    expect(statusText("in_transit")).toBe("Đang xử lý / vận chuyển");
  });
});
