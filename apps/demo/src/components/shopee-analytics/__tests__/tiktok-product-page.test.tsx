import { render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { NavPlatform } from "../../../lib/app-navigation";
import { StaticReviewerProvider } from "../../../lib/reviewer/mode";
import type { ReviewerRecord } from "../../../lib/reviewer/session";
import type { ShopReportState } from "../../../lib/shop-report/shop-report-context";
import { fakeApi, product } from "../../../lib/shopee-analytics/__tests__/fixtures";
import { ShopeeHostProvider } from "../../../lib/shopee-analytics/context";
import { sellerLinks } from "../../../lib/shopee-analytics/links";
import type { ProductPage, SkuCost } from "../../../lib/shopee-analytics/types";
import { productReportOf } from "../../../lib/shopee-kol/__tests__/fixtures";
import { SellerShopeePage, SellerShopeeProductPage } from "../hosts";
import { ProductPageView } from "../product-page";

/** The TikTok product page: no Shopee-only call, no link to a hidden settings tab, one list price, no sell-out sentence. */

const ITEM = "1729000000000000001";
let state: ShopReportState = { status: "resolving" };
let search = "";
vi.mock("../../../lib/shop-report/shop-report-context", () => ({
  useShopReport: () => ({ state, reload: vi.fn() }),
}));
vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams(search),
  useParams: () => ({ itemId: "1729000000000000001" }),
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
}));

const TABS = ["hs", "ng", "kl", "kw", "cp", "ls"] as const;
const TAB_MARK: Readonly<Record<(typeof TABS)[number], string>> = { hs: "sa-tab-hs", ng: "sa-tab-ng", kl: "sa-tab-kl", kw: "sa-tab-kw", cp: "sa-tab-cp", ls: "sa-tab-ls" };
/** The settings tabs a TikTok shop does not have (settings-rules.tsx). */
const HIDDEN_SETTINGS = /\/settings\?(?:.*&)?tab=(thong-so-shop|loai-tru-san-pham|de-xuat-ke-hoach|juli-connector)/;
const hiddenLinks = (root: ParentNode) => [...root.querySelectorAll("a")].map((a) => a.getAttribute("href") ?? "").filter((href) => HIDDEN_SETTINGS.test(href));

/** One order-line SKU row; `list` is the order lines' list price, no giá vốn unless asked. */
function skuRow(id: string, list: number | null, cogs: number | null = null): SkuCost {
  const base = product().cost_and_floor.skus[0]!;
  return {
    ...base,
    sku: id,
    list_price: list,
    waterfall_per_unit: { ...base.waterfall_per_unit, list },
    cost: { ...base.cost, cogs_per_unit: cogs, cogs_source: cogs === null ? null : "real" } as SkuCost["cost"],
    floor: cogs === null ? null : base.floor,
  };
}

/** A TikTok product page as the API answers it: `price` is the stored one (null unless exactly one variation). */
function tiktokPage(price: number | null, skus: readonly SkuCost[], stock: number | null = 12): ProductPage {
  const base = product();
  return product({
    header: {
      ...base.header,
      product_id: ITEM,
      seller_sku: null,
      status: null,
      images: [],
      price: { list: price, current: null, promo_label: null, source: price === null ? null : "products", captured_at: null },
      stock: { value: stock, age_days: null, stale: false },
      reputation: { rating: null, rating_count: null, likes: null, sold_total: null },
      variations: [],
      missing_fields: ["status"],
    },
    cost_and_floor: { ...base.cost_and_floor, skus: [...skus] },
  });
}

function view(platform: NavPlatform, page: ProductPage, query: string) {
  return render(
    <ShopeeHostProvider host={{ api: fakeApi({ product: page }), links: sellerLinks, shopKey: `shop-${platform}-${query}`, shopName: "Shop gia dụng", platform }}>
      <ProductPageView id={page.header.product_id} params={new URLSearchParams(query)} />
    </ShopeeHostProvider>,
  );
}

// ── the seller host, with the network stubbed ────────────────────────────

const calls: { method: string; url: string; headers: Record<string, string> }[] = [];
const platforms: Readonly<Record<string, NavPlatform>> = { "shop-tt": "tiktok", "shop-tt-sandbox": "tiktok", "shop-sp": "shopee" };

