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

describe("FX3 · on TikTok the only list price is the stored one", () => {
  const cell = (sku: string) => screen.getByTestId(`sa-var-${sku}`).children[1] as HTMLElement;
  const waterfallList = () => within(screen.getByTestId("sa-waterfall")).getByText("Giá niêm yết").nextElementSibling as HTMLElement;

  it("one variation: the header, the variations table and Chi phí & giá sàn show the stored price", async () => {
    view("tiktok", tiktokPage(150_000, [skuRow("TT-1", 123_000, 50_000)]), "tab=cp");
    await screen.findByTestId("sa-tab-cp");
    expect(screen.getByTestId("sa-price").querySelector(".sa-price__big")).toHaveTextContent("150,000 đ");
    expect(cell("TT-1")).toHaveTextContent(/^150,000 đ$/);
    expect(waterfallList()).toHaveTextContent(/^150,000 đ$/);
    expect(screen.getByTestId("sa-gauge")).toHaveTextContent("niêm yết 150,000 đ");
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
    expect(waterfallList()).toHaveTextContent(/^—$/);
    expect(screen.getByTestId("sa-gauge")).toHaveTextContent("niêm yết —");
    expect(screen.getByTestId("sa-gauge").querySelector(".sa-gauge__tick--list")).toBeNull();
    for (const id of ["sa-variations", "sa-tab-cp"]) expect(screen.getByTestId(id).textContent).not.toMatch(/12[34],000/);
  });

  it("Shopee keeps the order lines' list price in the table and the waterfall", async () => {
    const page = product({ cost_and_floor: { ...product().cost_and_floor, skus: [skuRow("BEP-S5-CB", 123_000, 50_000)] } });
    view("shopee", page, "tab=cp");
    await screen.findByTestId("sa-tab-cp");
    expect(cell("BEP-S5-CB")).toHaveTextContent(/^123,000 đ$/);
    expect(waterfallList()).toHaveTextContent(/^123,000 đ$/);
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
