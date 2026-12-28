// SYNTHETIC fixture of the recon-guessed shape of the public search answer
// (docs/integrations/shopee/market-search-recon.md): not a real capture.
import { describe, expect, it } from "vitest";
import { isMarketMessage } from "../src/platforms/shopee/content/messages";
import { MARKET_CARD_PRICE_DIVISOR, MARKET_CHANNEL, MARKET_ORIGIN, marketActive } from "../src/platforms/shopee/config";
import { ingestBody } from "../src/platforms/shopee/ingest/client";
import {
  classifyAnswer,
  mapMarketSearch,
  marketCardCount,
  marketBlockedPath,
  pickKeywords,
  sameKeyword,
  searchCall,
  searchPageUrl,
  trimSearchBody,
} from "../src/platforms/shopee/market";
import fixture from "./fixtures/market/search_items.json";
// Made-up values on the verified field paths of the 01/12 read-only capture of the current answer
// (docs/integrations/shopee/market-search-recon.md).
import current from "./fixtures/market/search_items_current.json";

const NOW = Date.UTC(2026, 10, 5, 3, 0, 0);
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const clone = (): any => JSON.parse(JSON.stringify(fixture));
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const cloneCurrent = (): any => JSON.parse(JSON.stringify(current));

describe("mapMarketSearch", () => {
  it("maps page-1 cards to rows with true positions, VND and the ad flag", () => {
    const post = mapMarketSearch("găng tay cao su", fixture, NOW);
    expect(post.drift).toBeNull();
    expect(post).toMatchObject({ dataset: "market_search", date: "2026-11-05", orderType: null, granularity: "period" });
    expect(post.rows).toHaveLength(3);
    expect(post.rows[0]).toEqual({
      keyword: "găng tay cao su",
      sort: "relevancy",
      page: 1,
      pos: 1,
      is_ad: false,
      item_id: "1000001",
      title: "Găng tay cao su loại 1",
      price: 130000,
      shop_id: "555001",
      shop_title: "Shop mẫu 1",
      price_min: 129000,
      price_max: 149000,
      price_before_discount: 159000,
      discount_pct: 18.2,
      rating: 4.87,
      sold_monthly: 95,
      sold_lifetime: 1201,
      sold_text: "Đã bán 95/tháng",
      image_id: "vn-11134207-synthetic-1",
    });
    // 0.3.56: the fixture's third card has an adsid but no display_ad_tag: a tracking field, not an ad (capture 2026-12-27)
    expect(post.rows[2]).toMatchObject({ pos: 3, is_ad: false });
    // no range when min == max (here 0 / 0 is not a range) and sold falls back to `sold`
    expect(post.rows[1]).not.toHaveProperty("price_min");
    expect(post.rows[1]).toMatchObject({ sold_monthly: 82 });
    // nothing outside the contract, never a string in extra
    expect(JSON.stringify(post.rows)).not.toContain("user_secret");
    expect(post.rows.every((r) => !("extra" in r))).toBe(true);
  });

  it("builds the ingest body the gateway expects", () => {
    const body = ingestBody(mapMarketSearch("k", fixture, NOW), "0.3.5", NOW);
    expect(body.period).toEqual({ start: "2026-11-05", end: "2026-11-05", granularity: "period" });
    expect(body.order_type).toBeNull();
  });

  it("an empty list is a real empty result: no rows, no drift", () => {
    const post = mapMarketSearch("k", { error: null, items: [] }, NOW);
    expect(post.rows).toEqual([]);
    expect(post.drift).toBeNull();
  });

  it("no card list is drift (items missing)", () => {
    const post = mapMarketSearch("k", { error: null, other: 1 }, NOW);
    expect(post.drift).toEqual({ unexpected: [], missing: ["items"] });
    expect(post.rows).toEqual([]);
  });

  it("a card without item id, name or price is drift and posts nothing", () => {
    const body = clone();
    delete body.items[1].item_basic.itemid;
    delete body.items[0].item_basic.name;
    delete body.items[2].item_basic.price;
    delete body.items[2].item_basic.price_min;
    const post = mapMarketSearch("k", body, NOW);
    expect(post.drift?.missing.sort()).toEqual(["items[].itemid", "items[].name", "items[].price"]);
    expect(post.rows).toEqual([]);
  });

  it("a wrong price scale is drift (too large and too small)", () => {
    const big = clone();
    for (const it of big.items) it.item_basic.price = it.item_basic.price * 10_000;
    expect(mapMarketSearch("k", big, NOW).drift?.unexpected).toEqual(["market:price_scale"]);
    const small = clone();
    for (const it of small.items) it.item_basic.price = 129000; // sent as plain VND: 1 d after the divisor
    expect(mapMarketSearch("k", small, NOW).drift?.unexpected).toEqual(["market:price_scale"]);
  });
});