beforeEach(() => {
  calls.length = 0;
  search = "";
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const headers = Object.fromEntries(new Headers(init?.headers).entries());
      const json = (b: unknown) => new Response(JSON.stringify(b), { status: 200 });
      if (url === "/v1/shops/me") return json({ platform: platforms[headers["x-shop-id"] ?? ""] });
      calls.push({ method: init?.method ?? "GET", url, headers });
      const path = url.split("?")[0]!;
      if (path === "/v1/demo/shopee/stock") return json({ data: { enabled: false, rows: [] } });
      if (path.endsWith("/kols")) return json(productReportOf([], ITEM));
      if (path.includes("/products/")) return json(tiktokPage(150_000, [skuRow("TT-1", 123_000)]));
      if (path.endsWith("/matrix")) return new Response("{}", { status: 404 });
      return new Response("{}", { status: 404 });
    }),
  );
});

function signIn(shopId: string) {
  state = { status: "ready", token: "tok", shop: { id: shopId, name: "Shop gia dụng" }, envelope: {} as never };
}

const SANDBOX: ReviewerRecord = { platform: "tiktok", expiresAt: null, mode: "sandbox" };
const stockCalls = () => calls.filter((c) => c.url.startsWith("/v1/demo/shopee/stock"));

describe("FX1 · a TikTok product page calls no Shopee-only route", () => {
  it.each([
    ["seller", "shop-tt", null],
    ["sandbox reviewer", "shop-tt-sandbox", SANDBOX],
  ])("%s: every sub-tab asks only for the product and its KOL report", async (_who, shopId, reviewer) => {
    signIn(shopId);
    for (const tab of TABS) {
      search = `tab=${tab}`;
      const r = render(
        <StaticReviewerProvider reviewer={reviewer}>
          <SellerShopeeProductPage />
        </StaticReviewerProvider>,
      );
      await screen.findByTestId(TAB_MARK[tab]);
      r.unmount();
    }
    expect(stockCalls()).toEqual([]);
    const paths = new Set(calls.map((c) => c.url.split("?")[0]));
    expect([...paths].sort()).toEqual([`/v1/demo/shopee/products/${ITEM}`, `/v1/demo/shopee/products/${ITEM}/kols`]);
  });

  it("the stock e-mail's list filter asks for no stock either", async () => {
    signIn("shop-tt");
    search = "ton_kho=1001:11";
    render(<SellerShopeePage screen="san-pham" />);
    await waitFor(() => expect(calls.some((c) => c.url.includes("/matrix"))).toBe(true));
    expect(stockCalls()).toEqual([]);
  });

  it("Shopee: the product page still reads the stock rows, same request", async () => {
    signIn("shop-sp");
    render(<SellerShopeeProductPage />);
    await screen.findByTestId("sa-tab-hs");
    await waitFor(() => expect(stockCalls()).toHaveLength(1));
    const [call] = stockCalls();
    expect(call).toMatchObject({ method: "GET", url: "/v1/demo/shopee/stock" });
    expect(call!.headers).toMatchObject({ authorization: "Bearer tok", "x-shop-id": "shop-sp" });
  });
});

describe("FX2 · no link on a TikTok screen leads to a hidden settings tab", () => {
  it("TikTok: no sub-tab of the product page links to one, a SKU without giá vốn included", async () => {
    for (const tab of TABS) {
      const r = view("tiktok", tiktokPage(150_000, [skuRow("TT-1", 150_000)]), `tab=${tab}&cmp=1`);
      await screen.findByTestId("sa-hero");
      if (tab === "cp") expect(screen.getByTestId("sa-nocost")).toBeInTheDocument();
      expect(hiddenLinks(r.container)).toEqual([]);
      expect(screen.queryByRole("link", { name: /Cài đặt/ })).toBeNull();
      r.unmount();
    }
  });

  it("Shopee keeps the cost import link", async () => {
    view("shopee", product({ cost_and_floor: { ...product().cost_and_floor, skus: [skuRow("BEP-S5-CB", 200_000)] } }), "tab=cp");
    const link = within(await screen.findByTestId("sa-nocost")).getByRole("link", { name: "Nhập giá vốn ở Cài đặt ›" });
    expect(link).toHaveAttribute("href", "/settings?tab=thong-so-shop&from=san-pham&sku=BEP-S5-CB");
  });
});

