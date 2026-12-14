import { render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { channelProducts, channelSplit, critical, kolSection, matrix, metricView, overview, product, ranking } from "../../../lib/shopee-analytics/__tests__/fixtures";
import { AUTH_SESSION_STORAGE_KEY } from "../../../lib/supabase-auth";
import { OpsSimulate } from "../ops-simulate";
import { OpsShopeeAnalytics } from "../shopee/ops-shopee-analytics";
import { OpsShopeeOrders } from "../shopee/ops-shopee-orders";
import { OpsShopeeProducts } from "../shopee/ops-shopee-products";
import { OpsShopPlatform } from "../shopee/ops-shop-platform";
import { ME, SETTINGS, SHOP_ID, SIMULATION } from "./fixtures";

/**
 * D397: the Ops pages under /ops/shops/<id>/shopee/* and Mô phỏng on a TikTok shop and on a Shopee shop.
 * Backend gaps (flows, orders, Mô phỏng for the other marketplace) render an honest empty state.
 */

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  usePathname: () => "/ops",
  useSearchParams: () => new URLSearchParams(""),
}));
vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));
vi.mock("../ops-cost-banner", () => ({ OpsCostBanner: () => null }));
vi.mock("recharts", async () => {
  const React = await import("react");
  const Box = ({ children }: { children?: React.ReactNode }) => React.createElement("div", null, children);
  return { ResponsiveContainer: Box, BarChart: Box, LineChart: Box, Bar: () => null, Line: () => null, CartesianGrid: () => null, XAxis: () => null, YAxis: () => null, Tooltip: () => null, Legend: () => null };
});

beforeEach(() => {
  window.localStorage.setItem(AUTH_SESSION_STORAGE_KEY, JSON.stringify({ accessToken: "t", tokenType: "bearer" }));
});

const BASE = `/v1/ops/shops/${SHOP_ID}/shopee/analytics`;
function analyticsFetch() {
  return vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input).split("?")[0]!;
    const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });
    if (path === `${BASE}/overview`) return json(overview());
    if (path === `${BASE}/channel-split/products`) return json(channelProducts());
    if (path === `${BASE}/channel-split`) return json(channelSplit());
    if (path === `${BASE}/matrix`) return json(matrix());
    if (path === `${BASE}/critical`) return json(critical());
    if (path === `${BASE}/ranking`) return json(ranking());
    if (path === `${BASE}/metric-view`) return json(metricView());
    if (path === `${BASE}/kol-section`) return json(kolSection());
    if (path.startsWith(`${BASE}/products/`)) return json(product());
    return new Response(JSON.stringify({ detail: "none" }), { status: 404 });
  }) as unknown as typeof fetch;
}

const settingsOf = (platform: "tiktok" | "shopee") => ({ ...SETTINGS, shop: { ...SETTINGS.shop, platform } });
const chrome = () => `${screen.getAllByRole("heading", { level: 1 })[0]!.textContent} ${screen.getByRole("navigation", { name: /Dashboard/ }).textContent}`;

describe("Ops platform gate", () => {
  it.each([
    ["tiktok", "tiktok"],
    ["shopee", "shopee"],
  ] as const)("hands a %s shop's platform to the page", async (platform, expected) => {
    const api = { settings: vi.fn().mockResolvedValue(settingsOf(platform)) };
    render(
      <OpsShopPlatform api={api} shopId={SHOP_ID}>
        {(p) => <span data-testid="p">{p}</span>}
      </OpsShopPlatform>,
    );
    expect((await screen.findByTestId("p")).textContent).toBe(expected);
    expect(api.settings).toHaveBeenCalledWith(SHOP_ID);
  });

  it("a shop with no platform is a TikTok shop", async () => {
    const api = { settings: vi.fn().mockResolvedValue(SETTINGS) };
    render(
      <OpsShopPlatform api={api} shopId={SHOP_ID}>
        {(p) => <span data-testid="p">{p}</span>}
      </OpsShopPlatform>,
    );
    expect((await screen.findByTestId("p")).textContent).toBe("tiktok");
  });

  it("says so when the shop cannot be read", async () => {
    const api = { settings: vi.fn().mockRejectedValue(new Error("x")) };
    render(
      <OpsShopPlatform api={api} shopId={SHOP_ID}>
        {() => <span>page</span>}
      </OpsShopPlatform>,
    );
    expect(await screen.findByRole("alert")).toHaveTextContent("Không tải được thông tin shop.");
  });
});