describe("mapMarketSearch: Shopee's current answer (item_basic null)", () => {
  it("reads every verified path, in dong at VND x 100 000", () => {
    expect(MARKET_CARD_PRICE_DIVISOR).toBe(100_000);
    const post = mapMarketSearch("k", current, NOW);
    expect(post.drift).toBeNull();
    expect(post.rows[0]).toEqual({
      keyword: "k",
      sort: "relevancy",
      page: 1,
      pos: 1,
      is_ad: false,
      item_id: "2000001",
      category: "100001",
      shop_id: "666001",
      shop_title: "Shop mẫu 1",
      title: "Hộp đựng mẫu loại 1",
      price: 130000,
      price_before_discount: 160000,
      discount_pct: 19,
      rating: 4.88,
      sold_monthly: 95,
      sold_lifetime: 1201,
      sold_text: "95 đã bán/tháng",
      image_id: "vn-00000000-made-up-1",
    });
  });

  it("what a card does not state is absent, never 0; a stated zero sold count stays", () => {
    const [, second, third] = mapMarketSearch("k", current, NOW).rows;
    // no discount: discount 0 and a null struck price are left out
    expect(second).toEqual({
      keyword: "k",
      sort: "relevancy",
      page: 1,
      pos: 2,
      is_ad: false,
      item_id: "2000002",
      category: "100001",
      shop_id: "666002",
      shop_title: "Shop mẫu 2",
      title: "Hộp đựng mẫu loại 2",
      price: 131000,
      rating: 5,
      sold_monthly: 0,
      sold_lifetime: 0,
      sold_text: "0 đã bán/tháng",
      image_id: "vn-00000000-made-up-2",
    });
    // no sold counts, shop name or image; rating_star 0 is "not rated"
    expect(third).toEqual({
      keyword: "k",
      sort: "relevancy",
      page: 1,
      pos: 3,
      is_ad: false,
      item_id: "2000003",
      category: "100001",
      shop_id: "666003",
      title: "Hộp đựng mẫu loại 3",
      price: 132000,
    });
  });

  it("marks an ad on a non-zero display_ad_tag only; the tracking keys mark nothing (0.3.56)", () => {
    for (const key of ["adsid", "campaignid", "ads_keyword", "deduction_info"]) {
      const body = cloneCurrent();
      body.items[1][key] = key === "ads_keyword" || key === "deduction_info" ? "x" : 7;
      expect(mapMarketSearch("k", body, NOW).rows.map((r) => r.is_ad)).toEqual([false, false, false]);
      expect(mapMarketSearch("k", trimSearchBody(body), NOW).rows.map((r) => r.is_ad)).toEqual([false, false, false]);
    }
    const body = cloneCurrent();
    body.total_ads_count = 1; // INFERRED shape, see c0356-isad.test.ts
    body.items[1].display_ad_tag = 1;
    expect(mapMarketSearch("k", body, NOW).rows.map((r) => r.is_ad)).toEqual([false, true, false]);
    expect(mapMarketSearch("k", trimSearchBody(body), NOW).rows.map((r) => r.is_ad)).toEqual([false, true, false]);
  });

  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const unverified: [string, (card: any) => void][] = [
    ["a hidden price text beside the price", (c) => (c.item_data.item_card_display_price.hidden_price_display_text = "?")],
    ["a hidden price text on the shown copy", (c) => (c.item_card_displayed_asset.display_price.hidden_price_display_text = "?")],
    ["a hidden price text on item_data", (c) => (c.item_data.hidden_price_display_text = "?")],
    ["a range beside the price", (c) => Object.assign(c.item_data.item_card_display_price, { price_min: 13100000000, price_max: 15000000000 })],
    ["a range on item_data", (c) => Object.assign(c.item_data, { price_min: 13100000000, price_max: 15000000000 })],
    ["the two price copies disagreeing", (c) => (c.item_card_displayed_asset.display_price.price = 15000000000)],
    ["a negative price", (c) => (c.item_data.item_card_display_price.price = c.item_card_displayed_asset.display_price.price = -1)],
    ["a zero price", (c) => (c.item_data.item_card_display_price.price = c.item_card_displayed_asset.display_price.price = 0)],
    ["a price that is no multiple of the divisor", (c) => (c.item_data.item_card_display_price.price = c.item_card_displayed_asset.display_price.price = 13100050000)],
    ["a price as text", (c) => (c.item_data.item_card_display_price.price = c.item_card_displayed_asset.display_price.price = "131.000 - 150.000")],
    ["no price", (c) => delete c.item_data.item_card_display_price],
  ];

  it.each(unverified)("a card with %s is not posted; the others are, at their true positions", (_name, spoil) => {
    const body = cloneCurrent();
    spoil(body.items[1]);
    for (const answer of [body, trimSearchBody(body)]) {
      const post = mapMarketSearch("k", answer, NOW);
      expect(post.drift).toBeNull();
      expect(post.rows.map((r) => [r.pos, r.price])).toEqual([
        [1, 130000],
        [3, 132000],
      ]);
    }
  });

  it("an answer in which no card has a verified price is drift and posts nothing", () => {
    const body = cloneCurrent();
    for (const card of body.items) card.item_data.item_card_display_price.hidden_price_display_text = "?";
    for (const answer of [body, trimSearchBody(body)]) {
      const post = mapMarketSearch("k", answer, NOW);
      expect(post.drift).toEqual({ unexpected: [], missing: ["items[].price"] });
      expect(post.rows).toEqual([]);
    }
  });

  it("a struck price or discount of another shape is left out; the card is posted", () => {
    const body = cloneCurrent();
    Object.assign(body.items[0].item_data.item_card_display_price, { strikethrough_price: -1, discount: "19%" });
    Object.assign(body.items[1].item_data.item_card_display_price, { strikethrough_price: 13100000000, discount: 101 });
    const rows = mapMarketSearch("k", body, NOW).rows;
    expect(rows).toHaveLength(3);
    for (const row of rows) {
      expect(row).not.toHaveProperty("price_before_discount");
      expect(row).not.toHaveProperty("discount_pct");
    }
  });

  it("a card without name or item id is drift", () => {
    const body = cloneCurrent();
    delete body.items[0].item_card_displayed_asset.name;
    delete body.items[2].itemid;
    const post = mapMarketSearch("k", body, NOW);
    expect(post.drift?.missing.sort()).toEqual(["items[].itemid", "items[].name"]);
    expect(post.rows).toEqual([]);
  });

  it("never reads a current card's price from an old-shape key", () => {
    const body = cloneCurrent();
    for (const card of body.items) {
      delete card.item_data.item_card_display_price;
      card.price = 13000000000;
    }
    const post = mapMarketSearch("k", body, NOW);
    expect(post.drift?.missing).toEqual(["items[].price"]);
    expect(post.rows).toEqual([]);
  });

  it("an implausible price is drift", () => {
    const body = cloneCurrent();
    for (const card of body.items) {
      card.item_data.item_card_display_price.price = card.item_card_displayed_asset.display_price.price = 100_000;
    }
    const post = mapMarketSearch("k", body, NOW);
    expect(post.drift?.unexpected).toEqual(["market:price_scale"]);
    expect(post.rows).toEqual([]);
  });

  it("counts the cards of an answer", () => {
    expect(marketCardCount(current)).toBe(3);
    expect(marketCardCount(fixture)).toBe(3);
    expect(marketCardCount({ error: null })).toBe(0);
  });

  it("the page hook keeps only the mapped paths", () => {
    const trimmed = trimSearchBody(current);
    const out = JSON.stringify(trimmed);
    const gone = ["user_secret", "extra_tracking", "unlisted_", "shop_icon", "liked_count", "is_sold_out", "item_basic", "images", "rating_count", "original_price", "deduction_info", "display_ad_tag"];
    for (const dropped of gone) expect(out).not.toContain(dropped);
    expect(mapMarketSearch("k", trimmed, NOW).rows).toEqual(mapMarketSearch("k", current, NOW).rows);
    expect(trimSearchBody(trimmed)).toEqual(trimmed);
  });
});