describe("FX3 · on TikTok the only list price is the stored one (variations table; the cost tab has none, FY4)", () => {
  const cell = (sku: string) => screen.getByTestId(`sa-var-${sku}`).children[1] as HTMLElement;
  const waterfallList = () => within(screen.getByTestId("sa-waterfall")).queryByText("Giá niêm yết");

  it("one variation: the header and the variations table show the stored price, the cost tab names no list price", async () => {
    view("tiktok", tiktokPage(150_000, [skuRow("TT-1", 123_000, 50_000)]), "tab=cp");
    await screen.findByTestId("sa-tab-cp");
    expect(screen.getByTestId("sa-price").querySelector(".sa-price__big")).toHaveTextContent("150,000 đ");
    expect(cell("TT-1")).toHaveTextContent(/^150,000 đ$/);
    expect(waterfallList()).toBeNull();
    expect(screen.getByTestId("sa-gauge").textContent).not.toMatch(/niêm yết/);
    for (const id of ["sa-price", "sa-variations", "sa-tab-cp"]) expect(screen.getByTestId(id).textContent).not.toMatch(/123,000/);
  });

  it.each([
    ["several stored variations, one of them sold", null, [skuRow("TT-1", 123_000, 50_000)]],
    ["several variations sold", null, [skuRow("TT-1", 123_000, 50_000), skuRow("TT-2", 124_000, 50_000)]],
    ["one stored price but two variations in the table", 150_000, [skuRow("TT-1", 123_000, 50_000), skuRow("TT-2", 124_000, 50_000)]],
  ])("%s: a dash, never an order line's price", async (_case, stored, skus) => {
    view("tiktok", tiktokPage(stored, skus), "tab=cp");
    await screen.findByTestId("sa-tab-cp");
    for (const s of skus) expect(cell(s.sku)).toHaveTextContent(/^—$/);
    expect(waterfallList()).toBeNull();
    expect(screen.getByTestId("sa-gauge").querySelector(".sa-gauge__tick--list")).toBeNull();
    for (const id of ["sa-variations", "sa-tab-cp"]) expect(screen.getByTestId(id).textContent).not.toMatch(/12[34],000/);
  });

  it.each(["tiktok", "shopee"] as const)("%s: a SKU with no list price still draws the cost gauge, without a list marker", async (platform) => {
    const page = platform === "tiktok" ? tiktokPage(null, [skuRow("TT-1", null, 50_000)]) : product({ cost_and_floor: { ...product().cost_and_floor, skus: [skuRow("BEP-S5-CB", null, 50_000)] } });
    view(platform, page, "tab=cp");
    await screen.findByTestId("sa-tab-cp");
    const gauge = screen.getByTestId("sa-gauge");
    expect(gauge.querySelector(".sa-gauge__tick--abs")).not.toBeNull();
    expect(gauge.querySelector(".sa-gauge__tick--op")).not.toBeNull();
    expect(gauge.querySelector(".sa-gauge__tick--list")).toBeNull();
    expect(gauge.textContent).not.toMatch(/niêm yết/);
  });

  it("Shopee keeps the order lines' list price in the table and the waterfall", async () => {
    const page = product({ cost_and_floor: { ...product().cost_and_floor, skus: [skuRow("BEP-S5-CB", 123_000, 50_000)] } });
    view("shopee", page, "tab=cp");
    await screen.findByTestId("sa-tab-cp");
    expect(cell("BEP-S5-CB")).toHaveTextContent(/^123,000 đ$/);
    expect(within(screen.getByTestId("sa-waterfall")).getByText("Giá niêm yết").nextElementSibling).toHaveTextContent(/^123,000 đ$/);
    expect(screen.getByTestId("sa-gauge")).toHaveTextContent("niêm yết 123,000 đ");
    expect(screen.getByTestId("sa-gauge").querySelector(".sa-gauge__tick--list")).not.toBeNull();
  });
});

describe("FX4 · the sell-out sentence", () => {
  it("TikTok: not shown, although stock and sales are known", async () => {
    view("tiktok", tiktokPage(150_000, [skuRow("TT-1", 150_000)], 12), "tab=hs");
    const stock = await screen.findByTestId("sa-stock");
    expect(stock.querySelector(".sa-price__big")).toHaveTextContent(/^12$/);
    expect(screen.queryByTestId("sa-sellout")).toBeNull();
    expect(stock.textContent).not.toMatch(/còn đủ|Bán đều|sắp hết|ngày/);
  });

  it("Shopee keeps it", async () => {
    view("shopee", product(), "tab=hs");
    expect(await screen.findByTestId("sa-sellout")).toHaveTextContent("còn đủ khoảng");
  });
});

// ── round 2 (owner #86, #87, #89) ─────────────────────────────────────────

/** Shopee-only wording, as the owner named it: DVHT, the Shopee ads service, Seller Centre, Trang shop, the Connector. */
const SHOPEE_WORDING = /Shopee|DVHT|Dịch vụ hiển thị|Seller Centre|Trang shop|Connector|item_traffic_sources|trang_shop_available/;
const HISTORY: ProductPage["history"] = [{ at: "2026-11-02T08:00:00Z", type: "change", title: "Tiêu đề đổi", detail: null, before: "a", after: "b" }];

