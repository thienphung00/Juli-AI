import { render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { barPercent, fetchMarketPrice, markerPosition, marketUrl, type MarketPrice } from "../../../lib/shopee-analytics/market-price";
import { MarketPriceBlock, MarketPriceView } from "../market-price-block";
import { MarketPriceMarker } from "../market-price-marker";

const ready: MarketPrice = {
  item_id: "1001",
  name: "Găng tay",
  available: true,
  reason: null,
  keyword: "găng tay cao su",
  collected_on: "2026-11-03",
  age_days: 2,
  stale: false,
  stale_after_days: 14,
  unit: { key: "hop", label: "hộp", per_label: "giá / hộp" },
  own: { variation_id: "", selling_price: 90000, price_min: 90000, price_max: 270000, pack_count: 1, price_per_unit: 90000 },
  market: { n_similar: 18, median: 82000, p25: 70000, p75: 95000, own_vs_median_pct: 9.8, position: "within" },
  closest: [1, 2, 3, 4, 5, 6].map((i) => ({ item_id: String(i), name: `SP tương tự ${i}`, shop_name: `Shop ${i}`, price: 80000 + i, price_min: null, price_max: null, pack_count: 1, price_per_unit: 80000 + i, sold_monthly: i === 2 ? null : 100 * i, sold_lifetime: 5000, position: i, is_ad: false })),
  marker: null,
  note: null,
};

const json = (body: unknown, status = 200) => vi.fn(async () => ({ ok: status < 300, status, json: async () => body }) as unknown as Response);

describe("Giá thị trường (P92 B-10)", () => {
  it("markerPosition and barPercent are pure and never guess", () => {
    expect(markerPosition(60000, { p25: 70000, p75: 95000 })).toBe("below_p25");
    expect(markerPosition(80000, { p25: 70000, p75: 95000 })).toBe("within");
    expect(markerPosition(99000, { p25: 70000, p75: 95000 })).toBe("above_p75");
    expect(markerPosition(null, { p25: 70000, p75: 95000 })).toBeNull();
    expect(markerPosition(80000, { p25: null, p75: 95000 })).toBeNull();
    expect(barPercent(5, 0, 10)).toBe(50);
    expect(barPercent(50, 0, 10)).toBe(100);
    expect(barPercent(5, 10, 10)).toBeNull();
  });

  it("builds the Demo and Ops urls (an Ops analytics base is accepted) and the lightweight builder one", () => {
    expect(marketUrl("/v1/demo/shopee", "1001")).toBe("/v1/demo/shopee/products/1001/market-price");
    expect(marketUrl("/v1/ops/shops/s1/shopee/analytics", "1001", { variationId: "v3", price: 88000.4 })).toBe("/v1/ops/shops/s1/shopee/products/1001/market-price?variation_id=v3&price=88000");
    expect(marketUrl("/v1/demo/shopee", "1001", { range: true, price: 88000 })).toBe("/v1/demo/shopee/builder/products/1001/market-range?price=88000");
  });

  it("shows unit, median, P25-P75, keyword, date and only the 5 closest listings", () => {
    render(<MarketPriceView data={ready} />);
    expect(screen.getByTestId("market-own")).toHaveTextContent("90,000 đ");
    expect(screen.getByTestId("market-median")).toHaveTextContent("82,000 đ");
    expect(screen.getByTestId("market-range")).toHaveTextContent("P25 70,000 đ – P75 95,000 đ (giá / hộp)");
    expect(screen.getByText("Từ khoá: găng tay cao su")).toBeInTheDocument();
    expect(screen.getByText("Thu thập 03/11/2026")).toBeInTheDocument();
    expect(screen.queryByText("cũ", { exact: false })).toBeNull();
    const rows = screen.getByTestId("market-closest").querySelectorAll("tbody tr");
    expect(rows).toHaveLength(5);
    expect(rows[1]).toHaveTextContent("—");
    expect(screen.getByTestId("market-bar-own")).toBeInTheDocument();
  });

  it("the seller's aggregate-only body shows median, average and count, and never a range, a bar or listings", () => {
    const seller: MarketPrice = {
      item_id: "1001",
      name: "Găng tay",
      available: true,
      reason: null,
      keyword: "găng tay cao su",
      collected_on: "2026-11-03",
      age_days: 2,
      stale: false,
      stale_after_days: 14,
      unit: ready.unit,
      own: ready.own,
      market: { n_similar: 18, median: 82000, average: 85500, own_vs_median_pct: 9.8, own_vs_average_pct: 5.3 },
      marker: null,
      note: null,
    };
    render(<MarketPriceView data={seller} />);
    expect(screen.getByTestId("market-median")).toHaveTextContent("82,000 đ");
    expect(screen.getByTestId("market-average")).toHaveTextContent("85,500 đ");
    expect(screen.getByTestId("market-average")).toHaveTextContent("+5.3 % so với trung bình");
    expect(screen.getByText("18 sản phẩm tương tự")).toBeInTheDocument();
    expect(screen.queryByTestId("market-range")).toBeNull();
    expect(screen.queryByTestId("market-bar")).toBeNull();
    expect(screen.queryByTestId("market-closest")).toBeNull();
    expect(screen.queryByText(/P25|P75/)).toBeNull();
  });

  it("stale data keeps its date and gets the 'cũ' chip", () => {
    render(<MarketPriceView data={{ ...ready, stale: true, age_days: 20, collected_on: "2026-10-16" }} />);
    expect(screen.getByText("cũ · 20 ngày")).toBeInTheDocument();
    expect(screen.getByText("Thu thập 16/10/2026")).toBeInTheDocument();
  });

  it.each([
    ["no_keyword", "chưa có từ khoá chính"],
    ["no_capture", "Chưa đọc được trang tìm kiếm"],
    ["no_similar", "Chưa có sản phẩm tương tự"],
    ["market_closed", "Không đọc được dữ liệu thị trường"],
  ] as const)("absent data (%s) says why and shows no number", (reason, text) => {
    render(<MarketPriceView data={{ item_id: "1", available: false, reason, market: null, closest: null, marker: null }} />);
    expect(screen.getByTestId("market-absent")).toHaveTextContent(text);
    expect(screen.queryByTestId("market-median")).toBeNull();
  });

  it("the block loads through the scope's token and shop header", async () => {
    const fetchImpl = json(ready);
    render(<MarketPriceBlock itemId="1001" scope={{ base: "/v1/demo/shopee", token: "tok", shopId: "shop-1", fetchImpl }} />);
    expect(await screen.findByTestId("market-ready")).toBeInTheDocument();
    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/v1/demo/shopee/products/1001/market-price");
    expect(init.headers).toMatchObject({ Authorization: "Bearer tok", "X-Shop-Id": "shop-1" });
  });

  it("a failed call says so instead of inventing numbers", async () => {
    const fetchImpl = json({ detail: { code: "x", message: "boom" } }, 500);
    render(<MarketPriceBlock itemId="1001" scope={{ base: "/v1/demo/shopee", token: "t", fetchImpl }} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Chưa tải được giá thị trường");
    await expect(fetchMarketPrice({ base: "/v1/demo/shopee", token: "t", fetchImpl }, "1")).rejects.toThrow("boom");
  });

  it("the builder marker uses market-range with the drafted price and shows where it sits", async () => {
    const body: MarketPrice = { ...ready, closest: null, marker: { price: 99000, pack_count: 1, price_per_unit: 99000, position: "above_p75", vs_median_pct: 20.7 } };
    const fetchImpl = json(body);
    render(<MarketPriceMarker draftPrice={99000} itemId="1001" scope={{ base: "/v1/ops/shops/s1/shopee", token: "t", fetchImpl }} variationId="v3" />);
    const marker = await screen.findByTestId("market-marker");
    expect(marker).toHaveTextContent("trên khoảng phổ biến");
    expect(marker).toHaveTextContent("+20.7 % so với trung vị");
    await waitFor(() => expect(fetchImpl).toHaveBeenCalledTimes(1));
    expect((fetchImpl.mock.calls[0] as unknown as [string])[0]).toBe("/v1/ops/shops/s1/shopee/builder/products/1001/market-range?variation_id=v3&price=99000");
  });

  it("the builder marker with no capture shows the reason", async () => {
    const fetchImpl = json({ item_id: "1", available: false, reason: "no_capture", market: null, closest: null, marker: null });
    render(<MarketPriceMarker draftPrice={50000} itemId="1" scope={{ base: "/v1/demo/shopee", token: "t", fetchImpl }} />);
    expect(await screen.findByTestId("market-marker-absent")).toHaveTextContent("Chưa đọc được trang tìm kiếm");
  });

  describe("Cạnh Tranh rows (SCA-U1)", () => {
    const sc = (over: Partial<NonNullable<MarketPrice["closest"]>[number]>) => ({ item_id: "sc1", name: "Đối thủ", shop_name: null, price: 70000, price_min: null, price_max: null, pack_count: 1, price_per_unit: 70000, sold_monthly: null, sold_lifetime: null, position: 1, source: "sc" as const, units_sold: 1234, ...over });
    const withSc = (rows: NonNullable<MarketPrice["closest"]>): MarketPrice => ({ ...ready, note: "ghi chú từ máy chủ", closest: [...rows, ...(ready.closest ?? []).slice(0, 1)] });
    const cells = (tr: Element) => Array.from(tr.querySelectorAll("td")).map((td) => td.textContent);

    it("U1-A1: rows show stored price and units sold under 'Đã bán', never under 'Đã bán/tháng'; note is the server's", () => {
      render(<MarketPriceView data={withSc([sc({})])} />);
      const table = screen.getByTestId("market-closest");
      const heads = Array.from(table.querySelectorAll("th")).map((th) => th.textContent);
      expect(heads).toEqual(["Sản phẩm", "Shop", "Giá", "giá / hộp", "Đã bán/tháng", "Đã bán"]);
      const [scRow, searchRow] = Array.from(table.querySelectorAll("tbody tr"));
      expect(cells(scRow)).toEqual(["Đối thủ", "—", "70,000 đ", "70,000 đ", "—", "1,234"]);
      expect(cells(searchRow)[4]).toBe("100");
      expect(cells(searchRow)[5]).toBe("—");
      expect(screen.getByText("ghi chú từ máy chủ")).toBeInTheDocument();
      expect(screen.getByText("Thu thập 03/11/2026")).toBeInTheDocument();
    });

    it("U1-A4: a missing price or sold shows a dash, never 0; a range shows min–max", () => {
      render(<MarketPriceView data={withSc([sc({ item_id: "a", price: null, price_per_unit: null, units_sold: null }), sc({ item_id: "b", price: null, price_min: 60000, price_max: 90000, position: 2 })])} />);
      const [a, b] = Array.from(screen.getByTestId("market-closest").querySelectorAll("tbody tr"));
      expect(cells(a)).toEqual(["Đối thủ", "—", "—", "—", "—", "—"]);
      expect(a.textContent).not.toMatch(/(^|\D)0(\D|$)/);
      expect(cells(b)[2]).toBe("60,000 đ – 90,000 đ");
    });

    it("a row with only price_min (no price, or min = max) shows that price in Giá, as its per-unit price does", () => {
      render(<MarketPriceView data={withSc([sc({ item_id: "a", price: null, price_min: 65000 }), sc({ item_id: "b", price: null, price_min: 72000, price_max: 72000, price_per_unit: 72000, position: 2 })])} />);
      const [a, b] = Array.from(screen.getByTestId("market-closest").querySelectorAll("tbody tr"));
      expect(cells(a)[2]).toBe("65,000 đ");
      expect(cells(b)[2]).toBe("72,000 đ");
      expect(cells(b)[3]).toBe("72,000 đ");
    });

    it("search-only body: no 'Đã bán' column, old hint; with Cạnh Tranh rows: the approved hint", async () => {
      const { unmount } = render(<MarketPriceBlock itemId="1001" scope={{ base: "/v1/demo/shopee", token: "t", fetchImpl: json(ready) }} />);
      await screen.findByTestId("market-ready");
      expect(screen.queryByText("Đã bán", { selector: "th" })).toBeNull();
      expect(screen.getByText("Giá trên một đơn vị (hộp, cái, ml…) so với trang 1 kết quả tìm kiếm Shopee")).toBeInTheDocument();
      unmount();
      render(<MarketPriceBlock itemId="1001" scope={{ base: "/v1/ops/shops/s1/shopee", token: "t", fetchImpl: json(withSc([sc({})])) }} />);
      await screen.findByTestId("market-ready");
      expect(screen.getByText("Giá trên một đơn vị (hộp, cái, ml…) so với trang 1 kết quả tìm kiếm và Sản phẩm cạnh tranh của Shopee")).toBeInTheDocument();
    });

    it("D699: the seller body with competitors_counted gets the approved hint, still no rows", async () => {
      const seller: MarketPrice = { item_id: "1001", name: "Găng tay", available: true, reason: null, keyword: "k", collected_on: "2026-11-03", age_days: 2, stale: false, unit: ready.unit, own: ready.own, market: { n_similar: 6, median: 82000, average: 85500, own_vs_median_pct: 9.8, own_vs_average_pct: 5.3 }, marker: null, note: null, competitors_counted: true };
      render(<MarketPriceBlock itemId="1001" scope={{ base: "/v1/demo/shopee", token: "t", fetchImpl: json(seller) }} />);
      await screen.findByTestId("market-ready");
      expect(screen.getByText("Giá trên một đơn vị (hộp, cái, ml…) so với trang 1 kết quả tìm kiếm và Sản phẩm cạnh tranh của Shopee")).toBeInTheDocument();
      expect(screen.queryByTestId("market-closest")).toBeNull();
    });

    it("U1-A5: the seller body (aggregates only) renders no row, shop, title or item id", () => {
      const seller: MarketPrice = { item_id: "1001", name: "Găng tay", available: true, reason: null, keyword: "k", collected_on: "2026-11-03", age_days: 2, stale: false, unit: ready.unit, own: ready.own, market: { n_similar: 6, median: 82000, average: 85500, own_vs_median_pct: 9.8, own_vs_average_pct: 5.3 }, marker: null, note: null };
      const { container } = render(<MarketPriceView data={seller} />);
      expect(screen.getByText("6 sản phẩm tương tự")).toBeInTheDocument();
      expect(screen.queryByTestId("market-closest")).toBeNull();
      expect(container.textContent).not.toMatch(/Đã bán|Đối thủ|sc1/);
    });
  });

  describe("D737: the pinned-card chip", () => {
    const row = (over: Partial<NonNullable<MarketPrice["closest"]>[number]>) => ({ item_id: "p1", name: "Ghim", shop_name: "Shop", price: 80000, price_min: null, price_max: null, pack_count: 1, price_per_unit: 80000, sold_monthly: 1, sold_lifetime: 1, position: 1, keyword: "găng tay cao su", ...over });
    const withRows = (rows: NonNullable<MarketPrice["closest"]>): MarketPrice => ({
      ...ready,
      keywords: [{ keyword: "găng tay cao su", collected_on: "2026-11-03", age_days: 2, stale: false, n_cards: 9, n_similar: 9 }],
      closest: rows,
    });

    it("an earlier pinned card shows exactly 'ghim · dd/mm'; today's pinned card and other rows show none", () => {
      render(
        <MarketPriceView
          data={withRows([
            row({ item_id: "p1", why: "pin", collected_on: "2026-10-28" }),
            row({ item_id: "p2", why: "pin", collected_on: "2026-11-03" }),
            row({ item_id: "t1", why: "top", collected_on: "2026-11-03" }),
            row({ item_id: "t2" }),
          ])}
        />,
      );
      const chips = screen.getAllByTestId("market-pin-chip");
      expect(chips).toHaveLength(1);
      expect(chips[0].textContent).toBe("ghim · 28/10");
      const rows = screen.getByTestId("market-closest").querySelectorAll("tbody tr");
      expect(rows[0].contains(chips[0])).toBe(true);
    });
  });
});