describe("Ops Phân tích shop", () => {
  it("opens a TikTok shop: TikTok title and tabs, the same four screens", async () => {
    render(<OpsShopeeAnalytics fetchImpl={analyticsFetch()} me={ME} platform="tiktok" shopId={SHOP_ID} />);
    await screen.findByTestId("sa-tile-gmv");
    expect(chrome()).toContain("TikTok Shop · Phân tích shop");
    expect(chrome()).not.toMatch(/Shopee/);
    const nav = screen.getByRole("navigation", { name: "Dashboard TikTok Shop" });
    expect(within(nav).getByRole("link", { name: "Sản phẩm + luồng" })).toBeInTheDocument();
    expect(within(nav).queryByRole("link", { name: "Từ khóa" })).toBeNull();
    expect(within(nav).queryByRole("link", { name: /Lệch số liệu/ })).toBeNull();
    expect(screen.queryByTestId("sa-refusal-not-shopee")).toBeNull();
  });

  it("keeps the Shopee shop's title and tabs", async () => {
    render(<OpsShopeeAnalytics fetchImpl={analyticsFetch()} me={ME} platform="shopee" shopId={SHOP_ID} />);
    await screen.findByTestId("sa-tile-gmv");
    expect(chrome()).toContain("Shopee · Phân tích shop");
    expect(chrome()).not.toMatch(/TikTok/);
    expect(within(screen.getByRole("navigation", { name: "Dashboard Shopee" })).getByRole("link", { name: "Từ khóa" })).toBeInTheDocument();
  });
});

describe("Ops Sản phẩm + luồng (flows)", () => {
  it("a TikTok shop gets an honest empty state and no Shopee-only request", () => {
    const api = { shopeeFlows: vi.fn(), shopeeProducts: vi.fn() };
    render(<OpsShopeeProducts api={api} me={ME} platform="tiktok" shopId={SHOP_ID} />);
    expect(chrome()).toContain("TikTok Shop · Sản phẩm + luồng");
    expect(chrome()).not.toMatch(/Shopee/);
    expect(screen.getByTestId("ops-not-available")).toHaveTextContent("Sản phẩm + luồng chưa có cho shop TikTok Shop.");
    expect(api.shopeeFlows).not.toHaveBeenCalled();
    expect(api.shopeeProducts).not.toHaveBeenCalled();
  });

  it("a Shopee shop reads its flows", async () => {
    const range = { from: "2026-10-01", to: "2026-10-30" };
    const api = {
      shopeeFlows: vi.fn().mockResolvedValue({ range, order_type: "confirmed", total_gmv: 0, total_orders: 0, flows: [], ads_overlay: null, monthly: [], shop_monthly: [], has_data: false }),
      shopeeProducts: vi.fn().mockResolvedValue({ range, order_type: "confirmed", periods: [], period: null, products: [], months: [], has_data: false }),
    };
    render(<OpsShopeeProducts api={api} me={ME} platform="shopee" shopId={SHOP_ID} />);
    await waitFor(() => expect(api.shopeeFlows).toHaveBeenCalled());
    expect(chrome()).toContain("Shopee · Sản phẩm + luồng");
    expect(screen.queryByTestId("ops-not-available")).toBeNull();
  });
});

describe("Ops Đơn hàng (orders)", () => {
  const api = () => ({ orderRefKey: vi.fn(), uploadOrderLines: vi.fn() });

  it("a TikTok shop gets an honest empty state and no upload", () => {
    render(<OpsShopeeOrders api={api()} me={ME} platform="tiktok" shopId={SHOP_ID} />);
    expect(chrome()).toContain("TikTok Shop · Đơn hàng");
    expect(chrome()).not.toMatch(/Shopee/);
    expect(screen.getByTestId("ops-not-available")).toHaveTextContent("Đơn hàng chưa có cho shop TikTok Shop.");
    expect(screen.queryByLabelText(/Chọn tệp đơn hàng/)).toBeNull();
    expect(document.body.textContent).not.toMatch(/Seller Centre/);
  });

  it("a Shopee shop keeps the upload", () => {
    render(<OpsShopeeOrders api={api()} me={ME} platform="shopee" shopId={SHOP_ID} />);
    expect(chrome()).toContain("Shopee · Đơn hàng");
    expect(screen.getByLabelText(/Chọn tệp đơn hàng/)).toBeInTheDocument();
    expect(screen.queryByTestId("ops-not-available")).toBeNull();
  });
});

describe("Ops Mô phỏng", () => {
  const sim = (platform: "tiktok" | "shopee") => ({ ...SIMULATION, shop: { ...SIMULATION.shop, platform } });
  const apiOf = (platform: "tiktok" | "shopee") => ({ simulation: vi.fn(async () => sim(platform)), createScenario: vi.fn(), setTarget: vi.fn() });

  it("a TikTok shop keeps its stream table", async () => {
    render(<OpsSimulate api={apiOf("tiktok")} me={ME} shopId={SHOP_ID} />);
    expect(await screen.findByTestId("sim-row-product_card")).toBeInTheDocument();
    expect(screen.queryByTestId("ops-not-available")).toBeNull();
  });

  it("a Shopee shop gets an honest not-available state, never the TikTok stream table", async () => {
    render(<OpsSimulate api={apiOf("shopee")} me={ME} shopId={SHOP_ID} />);
    expect(await screen.findByTestId("ops-not-available")).toHaveTextContent("Mô phỏng chưa có cho shop Shopee.");
    expect(screen.queryByTestId("sim-row-product_card")).toBeNull();
    expect(screen.queryByTestId("sim-row-shop_tab")).toBeNull();
    expect(document.body.textContent).not.toMatch(/Tab cửa hàng|LIVE\b/);
    expect(screen.queryByRole("button", { name: "Lưu kịch bản" })).toBeNull();
  });
});