describe("FY1 · no Shopee wording or Shopee-only control on a TikTok product page", () => {
  const pageWith = (history: ProductPage["history"]) => ({ ...tiktokPage(150_000, [skuRow("TT-1", 123_000, 50_000), skuRow("TT-2", 124_000)]), history });

  it.each(TABS.filter((t) => t !== "kl"))("sub-tab %s: the rendered text has none", async (tab) => {
    for (const history of [[], HISTORY]) {
      const r = view("tiktok", pageWith(history), `tab=${tab}&cmp=1`);
      await screen.findByTestId(TAB_MARK[tab]);
      expect(r.container.textContent).not.toMatch(SHOPEE_WORDING);
      r.unmount();
    }
  });

  it("Nguồn: no DVHT layer, no toggle, no four-flows notice; the flows carry TikTok's source names", async () => {
    view("tiktok", tiktokPage(150_000, [skuRow("TT-1", 150_000)]), "tab=ng");
    const tab = await screen.findByTestId("sa-tab-ng");
    expect(within(tab).queryByRole("button")).toBeNull();
    expect(within(tab).queryByTestId("sa-ng-ads")).toBeNull();
    expect(within(tab).queryByTestId("sa-four-flows")).toBeNull();
    expect(within(tab).getByText("Tab cửa hàng")).toBeInTheDocument();
    expect(within(tab).getByText("Thẻ sản phẩm")).toBeInTheDocument();
  });

  it("Từ khoá: no DVHT column; Chi phí: no DVHT row", async () => {
    const kw = view("tiktok", tiktokPage(150_000, [skuRow("TT-1", 150_000, 50_000)]), "tab=kw");
    const tab = await screen.findByTestId("sa-tab-kw");
    expect(tab.querySelectorAll(".sa-kwrow--head > span")).toHaveLength(5);
    expect(tab.querySelector('[data-testid^="sa-kw-"] > span:nth-child(6)')).toBeNull();
    kw.unmount();
    view("tiktok", tiktokPage(150_000, [skuRow("TT-1", 150_000, 50_000)]), "tab=cp");
    const wf = await screen.findByTestId("sa-waterfall");
    expect(within(wf).queryByText("− DVHT")).toBeNull();
  });

  it("Tiếp thị liên kết: no Shopee ROI column or sentence", async () => {
    signIn("shop-tt");
    search = "tab=kl";
    render(<SellerShopeeProductPage />);
    const tab = await screen.findByTestId("sa-tab-kl");
    expect(tab.textContent).not.toMatch(SHOPEE_WORDING);
    expect(tab.querySelectorAll(".kol-row--head > span")).toHaveLength(10);
  });

  it("Shopee keeps every one of them", async () => {
    const page = product();
    const ng = view("shopee", page, "tab=ng");
    const tab = await screen.findByTestId("sa-tab-ng");
    expect(within(tab).getByRole("button", { name: /DVHT/ })).toBeInTheDocument();
    expect(within(tab).getByTestId("sa-ng-ads")).toBeInTheDocument();
    expect(within(tab).getByText("Trang shop")).toBeInTheDocument();
    ng.unmount();
    const kw = view("shopee", page, "tab=kw");
    expect(await screen.findByText("DVHT theo từ khoá")).toBeInTheDocument();
    kw.unmount();
    view("shopee", product({ cost_and_floor: { ...page.cost_and_floor, skus: [skuRow("BEP-S5-CB", 123_000, 50_000)] } }), "tab=cp");
    expect(within(await screen.findByTestId("sa-waterfall")).getByText("− DVHT")).toBeInTheDocument();
  });

  it("Shopee: the KOL tab keeps its ROI Shopee column", async () => {
    signIn("shop-sp");
    search = "tab=kl";
    render(<SellerShopeeProductPage />);
    const tab = await screen.findByTestId("sa-tab-kl");
    expect(tab).toHaveTextContent("ROI Shopee (chỉ hoa hồng)");
    expect(tab.querySelectorAll(".kol-row--head > span")).toHaveLength(11);
  });

  it("Lịch sử: empty on TikTok names no Seller Centre; Shopee keeps its sentence", async () => {
    const tt = view("tiktok", pageWith([]), "tab=ls");
    expect(await screen.findByTestId("sa-history-empty")).toHaveTextContent(/^Chưa có lịch sử cho sản phẩm này\.$/);
    tt.unmount();
    view("shopee", { ...product(), history: [] }, "tab=ls");
    expect(await screen.findByTestId("sa-history-empty")).toHaveTextContent("Seller Centre");
  });
});

