import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { SettingsTabs } from "../../quyet-dinh/settings-rules";
import { ConnectorSettings } from "../connector-settings";

/** P96 (owner, 2026-11-06): the seller pairs their own Chrome — "Mã kết nối" in Cài đặt. */

const FAKE_CODE = "AAAAA-BBBBB"; // placeholder, not a real pairing code

function fakeFetch(tokens: unknown[] = []) {
  return vi.fn(async (url: string, init?: RequestInit) => {
    const method = (init?.method ?? "GET").toUpperCase();
    if (url === "/v1/ingest/pairing-codes" && method === "POST") {
      return new Response(JSON.stringify({ code: FAKE_CODE, expires_at: "2026-11-06T04:10:00Z", ttl_seconds: 600 }), { status: 201 });
    }
    if (url === "/v1/ingest/tokens" && method === "GET") return new Response(JSON.stringify({ data: tokens }), { status: 200 });
    if (url === "/v1/ingest/shop-status" && method === "GET") {
      return new Response(
        JSON.stringify({
          platform: "shopee",
          datasets: [
            { dataset: "shop_overview", last_ingest_at: "2026-11-12T03:00:00Z", last_period_end: "2026-11-11", drift: "ok", held_through: "2026-11-11", reading_through: null },
            { dataset: "order_income", last_ingest_at: "2026-11-01T03:00:00Z", last_period_end: "2026-10-31", drift: "ok", held_through: "2026-11-10", reading_through: "2026-11-03", blocked: null },
            { dataset: "item_traffic_sources", last_ingest_at: "2026-11-17T03:00:00Z", last_period_end: "2026-11-16", drift: "ok", held_through: "2026-11-16", reading_through: "2026-11-16", blocked: "login" },
            { dataset: "ads_campaign_daily", last_ingest_at: "2026-11-12T03:00:00Z", last_period_end: "2026-11-11", drift: "drift" },
            { dataset: "orders_export", last_ingest_at: "2026-11-01T03:00:00Z", last_period_end: "2026-10-31", drift: "ok" },
          ],
        }),
        { status: 200 },
      );
    }
    if (url === "/v1/ingest/tokens/revoke-inactive" && method === "POST") return new Response(JSON.stringify({ revoked: 1 }), { status: 200 });
    if (url.startsWith("/v1/ingest/tokens/") && method === "DELETE") return new Response(null, { status: 204 });
    return new Response("{}", { status: 404 });
  });
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("Cài đặt › Juli Connector", () => {
  it("issues a one-time code with the shop header and shows the steps", async () => {
    const fetchImpl = fakeFetch();
    render(<ConnectorSettings auth={{ token: "t", shopId: "s1", fetchImpl: fetchImpl as unknown as typeof fetch }} shopName="ClientShopB" />);
    fireEvent.click(await screen.findByRole("button", { name: "Tạo mã kết nối" }));
    expect(await screen.findByLabelText("Mã kết nối")).toHaveTextContent(FAKE_CODE);
    expect(screen.getByText(/dùng một lần, hết hạn sau 10 phút/)).toBeInTheDocument();
    expect(screen.getByText(/Mở Seller Centre/)).toBeInTheDocument();
    const post = (fetchImpl.mock.calls as unknown as [string, RequestInit][]).find(([u, i]) => u === "/v1/ingest/pairing-codes" && i?.method === "POST")!;
    const headers = new Headers(post[1].headers);
    expect(headers.get("Authorization")).toBe("Bearer t");
    expect(headers.get("X-Shop-Id")).toBe("s1");
  });

  it("F6.5: old computers sit under Máy cũ (N) with one Gỡ tất cả máy cũ", async () => {
    vi.spyOn(Date, "now").mockReturnValue(Date.parse("2026-11-19T00:00:00Z"));
    const fetchImpl = fakeFetch([
      { id: "n1", client_label: "Chrome · mới", last_used_at: null, last_seen_at: "2026-11-18T05:00:00Z", active: true, created_at: "2026-11-01T00:00:00Z" },
      { id: "o1", client_label: "Chrome · cũ", last_used_at: "2026-09-01T00:00:00Z", active: true, created_at: "2026-08-01T00:00:00Z" },
    ]);
    render(<ConnectorSettings auth={{ token: "t", shopId: "s1", fetchImpl: fetchImpl as unknown as typeof fetch }} shopName="ClientShopB" />);
    expect(await screen.findByText("Chrome · mới")).toBeInTheDocument();
    expect(screen.getAllByTestId("connector-machine")).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "Máy cũ (1)" }));
    expect(screen.getByText("Chrome · cũ")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Gỡ tất cả máy cũ" }));
    await waitFor(() =>
      expect((fetchImpl.mock.calls as unknown as [string, RequestInit][]).some(([u, i]) => u === "/v1/ingest/tokens/revoke-inactive" && i?.method === "POST")).toBe(true),
    );
    vi.restoreAllMocks();
  });

  it("lists connected browsers and revokes one", async () => {
    vi.spyOn(Date, "now").mockReturnValue(Date.parse("2026-11-19T00:00:00Z"));
    const fetchImpl = fakeFetch([
      { id: "tk1", client_label: "Chrome · máy văn phòng", last_used_at: "2026-11-06T03:00:00Z", active: true, created_at: "2026-11-01T00:00:00Z" },
      { id: "tk2", client_label: "cũ", last_used_at: null, active: false },
      {
        id: "tk3",
        client_label: "Juli Connector 0.3.25",
        last_used_at: "2026-11-06T03:00:00Z",
        last_seen_at: "2026-11-18T05:00:00Z",
        connector_version: "0.3.25",
        active: true,
        created_at: "2026-11-02T00:00:00Z",
      },
    ]);
    render(<ConnectorSettings auth={{ token: "t", shopId: "s1", fetchImpl: fetchImpl as unknown as typeof fetch }} shopName="ClientShopB" />);
    expect(await screen.findByText("Chrome · máy văn phòng")).toBeInTheDocument();
    expect(screen.queryByText("cũ")).toBeNull();
    expect(screen.getByRole("heading", { name: "Máy đã kết nối" })).toBeInTheDocument();
    const rows = screen.getAllByTestId("connector-machine");
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent("Máy 1"); // newest seen first; the Connector's own default label becomes "Máy <n>"
    expect(rows[0]).toHaveTextContent("0.3.25");
    expect(screen.queryByText("Ngắt kết nối")).toBeNull();
    fireEvent.click(within(rows[1]!).getByRole("button", { name: "Gỡ" }));
    await waitFor(() =>
      expect((fetchImpl.mock.calls as unknown as [string, RequestInit][]).some(([u, i]) => u === "/v1/ingest/tokens/tk1" && i?.method === "DELETE")).toBe(true),
    );
  });

  it("says which page to open and shows what Juli received, page by page (0.3.17)", async () => {
    render(<ConnectorSettings auth={{ token: "t", shopId: "s1", fetchImpl: fakeFetch() as unknown as typeof fetch }} shopName="ClientShopB" />);
    expect(screen.getByText("Phân Tích Bán Hàng › Truy cập")).toBeInTheDocument();
    const table = await screen.findByTestId("connector-received");
    expect(table).toHaveTextContent("Tiếp Thị Liên Kết");
    expect(screen.getByTestId("received-shop_overview")).toHaveTextContent("Tổng quan shop theo ngày");
    expect(screen.getByTestId("received-shop_overview")).toHaveTextContent("Nhận lúc");
    expect(screen.getByTestId("received-ads_campaign_daily")).toHaveTextContent("Tạm dừng");
    expect(screen.getByTestId("received-affiliate_order_lines")).toHaveTextContent("Chưa nhận");
    expect(table).not.toHaveTextContent("orders_export"); // not the Connector's
  });

  it("C2: shows the newest day held and, while behind, only Đang đọc đến dd/mm", async () => {
    render(<ConnectorSettings auth={{ token: "t", shopId: "s1", fetchImpl: fakeFetch() as unknown as typeof fetch }} shopName="ClientShopB" />);
    const income = await screen.findByTestId("received-order_income");
    expect(income).toHaveTextContent(new Date("2026-11-10").toLocaleDateString("vi-VN"));
    expect(income.querySelectorAll("td")[2]).toHaveTextContent(/^Đang đọc đến 03\/11$/);
    expect(screen.getByTestId("received-shop_overview")).not.toHaveTextContent("Đang đọc");
    // 1(a): a blocked page says why, in the same line
    expect(screen.getByTestId("received-item_traffic_sources").querySelectorAll("td")[2]).toHaveTextContent(/^Đang đọc đến 16\/11 · Cần đăng nhập$/);
  });

  it("the tab exists only for a Shopee shop", () => {
    const { rerender } = render(<SettingsTabs active="rules" onChange={vi.fn()} />);
    expect(screen.queryByRole("tab", { name: "Juli Connector" })).toBeNull();
    rerender(<SettingsTabs active="rules" onChange={vi.fn()} showConnector />);
    expect(screen.getByRole("tab", { name: "Juli Connector" })).toBeInTheDocument();
  });
});