describe("T3-1: the card's category (catid) stays on the row", () => {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const catidOf = (rows: any[]) => rows.map((r) => r.category);

  it("a current card keeps item_data.catid as a digit string, direct and through the page hook", () => {
    expect(catidOf(mapMarketSearch("k", current, NOW).rows)).toEqual(["100001", "100001", "100001"]);
    const trimmed = trimSearchBody(current);
    expect(JSON.stringify(trimmed)).toContain("100001");
    expect(catidOf(mapMarketSearch("k", trimmed, NOW).rows)).toEqual(["100001", "100001", "100001"]);
  });

  it("a string catid and a real zero are kept as they are; absent or non-digit stays absent, never 0", () => {
    const body = cloneCurrent();
    body.items[0].item_data.catid = "100002";
    body.items[1].item_data.catid = 0;
    delete body.items[2].item_data.catid;
    for (const answer of [body, trimSearchBody(body)]) {
      const rows = mapMarketSearch("k", answer, NOW).rows;
      expect(rows[0]?.category).toBe("100002");
      expect(rows[1]?.category).toBe("0");
      expect(rows[2]).not.toHaveProperty("category");
    }
    for (const bad of [null, "", "12a", -5, 1.5, "-3", " 7", {}, [1], true]) {
      const spoiled = cloneCurrent();
      spoiled.items[0].item_data.catid = bad;
      for (const answer of [spoiled, trimSearchBody(spoiled)]) {
        expect(mapMarketSearch("k", answer, NOW).rows[0]).not.toHaveProperty("category");
      }
    }
  });

  it("an ad card keeps its own catid", () => {
    const body = cloneCurrent();
    body.total_ads_count = 1;
    body.items[1].display_ad_tag = 1;
    body.items[1].item_data.catid = 100009;
    const rows = mapMarketSearch("k", trimSearchBody(body), NOW).rows;
    expect(rows[1]).toMatchObject({ is_ad: true, category: "100009" });
  });

  it("the old-card path (item_basic) keeps catid the same way", () => {
    const body = clone();
    body.items[0].item_basic.catid = 100003;
    body.items[1].item_basic.catid = "100004";
    body.items[2].item_basic.catid = "x1";
    for (const answer of [body, trimSearchBody(body)]) {
      const rows = mapMarketSearch("k", answer, NOW).rows;
      expect(rows[0]?.category).toBe("100003");
      expect(rows[1]?.category).toBe("100004");
      expect(rows[2]).not.toHaveProperty("category");
    }
    // a card of the unchanged fixture states none
    expect(mapMarketSearch("k", fixture, NOW).rows.every((r) => !("category" in r))).toBe(true);
  });
});

