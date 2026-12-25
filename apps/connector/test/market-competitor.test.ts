// ETL-I2 (Connector 0.3.48): shop type, brand and category path on each market_search row.
// Made-up values on the field paths of the 2026-12-23 read-only capture of the keyword search answer
// (item_card_displayed_asset.seller_flag.name, item_data.global_brand.display_name,
// item_data.global_cat.catid). Owner Q242: official for OFFICIAL_SHOP (Mall), other for any other
// flag or none, absent (NULL) only when the card has no seller_flag field; the raw flag rides along.
// Owner Q243: no category page is ever read; the card's category path is kept instead.
import { describe, expect, it } from "vitest";
import { mapMarketSearch, trimSearchBody } from "../src/platforms/shopee/market";
import badges from "./fixtures/market/search_items_badges.json";
import current from "./fixtures/market/search_items_current.json";

const NOW = Date.UTC(2026, 11, 23, 3, 0, 0);
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const cloneBadges = (): any => JSON.parse(JSON.stringify(badges));
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const pick = (rows: any[], key: string) => rows.map((r) => (key in r ? r[key] : "<absent>"));

describe("ETL-I2: shop type from the card's seller flag (Q242)", () => {
  it("Mall is official; Yêu thích+, PREMIUM, Yêu thích and no label are other; no seller_flag field is absent", () => {
    for (const answer of [badges, trimSearchBody(badges)]) {
      const post = mapMarketSearch("k", answer, NOW);
      expect(post.drift).toBeNull();
      expect(pick(post.rows, "shop_type")).toEqual(["official", "other", "other", "other", "<absent>", "other"]);
      expect(pick(post.rows, "seller_flag")).toEqual(["OFFICIAL_SHOP", "PREFERRED_PLUS", "<absent>", "PREMIUM", "<absent>", "PREFERRED"]);
    }
  });

  it("a seller_flag object whose name is null is a stated 'no label': other, no raw flag", () => {
    const body = cloneBadges();
    body.items[0].item_card_displayed_asset.seller_flag = { name: null, image_flag: null };
    for (const answer of [body, trimSearchBody(body)]) {
      const row = mapMarketSearch("k", answer, NOW).rows[0];
      expect(row).toMatchObject({ shop_type: "other" });
      expect(row).not.toHaveProperty("seller_flag");
    }
  });

  it("a flag name of an unknown shape is not guessed: no shop type, no raw flag, the card still posts", () => {
    for (const bad of [7, "", "official shop", "x".repeat(40), { a: 1 }, true]) {
      const body = cloneBadges();
      body.items[0].item_card_displayed_asset.seller_flag = { name: bad };
      for (const answer of [body, trimSearchBody(body)]) {
        const post = mapMarketSearch("k", answer, NOW);
        expect(post.drift).toBeNull();
        expect(post.rows[0]).not.toHaveProperty("shop_type");
        expect(post.rows[0]).not.toHaveProperty("seller_flag");
        expect(post.rows).toHaveLength(6);
      }
    }
  });

  it("a new flag name Shopee may add is kept raw and counted as other", () => {
    const body = cloneBadges();
    body.items[1].item_card_displayed_asset.seller_flag = { name: "SOME_NEW_FLAG" };
    expect(mapMarketSearch("k", trimSearchBody(body), NOW).rows[1]).toMatchObject({ shop_type: "other", seller_flag: "SOME_NEW_FLAG" });
  });

  it("the answer of the 01/12 capture (no seller_flag field at all) gets no shop type on any row", () => {
    const rows = mapMarketSearch("k", current, NOW).rows;
    expect(rows.length).toBeGreaterThan(0);
    for (const row of rows) {
      expect(row).not.toHaveProperty("shop_type");
      expect(row).not.toHaveProperty("seller_flag");
      expect(row).not.toHaveProperty("brand");
      expect(row).not.toHaveProperty("category_path");
    }
  });
});

describe("ETL-I2: brand from item_data.global_brand.display_name", () => {
  it("is kept when stated and absent (never empty) when null or blank", () => {
    for (const answer of [badges, trimSearchBody(badges)]) {
      const rows = mapMarketSearch("k", answer, NOW).rows;
      expect(pick(rows, "brand")).toEqual(["Thương hiệu Mẫu A", "Brand Mẫu B", "Thương hiệu Mẫu A", "<absent>", "<absent>", "Brand Mẫu C"]);
    }
  });

  it("is trimmed and cut to 200 characters; a non-string is absent", () => {
    const body = cloneBadges();
    body.items[0].item_data.global_brand.display_name = `  ${"B".repeat(300)}  `;
    body.items[1].item_data.global_brand.display_name = 12345;
    const rows = mapMarketSearch("k", trimSearchBody(body), NOW).rows;
    expect(rows[0]?.brand).toBe("B".repeat(200));
    expect(rows[1]).not.toHaveProperty("brand");
  });
});

describe("ETL-I2: the card's category path (global_cat.catid, Q243)", () => {
  it("keeps L1..L3 as digit strings, root first; absent when the card states none", () => {
    for (const answer of [badges, trimSearchBody(badges)]) {
      const rows = mapMarketSearch("k", answer, NOW).rows;
      expect(pick(rows, "category_path")).toEqual([
        ["100001", "100011", "100111"],
        ["100001", "100011", "100112"],
        ["100001", "100012", "100121"],
        ["100001", "100011", "100111"],
        "<absent>",
        ["100001", "100011"],
      ]);
      // the existing single catid is unchanged beside it
      expect(rows.every((r) => r.category === "100001")).toBe(true);
    }
  });

  it("a path with any non-digit id, an empty path or one longer than 8 is absent, never partial", () => {
    for (const bad of [[100001, "x"], [], [100001, -1], [1, 2, 3, 4, 5, 6, 7, 8, 9], "100001", null, [1.5]]) {
      const body = cloneBadges();
      body.items[0].item_data.global_cat = { catid: bad };
      for (const answer of [body, trimSearchBody(body)]) {
        expect(mapMarketSearch("k", answer, NOW).rows[0]).not.toHaveProperty("category_path");
      }
    }
  });
});

describe("ETL-I2: the page hook keeps only what is mapped", () => {
  it("drops the label image, brand id, title flags, verified and outlet fields; maps to the same rows", () => {
    const trimmed = trimSearchBody(badges);
    const out = JSON.stringify(trimmed);
    for (const dropped of ["image_flag", "made-up-hash", "brand_id", "in_title_image_flags", "shopee_verified", "is_outlet_shop", "brand_info", "user_secret", "shop_icon"]) {
      expect(out).not.toContain(dropped);
    }
    expect(mapMarketSearch("k", trimmed, NOW).rows).toEqual(mapMarketSearch("k", badges, NOW).rows);
    expect(trimSearchBody(trimmed)).toEqual(trimmed);
  });

  it("keeps the difference between 'no seller_flag field' and 'seller_flag: null' through the hook", () => {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const items = (trimSearchBody(badges) as any).items;
    expect(items[2].item_card_displayed_asset).toHaveProperty("seller_flag", null);
    expect(items[4].item_card_displayed_asset).not.toHaveProperty("seller_flag");
  });
});
