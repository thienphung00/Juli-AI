import { render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { OpsShopConsent, WAITING_LANE_LABEL, problemLabel } from "../ops-contract-shop";

/**
 * B8 (M16, M18): every outcome head a Connector run reports gets a Vietnamese label, compound "a|b"
 * strings label each part, "Lỗi" shows its reason and day, and the orders-unread alert shows per reader.
 * The outcome strings are the ones the Connector (scheduler.ts) and the backend (reader_problems.py,
 * connector_state.py) emit.
 */

const TABLE: readonly (readonly [string, string])[] = [
  ["waiting_budget", "Chờ hạn mức"],
  ["waiting_lane", "Đủ lượt hôm nay"],
  ["done:order_lines=posted", "Đã gửi dữ liệu"],
  ["done:orders=posted,order_income=queued", "Đã gửi dữ liệu"],
  ["done:order_lines=empty", "Không có dữ liệu mới"],
  ["done:orders=rejected:period_too_long", "Juli từ chối dữ liệu"],
  ["done", "Đã đọc xong"],
  ["no_campaigns", "Chưa có chiến dịch"],
  ["no_group_campaigns", "Chưa có chiến dịch nhóm"],
  ["no_orders", "Chưa có đơn hoàn thành"],
  ["no_new_orders", "Không có đơn mới"],
  ["no_items", "Chưa có sản phẩm"],
  ["waiting_data", "Dữ liệu chưa sẵn sàng"],
  ["waiting_data:shop_totals", "Dữ liệu chưa sẵn sàng"],
  ["blocked:login", "Cần đăng nhập"],
  ["blocked:login_suspect", "Đăng nhập đáng ngờ, cần xác minh"],
  ["blocked:captcha", "Cần giải CAPTCHA"],
  ["blocked:password_recheck", "Cần nhập lại mật khẩu"],
  ["blocked:no_permission", "Không có quyền"],
  ["blocked:traffic_check", "Shopee yêu cầu xác minh lưu lượng"],
  ["blocked:something_new", "Cần xác minh"],
  ["not_available", "Shopee chưa có dữ liệu"],
  ["refused:10012", "Shopee từ chối"],
  ["soft_refused:ads:gms:http_403", "Shopee từ chối một phần"],
  ["error:affiliate_kols:empty_with_data", "Lỗi"],
  ["error:orders:0_rows:no_ids_from_page", "Lỗi"],
  ["timeout", "Quá thời gian"],
  ["needs_template:shop_key_metrics", "Chưa có mẫu"],
  ["open_failed", "Không mở được trang"],
  ["partial:first_page", "Đọc chưa đủ"],
];

describe("problemLabel", () => {
  it.each(TABLE)("%s -> %s", (outcome, label) => {
    expect(problemLabel(outcome)).toBe(label);
  });

  it("labels every part of a compound outcome, in order", () => {
    expect(problemLabel("waiting_budget|done:order_lines=posted")).toBe("Chờ hạn mức · Đã gửi dữ liệu");
    expect(problemLabel("blocked:login|no_campaigns")).toBe("Cần đăng nhập · Chưa có chiến dịch");
    expect(problemLabel("error:orders:0_rows:x|waiting_budget")).toBe("Lỗi · Chờ hạn mức");
  });

  it("a lane cap and a spent day budget read as two different labels (D736)", () => {
    expect(problemLabel("waiting_lane")).toBe(WAITING_LANE_LABEL);
    expect(problemLabel("waiting_budget")).toBe("Chờ hạn mức");
    expect(problemLabel("waiting_lane|done:order_lines=posted")).toBe("Đủ lượt hôm nay · Đã gửi dữ liệu");
  });

  it("never prints the same label twice and keeps an unknown head readable", () => {
    expect(problemLabel("waiting_budget|waiting_budget")).toBe("Chờ hạn mức");
    expect(problemLabel("brand_new_outcome")).toBe("brand_new_outcome");
  });

  it("no label is an English code word", () => {
    for (const [, label] of TABLE) expect(label).not.toMatch(/^[a-z_]+$/);
  });
});

describe("Reader lỗi list", () => {
  const TOKEN = { id: "t1", client_label: "Juli Connector", created_at: "2026-12-01T07:00:00Z", expires_at: "2027-01-31T07:00:00Z", last_used_at: null, revoked_at: null, active: true };

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-12-09T08:00:00Z"));
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("shows the label, its reason and its day beside 'Lỗi'", async () => {
    const api = {
      ingestTokens: vi.fn().mockResolvedValue({ data: [TOKEN] }),
      connectorProblems: vi.fn().mockResolvedValue({
        data: [
          { reader: "affiliate", outcome: "error:affiliate_kols:empty_with_data", reason: "affiliate_kols:empty_with_data", day: "2026-12-08", since: "2026-12-08T03:00:00Z" },
          { reader: "ads", outcome: "waiting_budget|done:ads_campaigns=posted", reason: null, day: null, since: "2026-12-09T03:00:00Z" },
        ],
      }),
    };
    render(<OpsShopConsent api={api} canEdit={false} shopId="s1" />);
    const list = await screen.findByLabelText("Reader lỗi");
    const items = list.querySelectorAll("li");
    expect(items[0]).toHaveTextContent("affiliate");
    expect(items[0]).toHaveTextContent("Lỗi");
    expect(items[0]).toHaveTextContent("affiliate_kols:empty_with_data");
    expect(items[0]).toHaveTextContent("ngày 08/12/2026");
    expect(items[1]).toHaveTextContent("Chờ hạn mức · Đã gửi dữ liệu");
    // no error day for this reader: no "ngày dd/mm/yyyy" (the relative "từ N ngày trước" may appear, it follows the real clock)
    expect(items[1]).not.toHaveTextContent(/ngày \d{2}\/\d{2}\/\d{4}/);
  });

  it("shows the orders-unread alert per reader, with its hours", async () => {
    const api = {
      ingestTokens: vi.fn().mockResolvedValue({ data: [TOKEN] }),
      connectorProblems: vi.fn().mockResolvedValue({ data: [], orders_unread_hours: { orders: 9, order_income: 7 } }),
    };
    render(<OpsShopConsent api={api} canEdit={false} shopId="s1" />);
    const alert = await screen.findByRole("status", { name: "Đơn hàng chưa đọc" });
    expect(alert).toHaveTextContent("order_income");
    expect(alert).toHaveTextContent("7 giờ");
    expect(alert).toHaveTextContent("orders");
    expect(alert).toHaveTextContent("9 giờ");
  });

  it("shows no orders alert when the field is absent or empty", async () => {
    const api = {
      ingestTokens: vi.fn().mockResolvedValue({ data: [TOKEN] }),
      connectorProblems: vi.fn().mockResolvedValue({ data: [], orders_unread_hours: {} }),
    };
    render(<OpsShopConsent api={api} canEdit={false} shopId="s1" />);
    expect(await screen.findByText("1 nguồn đang kết nối")).toBeInTheDocument();
    expect(screen.queryByRole("status", { name: "Đơn hàng chưa đọc" })).toBeNull();
  });
});