describe("trimSearchBody", () => {
  it("keeps only the public card fields", () => {
    const trimmed = JSON.stringify(trimSearchBody(fixture));
    expect(trimmed).not.toContain("user_secret");
    expect(trimmed).not.toContain("extra_tracking");
    expect(trimmed).toContain("1000001");
    // the trimmed answer maps to the same rows
    expect(mapMarketSearch("k", trimSearchBody(fixture), NOW).rows).toEqual(mapMarketSearch("k", fixture, NOW).rows);
  });
});

describe("pickKeywords", () => {
  const plan = {
    enabled: true,
    max_per_product: 3,
    products: [
      { item_id: "1", keywords: ["a one", "b two", "c three", "d four"] },
      { item_id: "2", keywords: ["B Two", "e five"] },
    ],
    due_keywords: ["a one", "b two", "c three", "e five", "d four"],
  };
  it("takes 1-3 per product, de-duplicates across products, honours the server's due list", () => {
    expect(pickKeywords(plan, {}, "2026-11-05")).toEqual(["a one", "b two", "c three", "e five"]);
    expect(pickKeywords({ ...plan, due_keywords: ["e five"] }, {}, "2026-11-05")).toEqual(["e five"]);
  });
  it("never reads a keyword twice within 6 days on this browser", () => {
    const last = { "a one": "2026-11-01", "b two": "2026-10-29" };
    expect(pickKeywords(plan, last, "2026-11-05")).toEqual(["b two", "c three", "e five"]);
  });
  it("disabled -> nothing; capped at 12", () => {
    expect(pickKeywords({ ...plan, enabled: false }, {}, "2026-11-05")).toEqual([]);
    const many = { enabled: true, products: Array.from({ length: 10 }, (_, i) => ({ keywords: [`k${i}a`, `k${i}b`, `k${i}c`] })) };
    expect(pickKeywords(many, {}, "2026-11-05")).toHaveLength(12);
  });
});

