import { render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { NavPlatform } from "../../../lib/app-navigation";
import { channelSplit, fakeApi, metricView, product } from "../../../lib/shopee-analytics/__tests__/fixtures";
import { ShopeeHostProvider, type ShopeeHost } from "../../../lib/shopee-analytics/context";
import { sellerLinks } from "../../../lib/shopee-analytics/links";
import type { ProductPage } from "../../../lib/shopee-analytics/types";
import { fakeBuilder } from "../../../lib/shopee-decisions/__tests__/builder-fixtures";
import { fakeReco } from "../../../lib/shopee-decisions/__tests__/fixtures";
import { PhanTichPageView } from "../phan-tich-view";
import { ProductPageView } from "../product-page";
import { TongQuanView } from "../tong-quan";
import { params, renderWith } from "./harness";

/**
 * Owner #256 / #72: a TikTok shop shows nothing that calls a Shopee-only route, and no Shopee wording on
 * the named screens. A Shopee shop keeps every item.
 */

/** A TikTok product page as the API answers it: stored price / stock only, no cards, no sources. */
function tiktokPage(price: number | null, stock: number | null): ProductPage {
  const base = product();
  return product({
    header: {
      ...base.header,
      product_id: "1729000000000000001",
      seller_sku: null,
      status: null,
      images: [],
      price: { list: price, current: null, promo_label: null, source: price === null ? null : "products", captured_at: null },
      stock: { value: stock, age_days: null, stale: false },
      reputation: { rating: null, rating_count: null, likes: null, sold_total: null },
      variations: [],
      missing_fields: ["status"],
    },
    cost_and_floor: { ...base.cost_and_floor, skus: [] },
  });
}

function productHost(platform: NavPlatform, page: ProductPage) {
  const reco = fakeReco();
  const builder = fakeBuilder();
  const marketFetch = vi.fn(async () => new Response(JSON.stringify({ detail: "refused" }), { status: 409 }));
  const host: ShopeeHost = {
    api: { ...fakeApi({ product: page }), marketScope: { base: "/v1/demo/shopee", token: "t", fetchImpl: marketFetch as unknown as typeof fetch } },
    links: sellerLinks,
    shopKey: `shop-${platform}`,
    shopName: "Shop gia dụng",
    platform,
    reco,
    builder,
  };
  return { host, reco, builder, marketFetch };
}

function renderProduct(platform: NavPlatform, page: ProductPage, query = "tab=dx") {
  const made = productHost(platform, page);
  const view = render(
    <ShopeeHostProvider host={made.host}>
      <ProductPageView id={page.header.product_id} params={new URLSearchParams(query)} />
    </ShopeeHostProvider>,
  );
  return { ...made, ...view };
}

describe("S1 · the product page", () => {
  it("TikTok: no Đề xuất tab, no Tự tạo, no card request; an old ?tab=dx opens Hiệu suất", async () => {
    const { reco, container } = renderProduct("tiktok", tiktokPage(150_000, 12));
    await screen.findByTestId("sa-tab-hs");
    expect(screen.queryByRole("link", { name: /^Đề xuất/ })).toBeNull();
    expect(container.textContent).not.toMatch(/Tự tạo/);
    expect(reco.calls).toHaveLength(0);
  });

  it("TikTok: no So sánh phân loại and no market price, and neither is asked for", async () => {
    const page = tiktokPage(150_000, 12);
    const { builder, marketFetch, container } = renderProduct("tiktok", { ...page, cost_and_floor: product().cost_and_floor }, "tab=ng&cmp=1");
    await screen.findByTestId("sa-variations");
    expect(screen.queryByTestId("p2-expand")).toBeNull();
    expect(screen.queryByTestId("sa-market-price")).toBeNull();
    expect(container.textContent).not.toMatch(/So sánh phân loại|Giá thị trường/);
    expect(builder.calls).toHaveLength(0);
    expect(marketFetch).not.toHaveBeenCalled();
  });

  it("Shopee keeps the Đề xuất tab, So sánh phân loại and the market price", async () => {
    const { reco, marketFetch } = renderProduct("shopee", product(), "tab=ng");
    await screen.findByTestId("sa-variations");
    expect(screen.getByRole("link", { name: /^Đề xuất/ })).toBeInTheDocument();
    expect(screen.getByTestId("p2-expand")).toBeInTheDocument();
    expect(screen.getByTestId("sa-market-price")).toBeInTheDocument();
    await waitFor(() => expect(reco.calls.length).toBeGreaterThan(0));
    await waitFor(() => expect(marketFetch).toHaveBeenCalled());
  });
});

describe("S3 / S7 · price and stock on a TikTok product page", () => {
  it("shows the stored price and stock, with no Shopee wording and no source line", async () => {
    const { container } = renderProduct("tiktok", tiktokPage(150_000, 12), "tab=hs");
    expect(await screen.findByTestId("sa-price")).toHaveTextContent("150,000 đ");
    expect(screen.getByTestId("sa-stock")).toHaveTextContent("12");
    expect(screen.queryByTestId("sa-price-fresh")).toBeNull();
    expect(screen.queryByTestId("sa-reputation")).toBeNull();
    expect(screen.queryByTestId("sa-missing-fields")).toBeNull();
    expect(screen.queryByTestId("sa-variations")).toBeNull();
    for (const id of ["sa-hero", "sa-price", "sa-stock"]) expect(screen.getByTestId(id).textContent).not.toMatch(/Shopee|Seller Centre/);
    expect(screen.getByTestId("sa-price").textContent).not.toMatch(/chưa|Đang bán|Nhập giá vốn/);
    expect(container.querySelector('a[href*="shopee"]')).toBeNull();
  });

  it("no stored value is a dash, never 0, with no explanation", async () => {
    renderProduct("tiktok", tiktokPage(null, null), "tab=hs");
    const price = await screen.findByTestId("sa-price");
    const stock = screen.getByTestId("sa-stock");
    expect(price.querySelector(".sa-price__big")).toHaveTextContent(/^—$/);
    expect(stock.querySelector(".sa-price__big")).toHaveTextContent(/^—$/);
    expect(stock.textContent).not.toMatch(/chưa|Chưa|Shopee|sản phẩm/);
    expect(price.textContent).not.toMatch(/chưa|Chưa|(^|[^\d.,])0\s?đ/);
  });

  it("a stored 0 stock is 0", async () => {
    renderProduct("tiktok", tiktokPage(150_000, 0), "tab=hs");
    await screen.findByTestId("sa-stock");
    expect(screen.getByTestId("sa-stock").querySelector(".sa-price__big")).toHaveTextContent(/^0$/);
  });

  it("Shopee keeps the Seller Centre link, the reputation block and the source line", async () => {
    renderProduct("shopee", product(), "tab=hs");
    expect(await screen.findByTestId("sa-price-fresh")).toHaveTextContent("Seller Centre qua Juli Connector");
    expect(screen.getByRole("link", { name: "Mở trong Seller Centre ↗" })).toBeInTheDocument();
    expect(screen.getByTestId("sa-reputation")).toBeInTheDocument();
    expect(screen.getByTestId("sa-hero")).toHaveTextContent("35/120 ký tự");
  });
});

describe("S1 / S7 · Phân tích", () => {
  it("TikTok: no Tự tạo on a channel, product or KOL row, and every row keeps its columns", async () => {
    const { container } = renderWith(<PhanTichPageView params={params("metric=gmv")} />, fakeApi(), { platform: "tiktok" });
    await screen.findByTestId("pt-channels");
    await screen.findByTestId("pt-kol");
    expect(container.textContent).not.toMatch(/Tự tạo/);
    const head = screen.getByTestId("pt-channels").querySelector(".jp-grid--head")!;
    const rows = screen.getAllByTestId(/^pt-channel-/).filter((e) => e.classList.contains("jp-grid"));
    expect(rows.length).toBeGreaterThan(1);
    for (const row of rows) expect(row.children.length).toBe(head.children.length);
    const kolHead = screen.getByTestId("pt-kol").querySelector(".jp-grid--head")!;
    for (const row of screen.getAllByTestId(/^pt-kol-k/)) expect(row.children.length).toBe(kolHead.children.length);
    // a row that has cards keeps its link
    expect(screen.getByTestId("pt-channel-the_san_pham")).toHaveTextContent("Đề xuất (3) ›");
  });

  it("Shopee keeps Tự tạo", async () => {
    renderWith(<PhanTichPageView params={params("metric=gmv")} />, fakeApi());
    expect(await screen.findByTestId("pt-channel-live")).toHaveTextContent("Tự tạo ›");
    expect((await screen.findByTestId("pt-kol")).textContent).toMatch(/Tự tạo ›/);
  });

  it("TikTok: ad rows carry no Báo cáo DVHT badge", async () => {
    const view = metricView({ metric: "gmv" });
    expect(view.channels.some((c) => c.ad_base === "ads_report")).toBe(true);
    const { container } = renderWith(<PhanTichPageView params={params("metric=gmv")} />, fakeApi({ metricView: view }), { platform: "tiktok" });
    await screen.findByTestId("pt-channels");
    expect(container.textContent).not.toMatch(/DVHT/);
  });

  it("Shopee keeps the badge", async () => {
    renderWith(<PhanTichPageView params={params("metric=gmv")} />, fakeApi());
    expect(await screen.findByTestId("pt-channel-ads_product")).toHaveTextContent("Báo cáo DVHT");
  });
});

describe("S1 / S7 · Tổng quan", () => {
  it("TikTok: no Tải Excel", async () => {
    renderWith(<TongQuanView params={params()} />, fakeApi(), { platform: "tiktok" });
    await screen.findByTestId("sa-channels");
    expect(screen.queryByTestId("sa-export")).toBeNull();
    expect(screen.queryByText("Tải Excel")).toBeNull();
  });

  it("TikTok: no Báo cáo DVHT on an ad row or on the ad cost line", async () => {
    const split = channelSplit();
    expect(split.rows.some((r) => r.ad_base === "ads_report")).toBe(true);
    const { container } = renderWith(<TongQuanView params={params()} />, fakeApi({ split }), { platform: "tiktok" });
    await screen.findByTestId("sa-channels");
    expect(container.textContent).not.toMatch(/Báo cáo DVHT/);
    expect(within(screen.getByTestId("sa-tiles")).getByTestId("sa-cost-ads").textContent).not.toMatch(/DVHT/);
  });

  it("Shopee keeps Tải Excel and the badge", async () => {
    renderWith(<TongQuanView params={params()} />, fakeApi());
    await screen.findByTestId("sa-channels");
    expect(screen.getByTestId("sa-export")).toHaveTextContent("Tải Excel");
    expect(screen.getByTestId("sa-base-ads_product")).toHaveTextContent("Báo cáo DVHT");
    expect(screen.getByTestId("sa-cost-ads")).toHaveTextContent("Báo cáo DVHT");
  });
});
