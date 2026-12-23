import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { sampleShopRedirect } from "../../lib/app-navigation";
import { guideCopy } from "../../lib/reviewer/guide-copy";
import { StaticReviewerProvider } from "../../lib/reviewer/mode";
import type { ReviewerRecord } from "../../lib/reviewer/session";
import type { ShopReportState } from "../../lib/shop-report/shop-report-context";
import { sellerLinks } from "../../lib/shopee-analytics/links";
import { storeActiveShop } from "../../lib/shop-session";
import { storeAuthSession } from "../../lib/supabase-auth";
import { ADS, BOARD, FLOWS, ORDERS, PRODUCTS, PROMOS } from "../ops/__tests__/p92-dashboard-fixtures";
import { SettingsPageClient } from "../quyet-dinh/settings-rules";
import { SellerDashboardPage } from "../shopee-analytics/dashboard-pages";

/**
 * batch-1201 s3b (S3B-2, owner #177; the sample shop mirrors the real one): the sample-shop partner
 * account has the Dữ liệu shop pages and the shop-data settings tabs a Shopee seller has — every
 * route they call is admitted on the sample pin. The Juli Connector tab stays hidden. Synthetic
 * data only.
 */

vi.mock("recharts", async () => {
  const React = await import("react");
  const Box = ({ children }: { children?: React.ReactNode }) => React.createElement("div", null, children);
  return { ResponsiveContainer: Box, LineChart: Box, BarChart: Box, Bar: () => null, Line: () => null, CartesianGrid: () => null, XAxis: () => null, YAxis: () => null, Tooltip: () => null, Legend: () => null };
});
vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

let state: ShopReportState = { status: "resolving" };
vi.mock("../../lib/shop-report/shop-report-context", () => ({
  useShopReport: () => ({ state, reload: vi.fn() }),
}));

const BASE = { platform: "shopee", expiresAt: "2099-01-01T00:00:00Z" } as const;
const SAMPLE: ReviewerRecord = { ...BASE, mode: "sample", agentCardApprove: false };
const SANDBOX: ReviewerRecord = { ...BASE, mode: "sandbox", writesEnabled: true, agentCardApprove: true };
const MASKED: ReviewerRecord = { ...BASE, mode: "masked", agentCardApprove: false };

const calls: { path: string; method: string; shop: string | null }[] = [];
const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });
let platform = "shopee";

beforeEach(() => {
  calls.length = 0;
  platform = "shopee";
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.history.replaceState(null, "", "/settings");
  state = { status: "ready", token: "tok", shop: { id: "pin-1", name: "Dữ liệu mẫu" }, envelope: {} as never };
  storeAuthSession({ accessToken: "tok", refreshToken: null, expiresIn: 3600, tokenType: "bearer" });
  storeActiveShop({ id: "pin-1", name: "Dữ liệu mẫu" });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input).split("?")[0]!;
      calls.push({ path, method: init?.method ?? "GET", shop: new Headers(init?.headers).get("x-shop-id") });
      if (path === "/v1/shops/me") return json({ platform });
      if (path === "/v1/demo/shopee/keywords") return json(BOARD);
      if (path === "/v1/demo/shopee/dashboard/products") return json(PRODUCTS);
      if (path === "/v1/demo/shopee/dashboard/flows") return json(FLOWS);
      if (path === "/v1/demo/shopee/dashboard/ads") return json(ADS);
      if (path === "/v1/demo/shopee/dashboard/promotions") return json(PROMOS);
      if (path === "/v1/demo/shopee/orders") return json(ORDERS);
      return new Response("{}", { status: 404 });
    }),
  );
});

const PAGES = [
  ["tu-khoa", "/tu-khoa", "Từ khóa", ["/v1/demo/shopee/keywords"]],
  ["quang-cao", "/quang-cao", "Dịch vụ hiển thị", ["/v1/demo/shopee/dashboard/ads", "/v1/demo/shopee/dashboard/promotions"]],
  ["don-hang", "/don-hang", "Đơn hàng", ["/v1/demo/shopee/orders"]],
  ["luong-san-pham", "/luong-san-pham", "Luồng", ["/v1/demo/shopee/dashboard/flows", "/v1/demo/shopee/dashboard/products"]],
] as const;

describe("S3B-2 · Dữ liệu shop on the sample shop", () => {
  it.each(PAGES)("%s opens as for a Shopee seller", async (kind, href, label, routes) => {
    expect(sampleShopRedirect(href)).toBeNull();
    render(
      <StaticReviewerProvider reviewer={SAMPLE}>
        <SellerDashboardPage kind={kind} />
      </StaticReviewerProvider>,
    );
    const tabs = await screen.findByTestId("dashboard-tabs");
    expect(within(tabs).getAllByRole("link").map((a) => a.textContent)).toEqual(["Sản phẩm", "Từ khóa", "Dịch vụ hiển thị", "Đơn hàng", "Luồng"]);
    expect(within(tabs).getByRole("link", { name: label })).toHaveAttribute("aria-current", "page");
    await waitFor(() => {
      for (const route of routes) expect(calls).toContainEqual({ path: route, method: "GET", shop: "pin-1" });
    });
    expect(calls.every((c) => c.method === "GET")).toBe(true);
  });

  it("only the TikTok Trang chủ still goes to Tổng quan", () => {
    expect(sampleShopRedirect("/")).toBe("/tong-quan");
    for (const path of ["/san-pham", "/tu-khoa", "/quang-cao", "/don-hang", "/luong-san-pham", "/luong-san-pham/x", "/settings"]) {
      expect(sampleShopRedirect(path)).toBeNull();
    }
  });
});