describe("page helpers", () => {
  it("recognises only the page-1 search call", () => {
    expect(searchCall("https://shopee.vn/api/v4/search/search_items?by=relevancy&keyword=g%C4%83ng%20tay&limit=60&newest=0")).toEqual({
      keyword: "găng tay",
    });
    expect(searchCall("https://shopee.vn/api/v4/search/search_items?keyword=x&newest=60")).toBeNull();
    expect(searchCall("https://shopee.vn/api/v4/recommend/recommend?keyword=x")).toBeNull();
    expect(searchCall("https://evil.example/api/v4/search/search_items?keyword=x")).toBeNull();
  });
  it("opens only the public search page", () => {
    expect(searchPageUrl("găng tay")).toBe("https://shopee.vn/search?keyword=g%C4%83ng%20tay");
    expect(sameKeyword(" Găng Tay ", "găng tay")).toBe(true);
  });
  it("walls and answers", () => {
    expect(marketBlockedPath("/verify/traffic")).toBe("captcha");
    expect(marketBlockedPath("/buyer/login")).toBe("login");
    expect(marketBlockedPath("/search")).toBeNull();
    expect(classifyAnswer(403, null)).toBe("captcha");
    expect(classifyAnswer(200, { error: 90309999 })).toBe("captcha");
    expect(classifyAnswer(200, { error: 5 })).toBe("error");
    expect(classifyAnswer(200, { error: null, items: [] })).toBe("ok");
    expect(classifyAnswer(500, null)).toBe("error");
  });
});

describe("gating and messages", () => {
  it("T11: the paired shop, whichever it is (Juli's server decides per shop which keywords to serve)", () => {
    expect(marketActive("other-shop")).toBe(true);
    expect(marketActive("")).toBe(false);
    expect(marketActive(undefined)).toBe(false);
  });
  it("the relay accepts only its own window, the shopee.vn origin, the market channel and kind", () => {
    const self = {};
    const ok = { source: self, origin: MARKET_ORIGIN, data: { channel: MARKET_CHANNEL, kind: "market-answer" } };
    expect(isMarketMessage(ok, self, MARKET_ORIGIN, MARKET_CHANNEL)).toBe(true);
    expect(isMarketMessage({ ...ok, origin: "https://banhang.shopee.vn" }, self, MARKET_ORIGIN, MARKET_CHANNEL)).toBe(false);
    expect(isMarketMessage({ ...ok, source: {} }, self, MARKET_ORIGIN, MARKET_CHANNEL)).toBe(false);
    expect(isMarketMessage({ ...ok, data: { channel: "juli-connector/v1", kind: "market-answer" } }, self, MARKET_ORIGIN, MARKET_CHANNEL)).toBe(false);
    expect(isMarketMessage({ ...ok, data: { channel: MARKET_CHANNEL, kind: "capture" } }, self, MARKET_ORIGIN, MARKET_CHANNEL)).toBe(false);
  });
});
