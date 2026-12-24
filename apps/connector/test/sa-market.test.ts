// ETL-I4 (D601) phase 1: the pure part of the ShopeeAnalytics (SA) market reader. Fixtures follow the
// 2026-12-23 logged-out capture's SHAPE (work/batch-1222-w4-market/evidence/sa-platform-capture-20261223.md)
// with invented values only: no real shop, product or number.
import { describe, expect, it } from "vitest";
import {
  buildSaMarketPost,
  classifySaAnswer,
  pickSaKeywords,
  SA_ROW_FIELDS,
  saBlockedPath,
  saEnabled,
  saMarketCall,
  saMarketPageUrl,
  trimSaMarketBody,
  type SaMarketPost,
} from "../src/platforms/shopee/sa-market";
import { SA_MAX_KEYWORDS_PER_RUN, SA_MARKET_DATASET, SA_ORIGIN } from "../src/platforms/shopee/config";
import fixture from "./fixtures/sa-market/market_index.json";

const T0 = Date.UTC(2026, 11, 23, 3, 0, 0); // 2026-12-23 10:00 GMT+7
const clone = <T>(v: T): T => JSON.parse(JSON.stringify(v)) as T;

describe("SA market: the page and its own call", () => {
  it("opens the market tool page for a keyword", () => {
    expect(SA_ORIGIN).toBe("https://www.shopeeanalytics.com");
    expect(saMarketPageUrl("nồi chiên")).toBe("https://www.shopeeanalytics.com/vn/search/market?keywords=n%E1%BB%93i%20chi%C3%AAn");
  });

  it("recognises only the page's own page-1 /api/market/index.php call", () => {
    expect(saMarketCall("https://www.shopeeanalytics.com/api/market/index.php?q=noi%20chien&limit=20&offset=0&sort=revenue_all")).toEqual({
      keyword: "noi chien",
    });
    expect(saMarketCall("/api/market/index.php?q=abc&limit=20&offset=0")).toEqual({ keyword: "abc" }); // relative, as the page calls it
    expect(saMarketCall("https://www.shopeeanalytics.com/api/market/index.php?q=abc&limit=20&offset=20")).toBeNull(); // page 2
    expect(saMarketCall("https://www.shopeeanalytics.com/api/market/history.php?ids=1,2")).toBeNull();
    expect(saMarketCall("https://www.shopeeanalytics.com/api/keyword_planner/")).toBeNull();
    expect(saMarketCall("https://evil.example/api/market/index.php?q=abc")).toBeNull();
    expect(saMarketCall("https://www.shopeeanalytics.com/api/market/index.php?limit=20")).toBeNull(); // no keyword
  });

  it("names a login or challenge page", () => {
    expect(saBlockedPath("/vn/search/market")).toBeNull();
    expect(saBlockedPath("/login")).toBe("login");
    expect(saBlockedPath("/vn/dang-nhap")).toBe("login");
    expect(saBlockedPath("/cdn-cgi/challenge-platform/h/b")).toBe("captcha");
    expect(saBlockedPath("/captcha")).toBe("captcha");
  });
});

describe("SA market: the server switch and the keywords", () => {
  const plan = {
    enabled: true,
    products: [{ item_id: "1", keywords: ["a", "b"] }, { item_id: "2", keywords: ["a", "c"] }],
    due_keywords: ["c"],
  };

  it("is off unless Juli's keyword answer says sa_enabled: true (a missing field is off)", () => {
    expect(saEnabled(null)).toBe(false);
    expect(saEnabled(plan)).toBe(false);
    expect(saEnabled({ ...plan, sa_enabled: false })).toBe(false);
    expect(saEnabled({ ...plan, sa_enabled: "true" as unknown as boolean })).toBe(false);
    expect(saEnabled({ ...plan, sa_enabled: true })).toBe(true);
  });

  it("opens only Juli's sa_due_keywords, deduplicated and capped per run (Q240)", () => {
    // the Shopee due list belongs to the Shopee market reader; SA reads its own list from Juli
    expect(pickSaKeywords({ ...plan, sa_enabled: true, sa_due_keywords: ["b"] })).toEqual(["b"]);
    expect(pickSaKeywords({ ...plan, sa_enabled: true, sa_due_keywords: ["c", "a"] })).toEqual(["c", "a"]);
    // Juli is the authority: a due keyword is read even when no product lists it
    expect(pickSaKeywords({ ...plan, sa_enabled: true, sa_due_keywords: ["z"] })).toEqual(["z"]);
    expect(pickSaKeywords({ ...plan, sa_enabled: true, sa_due_keywords: ["A b", " a  b ", "", "x".repeat(201), 7 as unknown as string] })).toEqual(["A b"]);
    expect(pickSaKeywords({ ...plan, sa_enabled: false, sa_due_keywords: ["b"] })).toEqual([]);
    const many = { enabled: false, sa_enabled: true, products: [], sa_due_keywords: Array.from({ length: 20 }, (_, i) => `k${i}`) };
    expect(pickSaKeywords(many)).toHaveLength(SA_MAX_KEYWORDS_PER_RUN);
    expect(SA_MAX_KEYWORDS_PER_RUN).toBeLessThanOrEqual(12);
  });

  it("opens nothing when the list is missing, empty or not a list: the weekly fallback is gone (Q240)", () => {
    expect(pickSaKeywords({ ...plan, sa_enabled: true })).toEqual([]);
    expect(pickSaKeywords({ ...plan, sa_enabled: true, sa_due_keywords: [] })).toEqual([]);
    expect(pickSaKeywords({ ...plan, sa_enabled: true, sa_due_keywords: "a" as unknown as string[] })).toEqual([]);
  });
});