describe("S3B-3 · the reviewer guide", () => {
  it("every in-app step of the sample-shop guide opens a screen that is not sent away", () => {
    const links = guideCopy(true).steps.flatMap((step) => (step.href ? [step.href.split("?")[0]!] : []));
    expect(links.length).toBe(7);
    for (const path of links) expect(sampleShopRedirect(path)).toBeNull();
  });
});

const SETTINGS = (reviewer: ReviewerRecord | null) =>
  render(
    <StaticReviewerProvider reviewer={reviewer}>
      <SettingsPageClient />
    </StaticReviewerProvider>,
  );
const tabNames = () => screen.queryAllByRole("tab").map((tab) => tab.textContent);

describe("S3B-2 · Cài đặt on the sample shop", () => {
  it("has the seller's shop-data tabs and no Juli Connector tab", async () => {
    SETTINGS(SAMPLE);
    await screen.findByRole("tab", { name: "Quy tắc" });
    expect(tabNames()).toEqual(["Quy tắc", "Thông số shop", "Loại trừ sản phẩm", "Đề xuất kế hoạch", "Cửa sổ phân tích", "Quyền riêng tư"]);
  });

  it.each([
    ["Thông số shop", "Giá vốn, tồn kho và mục tiêu", "/v1/demo/shop-inputs"],
    ["Loại trừ sản phẩm", "Loại trừ sản phẩm", "/v1/demo/shopee/exclusions"],
    ["Đề xuất kế hoạch", "Đề xuất kế hoạch", "/v1/demo/shop-inputs/planned-changes"],
  ])("%s opens and reads the selected shop", async (tab, heading, route) => {
    SETTINGS(SAMPLE);
    await userEvent.click(await screen.findByRole("tab", { name: tab }));
    expect(await screen.findByRole("heading", { level: 1, name: new RegExp(heading) })).toBeInTheDocument();
    await waitFor(() => expect(calls).toContainEqual({ path: route, method: "GET", shop: "pin-1" }));
    expect(screen.getByRole("tab", { name: tab })).toHaveAttribute("aria-selected", "true");
  });

  it("the Đã loại trừ link opens Loại trừ", async () => {
    window.history.replaceState(null, "", sellerLinks.exclusions());
    SETTINGS(SAMPLE);
    expect(await screen.findByRole("tab", { name: "Loại trừ sản phẩm" })).toHaveAttribute("aria-selected", "true");
    await waitFor(() => expect(calls.some((c) => c.path === "/v1/demo/shopee/exclusions")).toBe(true));
  });

  it("an old Juli Connector link shows the rules and asks for no token", async () => {
    window.history.replaceState(null, "", "/settings?tab=juli-connector");
    SETTINGS(SAMPLE);
    expect(await screen.findByRole("tab", { name: "Quy tắc" })).toHaveAttribute("aria-selected", "true");
    expect(calls.some((c) => c.path.startsWith("/v1/ingest"))).toBe(false);
  });

  it("Cửa sổ phân tích opens for the partner account as for a seller (R19)", async () => {
    window.history.replaceState(null, "", "/settings?tab=cua-so-phan-tich");
    SETTINGS(SAMPLE);
    expect(await screen.findByRole("tab", { name: "Cửa sổ phân tích" })).toHaveAttribute("aria-selected", "true");
    expect(await screen.findByRole("heading", { name: /Cửa sổ phân tích/ })).toBeInTheDocument();
    await waitFor(() => expect(calls.some((c) => c.path === "/v1/demo/rules")).toBe(true));
  });

  it("the sandbox pin keeps Quy tắc and Quyền riêng tư, even from the exclusions link", async () => {
    platform = "tiktok";
    storeActiveShop({ id: "sbx-1", name: "SANDBOX_VN" });
    window.history.replaceState(null, "", sellerLinks.exclusions());
    SETTINGS(SANDBOX);
    expect(await screen.findByRole("tab", { name: "Quy tắc" })).toHaveAttribute("aria-selected", "true");
    expect(tabNames()).toEqual(["Quy tắc", "Cửa sổ phân tích", "Quyền riêng tư"]);
    expect(calls.some((c) => c.path === "/v1/demo/shopee/exclusions")).toBe(false);
  });

  it("the masked pin keeps the rules only, even from the exclusions link", async () => {
    window.history.replaceState(null, "", sellerLinks.exclusions());
    SETTINGS(MASKED);
    expect(await screen.findByRole("heading", { name: "Quy tắc do bạn đặt" })).toBeInTheDocument();
    expect(tabNames()).toEqual([]);
    expect(calls.some((c) => c.path === "/v1/demo/shopee/exclusions")).toBe(false);
  });

  it("a Shopee seller keeps all seven tabs", async () => {
    SETTINGS(null);
    await screen.findByRole("tab", { name: "Juli Connector" });
    expect(tabNames()).toEqual(["Quy tắc", "Thông số shop", "Loại trừ sản phẩm", "Đề xuất kế hoạch", "Cửa sổ phân tích", "Juli Connector", "Quyền riêng tư"]);
  });
});