describe("FY2 · Chi phí & giá sàn never blames order lines for missing data days", () => {
  it("TikTok, partial window (no SKU rows): the same dash as any unknown value, no sentence", async () => {
    view("tiktok", tiktokPage(150_000, []), "tab=cp");
    const empty = await screen.findByTestId("sa-cp-empty");
    expect(empty).toHaveTextContent(/^—$/);
    expect(screen.getByTestId("sa-tab-cp").textContent).not.toMatch(/dòng đơn|chưa tính được/);
  });

  it("Shopee keeps its sentence", async () => {
    view("shopee", product({ cost_and_floor: { ...product().cost_and_floor, skus: [] } }), "tab=cp");
    expect(await screen.findByTestId("sa-cp-empty")).toHaveTextContent("Chưa có dòng đơn của sản phẩm này trong kỳ");
  });
});

describe("FY3 · Hiệu suất on TikTok: no claim of matching Tổng quan, no 'no report' wording", () => {
  it("TikTok: views and clicks are dashes without a reason; no GMV-matches caption", async () => {
    const base = tiktokPage(150_000, []);
    const k = base.kpi_by_period[base.period.selected]!;
    const page = { ...base, kpi_by_period: { ...base.kpi_by_period, [base.period.selected]: { ...k, views: null, clicks: null, ctr: null, ctor: null } } };
    view("tiktok", page, "tab=hs");
    const tab = await screen.findByTestId("sa-tab-hs");
    expect(screen.queryByTestId("sa-no-flows-chain")).toBeNull();
    expect(screen.queryByTestId("sa-no-daily")).toBeNull();
    expect(tab.textContent).not.toMatch(/cùng số với|Tổng quan|Xếp hạng|báo cáo/);
    const labels = [...tab.querySelectorAll(".sa-node")].map((n) => [n.children[0]!.textContent, n.children[1]!.textContent]);
    expect(labels.slice(0, 3)).toEqual([["Lượt xem", "—"], ["CTR", "—"], ["CTOR", "—"]]);
  });

  it("Shopee: both sentences stay", async () => {
    const base = product();
    const k = base.kpi_by_period[base.period.selected]!;
    view("shopee", { ...base, kpi_by_period: { ...base.kpi_by_period, [base.period.selected]: { ...k, views: null } } }, "tab=hs");
    expect(await screen.findByTestId("sa-no-flows-chain")).toHaveTextContent("chưa có báo cáo lưu lượng");
    expect(screen.getByTestId("sa-no-daily")).toHaveTextContent("cùng số với");
  });
});

describe("FY4 · the TikTok cost breakdown shows no list price and no maximum discount", () => {
  const withDiscount = (s: SkuCost): SkuCost => ({ ...s, floor: { ...s.floor!, max_discount_pct: 12.5, max_discount_amount: 15_000 } });

  it("cost tab: no Giá niêm yết row, Giảm tối đa is a dash (order lines at 123,000, stored price 150,000)", async () => {
    view("tiktok", tiktokPage(150_000, [withDiscount(skuRow("TT-1", 123_000, 50_000))]), "tab=cp");
    const tab = await screen.findByTestId("sa-tab-cp");
    expect(within(screen.getByTestId("sa-waterfall")).queryByText("Giá niêm yết")).toBeNull();
    const pair = within(tab).getByText("Giảm tối đa").closest(".sa-pair") as HTMLElement;
    expect(pair.querySelector("b")).toHaveTextContent(/^—$/);
    expect(tab.textContent).not.toMatch(/12[,.]5|15,000|123,000/);
  });

  it("price block: Giảm tối đa is a dash", async () => {
    view("tiktok", tiktokPage(150_000, [withDiscount(skuRow("TT-1", 123_000, 50_000))]), "tab=hs");
    expect(await screen.findByTestId("sa-maxdisc")).toHaveTextContent(/^—$/);
  });

  it("Shopee keeps both", async () => {
    const page = product({ cost_and_floor: { ...product().cost_and_floor, skus: [withDiscount(skuRow("BEP-S5-CB", 123_000, 50_000))] } });
    const r = view("shopee", page, "tab=cp");
    const tab = await screen.findByTestId("sa-tab-cp");
    expect(within(tab).getByText("Giá niêm yết")).toBeInTheDocument();
    expect((within(tab).getByText("Giảm tối đa").closest(".sa-pair") as HTMLElement).querySelector("b")).toHaveTextContent("12.5");
    r.unmount();
    view("shopee", page, "tab=hs");
    expect(await screen.findByTestId("sa-maxdisc")).toHaveTextContent("12.5");
  });
});