describe("SA market: trimming the page's answer (A3)", () => {
  const trimmed = trimSaMarketBody(fixture) as unknown as { status: string; data: Record<string, unknown> };
  const rows = trimmed.data.sanPham as Record<string, unknown>[];

  it("keeps the camelCase field of every pair and only the allowed fields", () => {
    expect(rows).toHaveLength(3);
    for (const row of rows) {
      expect(Object.keys(row).sort()).toEqual([...SA_ROW_FIELDS].sort());
      expect(Object.keys(row).some((k) => k.includes("_") && k !== "cat_l1")).toBe(false);
    }
    expect(rows[0]).not.toHaveProperty("sellerInternalScore");
    expect(rows[0]).not.toHaveProperty("item_id");
    expect(rows[0]?.itemId).toBe("1000000001");
    expect(rows[0]?.catId).toBe("100001");
    expect(rows[0]?.price).toBe(899000); // whole VND, no divisor
  });

  it("keeps null as null, and a missing field is null", () => {
    expect(rows[0]?.sold7d).toBeNull();
    expect(rows[0]?.historicalSold).toBeNull();
    const body = clone(fixture);
    const first = body.data.sanPham[0] as Record<string, unknown>;
    delete first.rating;
    delete first.commissionRate;
    delete first.commission_rate;
    const out = trimSaMarketBody(body) as unknown as { data: { sanPham: Record<string, unknown>[] } };
    expect(out.data.sanPham[0]?.commissionRate).toBeNull();
    expect(out.data.sanPham[0]?.rating).toBeNull();
  });

  it("an untracked row (daysTracked 0) sends priceMin / priceMax / priceCv as null, never 0; daysTracked stays 0", () => {
    const untracked = rows[1] as Record<string, unknown>;
    expect(untracked.daysTracked).toBe(0);
    expect(untracked.priceMin).toBeNull();
    expect(untracked.priceMax).toBeNull();
    expect(untracked.priceCv).toBeNull();
    expect(untracked.growth).toBe(0); // growth can be a real 0
    expect(untracked.price).toBe(1250000);
  });

  it("a tracked row's 0 is real and kept", () => {
    const tracked = rows[2] as Record<string, unknown>;
    expect(tracked.daysTracked).toBe(30);
    expect(tracked.priceCv).toBe(0);
    expect(tracked.sold30d).toBe(0);
    expect(tracked.revenue30d).toBe(0);
  });

  it("keeps the shopName suffix verbatim (no shop-type field exists)", () => {
    expect(rows[1]?.shopName).toBe("Cua hang mau B (Cửa hàng chính hãng)");
  });

  it("keeps toanCanh / topShop / tuKhoa / phanTrang with their listed keys only, and drops the rest", () => {
    expect(Object.keys(trimmed.data).sort()).toEqual(["phanTrang", "sanPham", "toanCanh", "topShop", "tuKhoa"]);
    expect(trimmed.data.toanCanh).not.toHaveProperty("extraTile");
    expect((trimmed.data.toanCanh as Record<string, unknown>).soSanPham).toBe(3);
    expect(trimmed.data.topShop).toEqual([{ shop_id: "2000000001", shop_name: "Cua hang mau A", rv: 107880000, c: 1 }]);
    expect(trimmed.data.tuKhoa).toEqual({ goc: "noi chien mau", chuanHoa: "noi chien mau", mucKhop: "phrase", daNoiLong: false });
    expect(trimmed.data.phanTrang).toEqual({ limit: 20, offset: 0, sapXep: "revenue_all" });
    expect(JSON.stringify(trimmed)).not.toContain("mauPhanTich");
    expect(JSON.stringify(trimmed)).not.toContain("phone");
  });

  it("reads a snake_case-only field when the camelCase copy is absent", () => {
    const body = clone(fixture);
    const first = body.data.sanPham[0] as Record<string, unknown>;
    delete first.sold30d;
    const out = trimSaMarketBody(body) as unknown as { data: { sanPham: Record<string, unknown>[] } };
    expect(out.data.sanPham[0]?.sold30d).toBe(120);
  });

  it("is idempotent (the hook trims, the background trims again)", () => {
    expect(trimSaMarketBody(trimmed)).toEqual(trimmed);
  });
});

describe("SA market: the verdict on an answer (A2)", () => {
  it("ok only for a 2xx `success` answer with product rows", () => {
    expect(classifySaAnswer(200, fixture)).toEqual({ outcome: "ok" });
  });

  it("a 403 / 429 is blocked; another HTTP error is error", () => {
    expect(classifySaAnswer(403, null)).toEqual({ outcome: "blocked", reason: "captcha" });
    expect(classifySaAnswer(429, null)).toEqual({ outcome: "blocked", reason: "rate" });
    expect(classifySaAnswer(500, null)).toEqual({ outcome: "error", reason: "http_500" });
  });

  it("F3: a 503 (challenge / overload) is blocked like 403 / 429, not an error that opens the next tab", () => {
    expect(classifySaAnswer(503, null)).toEqual({ outcome: "blocked", reason: "unavailable" });
    expect(classifySaAnswer(503, "<html>wall</html>")).toEqual({ outcome: "blocked", reason: "unavailable" });
  });

  it("F3: a 2xx answer that is not JSON (an HTML wall page; the hook relays null) is blocked, not drift", () => {
    expect(classifySaAnswer(200, null)).toEqual({ outcome: "blocked", reason: "not_json" });
    expect(classifySaAnswer(200, "<html>")).toEqual({ outcome: "blocked", reason: "not_json" });
    expect(classifySaAnswer(200, [1, 2])).toEqual({ outcome: "blocked", reason: "not_json" });
  });

  it("a non-success answer or an empty product list is blocked, never zero demand", () => {
    expect(classifySaAnswer(200, { ...fixture, status: "error" })).toEqual({ outcome: "blocked", reason: "status" });
    const empty = clone(fixture);
    empty.data.sanPham = [];
    expect(classifySaAnswer(200, empty)).toEqual({ outcome: "blocked", reason: "empty" });
  });

  it("an answer of another shape, or an implausible price scale, is drift", () => {
    expect(classifySaAnswer(200, { status: "success", data: { products: [] } })).toEqual({ outcome: "drift", reason: "sanPham" });
    const noId = clone(fixture);
    delete (noId.data.sanPham[0] as Record<string, unknown>).itemId;
    delete (noId.data.sanPham[0] as Record<string, unknown>).item_id;
    expect(classifySaAnswer(200, noId)).toEqual({ outcome: "drift", reason: "sanPham[].itemId" });
    const scaled = clone(fixture);
    for (const row of scaled.data.sanPham as Record<string, unknown>[]) row.price = (row.price as number) * 100_000;
    expect(classifySaAnswer(200, scaled)).toEqual({ outcome: "drift", reason: "price_scale" });
  });
});

describe("SA market: the post contract", () => {
  it("one post per keyword: keyword, GMT+7 collected date, source_version, trimmed data, outcome", () => {
    const post: SaMarketPost = buildSaMarketPost({ keyword: "noi chien mau", httpStatus: 200, body: fixture, capturedAt: T0, version: "0.3.48" });
    expect(SA_MARKET_DATASET).toBe("shopeeanalytics_market");
    expect(post.dataset).toBe("shopeeanalytics_market");
    expect(post.keyword).toBe("noi chien mau");
    expect(post.collected_at).toBe("2026-12-23");
    expect(post.captured_at).toBe(new Date(T0).toISOString());
    expect(post.source_version).toBe("0.3.48");
    expect(post.outcome).toBe("ok");
    expect(post.data?.sanPham).toHaveLength(3);
    expect(post.data?.sanPham[1]?.priceMin).toBeNull();
  });

  it("a blocked / drift / error post carries no data, so nothing can be read as zero", () => {
    const empty = clone(fixture);
    empty.data.sanPham = [];
    const blocked = buildSaMarketPost({ keyword: "k", httpStatus: 200, body: empty, capturedAt: T0, version: "0.3.48" });
    expect(blocked).toMatchObject({ outcome: "blocked", reason: "empty", data: null });
    const drift = buildSaMarketPost({ keyword: "k", httpStatus: 200, body: { status: "success" }, capturedAt: T0, version: "0.3.48" });
    expect(drift).toMatchObject({ outcome: "drift", data: null });
  });

  it("the GMT+7 date rolls at 17:00 UTC", () => {
    const late = Date.UTC(2026, 11, 23, 17, 30, 0);
    expect(buildSaMarketPost({ keyword: "k", httpStatus: 200, body: fixture, capturedAt: late, version: "v" }).collected_at).toBe("2026-12-24");
  });
});
