// Market search reader, pure parts (P92 B-10): which keywords to read, how to recognise and trim
// the public search page's own answer, and how its cards map to the `market_search` ingest rows.
//
// Public data only: a card's item/shop ids, name, shop name, prices, sold counts, rating, image id.
// Nothing else leaves the page (trimSearchBody keeps ONLY those fields), no buyer data exists on
// a search card. Two card shapes (docs/integrations/shopee/market-search-recon.md):
//  - current (`item_basic` null): the paths and money unit verified on the 01/12 capture. A card
//    whose price is not of the verified shape (hidden, range, ...) is not posted; what a card does
//    not state is left out of its row, never 0;
//  - old (`item_basic`): recon GUESSES, never seen on a real answer.
// A card list that cannot be read or trusted is DRIFT: the dataset is paused for this extension
// version and nothing is posted.

import {
  MARKET_CARD_PRICE_DIVISOR,
  MARKET_BRAND_MAX,
  MARKET_CATEGORY_PATH_MAX,
  MARKET_MAX_CARDS,
  MARKET_MAX_KEYWORDS_PER_RUN,
  MARKET_MAX_PER_PRODUCT,
  MARKET_MIN_DAYS_BETWEEN_READS,
  MARKET_MIN_PLAUSIBLE_VND,
  MARKET_ORIGIN,
  MARKET_PAGE_PATH,
  MARKET_PRICE_DIVISOR,
  MARKET_SEARCH_PATH,
  MARKET_OFFICIAL_FLAG,
  MARKET_SELLER_FLAG_PATTERN,
  MARKET_SORT,
  MAX_PLAUSIBLE_PRICE_VND,
} from "./config";
import type { Mapped, Row } from "./map";
import { gmt7Date } from "../../core/time";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function nonNeg(value: unknown): number | undefined {
  const n = typeof value === "string" && value.trim() !== "" ? Number(value) : value;
  return typeof n === "number" && Number.isFinite(n) && n >= 0 ? n : undefined;
}

function digits(value: unknown): string | undefined {
  if (typeof value === "number" && Number.isInteger(value) && value >= 0) return String(value);
  if (typeof value === "string" && /^\d{1,32}$/.test(value)) return value;
  return undefined;
}

function text(value: unknown, max: number): string | undefined {
  if (typeof value !== "string") return undefined;
  const trimmed = value.trim();
  return trimmed ? trimmed.slice(0, max) : undefined;
}

// -- the server's keyword list -----------------------------------------------------------------

export interface MarketPlan {
  enabled?: boolean;
  max_per_product?: number;
  products?: { item_id?: string; keywords?: string[] }[];
  due_keywords?: string[];
  last_collected?: Record<string, string>;
  /** 0.3.56 (t4): the server's due period in days (a keyword collected more recently is not due). */
  due_after_days?: number;
  /** 0.3.56 (t4): the server could not read last_collected (its class name); `due_keywords` is then empty. */
  last_collected_error?: string | null;
}

const fold = (keyword: string) => keyword.normalize("NFC").trim().toLowerCase();

function daysBetween(from: string, to: string): number {
  return Math.floor((Date.parse(`${to}T00:00:00Z`) - Date.parse(`${from}T00:00:00Z`)) / 86_400_000);
}

/**
 * The keywords to read today: each product's first 1-3 keywords (de-duplicated across products),
 * only those the server says are due (when it says, and then in the server's order: never collected
 * first, then the oldest snapshot), never one the server collected less than `due_after_days` ago
 * (`last_collected`, a client-side floor) and none this browser read in the last
 * MARKET_MIN_DAYS_BETWEEN_READS days, at most MARKET_MAX_KEYWORDS_PER_RUN.
 */
export function pickKeywords(plan: MarketPlan, lastRead: Record<string, string>, today: string): string[] {
  if (plan.enabled !== true) return [];
  const perProduct = Math.max(1, Math.min(Number(plan.max_per_product) || MARKET_MAX_PER_PRODUCT, MARKET_MAX_PER_PRODUCT));
  const local = new Map(Object.entries(lastRead).map(([k, day]) => [fold(k), day]));
  const collected = new Map(
    Object.entries(isRecord(plan.last_collected) ? plan.last_collected : {})
      .filter((entry): entry is [string, string] => typeof entry[1] === "string" && /^\d{4}-\d{2}-\d{2}/.test(entry[1]))
      .map(([k, day]) => [fold(k), day.slice(0, 10)]),
  );
  const floorDays = Number.isInteger(plan.due_after_days) && (plan.due_after_days as number) > 0 ? (plan.due_after_days as number) : MARKET_MIN_DAYS_BETWEEN_READS;
  // the products' keywords, in plan order, de-duplicated by fold (first spelling wins)
  const candidates = new Map<string, string>();
  for (const product of plan.products ?? []) {
    for (const raw of (product.keywords ?? []).slice(0, perProduct)) {
      const keyword = typeof raw === "string" ? raw.trim() : "";
      const key = fold(keyword);
      if (!keyword || keyword.length > 200 || candidates.has(key)) continue;
      candidates.set(key, keyword);
    }
  }
  // 0.3.56: the server's due list sets the order when it is there (it ranks by need); else plan order
  const order = Array.isArray(plan.due_keywords)
    ? plan.due_keywords.filter((k): k is string => typeof k === "string").map(fold)
    : [...candidates.keys()];
  const picked: string[] = [];
  const seen = new Set<string>();
  for (const key of order) {
    const keyword = candidates.get(key);
    if (keyword === undefined || seen.has(key)) continue;
    seen.add(key);
    const server = collected.get(key);
    if (server !== undefined && daysBetween(server, today) < floorDays) continue;
    const read = local.get(key);
    if (read !== undefined && daysBetween(read, today) < MARKET_MIN_DAYS_BETWEEN_READS) continue;
    picked.push(keyword);
    if (picked.length >= MARKET_MAX_KEYWORDS_PER_RUN) return picked;
  }
  return picked;
}

/** The public search page for a keyword (the only URL the market run opens). */
export function searchPageUrl(keyword: string): string {
  return `${MARKET_ORIGIN}${MARKET_PAGE_PATH}?keyword=${encodeURIComponent(keyword)}`;
}

/** Whether a URL is the search page's own search-items call; the keyword it was for, page 1 only. */
export function searchCall(rawUrl: string): { keyword: string } | null {
  try {
    const url = new URL(rawUrl, MARKET_ORIGIN);
    if (url.origin !== MARKET_ORIGIN || url.pathname.replace(/\/+$/, "") !== MARKET_SEARCH_PATH) return null;
    const newest = url.searchParams.get("newest");
    if (newest !== null && Number(newest) !== 0) return null; // page 2+ (offset): not read
    const keyword = url.searchParams.get("keyword");
    return keyword ? { keyword } : null;
  } catch {
    return null;
  }
}

/** The keyword in the tab's own address (`/search?keyword=...`), to match the answer to the job. */
export function sameKeyword(a: string, b: string): boolean {
  return fold(a) === fold(b);
}

/** Shopee's anti-fraud refusal code (as in reader.ts): a verification is due. */
const ANTI_FRAUD_CODE = 90309999;

/** The tab's path is a login / verification page. */
export function marketBlockedPath(pathname: string): "login" | "captcha" | null {
  if (/^\/(verify|captcha|security|anti[-_]?bot)/i.test(pathname) || /\/(verify|captcha)\//i.test(pathname)) return "captcha";
  if (/^\/buyer\/(login|signup)|^\/(login|signin)/i.test(pathname)) return "login";
  return null;
}

/** HTTP status + body of the search answer -> ok | captcha | error. A login wall is a path, not an answer. */
export function classifyAnswer(status: number, body: unknown): "ok" | "captcha" | "error" {
  if (status === 403 || status === 429) return "captcha";
  if (status < 200 || status >= 300) return "error";
  if (!isRecord(body)) return "error";
  const error = body.error;
  if (error === ANTI_FRAUD_CODE) return "captcha";
  if (error !== undefined && error !== null && error !== 0) return "error";
  return "ok";
}

// -- the answer ----------------------------------------------------------------------------------

/** The card list of the answer: `items[]` (each `{ item_basic: {...}, adsid?, ... }` or flat). */
function cardsOf(body: unknown): Record<string, unknown>[] | null {
  if (!isRecord(body)) return null;
  const items = body.items ?? (isRecord(body.data) ? body.data.items : undefined);
  return Array.isArray(items) && items.every(isRecord) ? (items as Record<string, unknown>[]) : null;
}

/**
 * The card's item fields. The live answer (capture 01/12, P7) has `item_basic: null`: the name sits in
 * `item_card_displayed_asset`, price / sold / rating / shop in `item_data`. Mapped to the item_basic names
 * the mapper reads (price stays in Shopee's x 100 000 unit).
 */
function liveBasic(card: Record<string, unknown>): Record<string, unknown> | null {
  const asset = isRecord(card.item_card_displayed_asset) ? card.item_card_displayed_asset : null;
  const data = isRecord(card.item_data) ? card.item_data : null;
  if (!asset && !data) return null;
  const price = data && isRecord(data.item_card_display_price) ? data.item_card_display_price : {};
  const sold = data && isRecord(data.item_card_display_sold_count) ? data.item_card_display_sold_count : undefined;
  const shop = data && isRecord(data.shop_data) ? data.shop_data : {};
  const out: Record<string, unknown> = {
    itemid: card.itemid ?? data?.itemid,
    shopid: card.shopid ?? data?.shopid,
    name: asset?.name,
    price: price.price ?? (isRecord(asset?.display_price) ? asset.display_price.price : undefined),
    price_before_discount: price.strikethrough_price ?? price.original_price,
    raw_discount: price.discount,
    shop_name: shop.shop_name,
    image: asset?.image,
    historical_sold: sold?.historical_sold_count,
  };
  if (sold) out.item_card_display_sold_count = { monthly_sold_count: sold.monthly_sold_count, display_sold_count_text: sold.monthly_sold_count_text };
  if (data && isRecord(data.item_rating)) out.item_rating = data.item_rating;
  return out;
}

const basicOf = (card: Record<string, unknown>): Record<string, unknown> =>
  isRecord(card.item_basic) ? card.item_basic : (liveBasic(card) ?? card);

const record = (value: unknown): Record<string, unknown> => (isRecord(value) ? value : {});

/** A card of the current answer: no `item_basic`, its fields under the two newer objects. */
const isCurrentCard = (card: Record<string, unknown>): boolean =>
  !isRecord(card.item_basic) && (isRecord(card.item_card_displayed_asset) || isRecord(card.item_data));

/** A stated value: Shopee sends null for what a card does not have. */
const stated = (value: unknown): boolean => value !== undefined && value !== null && value !== "";

/** Current-answer money in dong: only a positive whole multiple of the verified divisor. */
function cardVnd(value: unknown): number | undefined {
  if (typeof value !== "number" || !Number.isInteger(value) || value <= 0) return undefined;
  return value % MARKET_CARD_PRICE_DIVISOR === 0 ? value / MARKET_CARD_PRICE_DIVISOR : undefined;
}

/**
 * Whether a current card's price has the one shape the capture shows. Refused: another number type
 * or scale, the two copies of the price disagreeing, a "hidden price" text, a min / max that differ.
 * The capture has no hidden or range card and does not say where the hidden text sits, so every
 * object around the price is checked.
 */
function priceShapeVerified(card: Record<string, unknown>): boolean {
  const asset = record(card.item_card_displayed_asset);
  const data = record(card.item_data);
  const price = record(data.item_card_display_price);
  const copy = record(asset.display_price);
  const around = [card, data, price, asset, copy];
  if (around.some((o) => stated(o.hidden_price_display_text))) return false;
  if (around.some((o) => stated(o.price_min) && stated(o.price_max) && o.price_min !== o.price_max)) return false;
  if (stated(copy.price) && copy.price !== price.price) return false;
  return cardVnd(price.price) !== undefined;
}

/**
 * The card's seller label (capture 23/12, owner Q242). `seller_flag` absent = unknown (no field to
 * read: the shape changed or an older answer); `seller_flag` null, or a flag whose name is null =
 * Shopee states no label. Kept through the hook as `{ name }`, `null` or left out.
 */
function trimSellerFlag(asset: Record<string, unknown>): { name: unknown } | null | undefined {
  if (!("seller_flag" in asset)) return undefined;
  const flag = asset.seller_flag;
  if (flag === null || flag === undefined) return null;
  return isRecord(flag) ? { name: flag.name ?? null } : { name: flag };
}

/**
 * Shop type from the seller label: `official` for OFFICIAL_SHOP (Mall), `other` for any other
 * label or none; no type when the card has no seller_flag field or a name of an unknown shape
 * (never guessed). Shopee has no distributor label (Q242). The raw name rides along.
 */
function sellerType(flag: { name: unknown } | null | undefined): { shop_type?: "official" | "other"; seller_flag?: string } {
  if (flag === undefined) return {};
  if (flag === null || flag.name === null || flag.name === undefined) return { shop_type: "other" };
  if (typeof flag.name !== "string" || !MARKET_SELLER_FLAG_PATTERN.test(flag.name)) return {};
  return { shop_type: flag.name === MARKET_OFFICIAL_FLAG ? "official" : "other", seller_flag: flag.name };
}

/** The card's category path (`global_cat.catid`, root first): every id a digit string, or none. */
function categoryPath(value: unknown): string[] | undefined {
  if (!Array.isArray(value) || value.length === 0 || value.length > MARKET_CATEGORY_PATH_MAX) return undefined;
  const ids = value.map(digits);
  return ids.every((id): id is string => id !== undefined) ? ids : undefined;
}

/**
 * A current card cut to the verified paths (the page hook sends this; the mapper reads it). A price
 * of any other shape is left out here, so neither side can post it.
 */
function trimCurrent(card: Record<string, unknown>) {
  const asset = record(card.item_card_displayed_asset);
  const data = record(card.item_data);
  const price = priceShapeVerified(card) ? record(data.item_card_display_price) : {};
  const sold = record(data.item_card_display_sold_count);
  const flag = trimSellerFlag(asset);
  const path = categoryPath(record(data.global_cat).catid);
  return {
    itemid: card.itemid,
    shopid: card.shopid,
    item_card_displayed_asset: {
      name: asset.name,
      image: asset.image,
      sold_count: { text: record(asset.sold_count).text },
      // ETL-I2: left out when the card has none, null when Shopee states no label
      ...(flag === undefined ? {} : { seller_flag: flag }),
    },
    item_data: {
      // the card's category id: a digit string or left out
      catid: digits(data.catid),
      // ETL-I2: the category path root first (Q243) and the brand's display name
      ...(path ? { global_cat: { catid: path } } : {}),
      global_brand: { display_name: record(data.global_brand).display_name },
      item_card_display_price: { price: price.price, strikethrough_price: price.strikethrough_price, discount: price.discount },
      item_card_display_sold_count: { monthly_sold_count: sold.monthly_sold_count, historical_sold_count: sold.historical_sold_count },
      item_rating: { rating_star: record(data.item_rating).rating_star },
      shop_data: { shop_name: record(data.shop_data).shop_name },
    },
  };
}

/** The ingest row fields of a current card beside its position; `price` undefined = not to be posted. */
function currentRow(card: Record<string, unknown>) {
  const { item_card_displayed_asset: asset, item_data: data } = trimCurrent(card);
  const price = cardVnd(data.item_card_display_price.price);
  const struck = cardVnd(data.item_card_display_price.strikethrough_price);
  const discount = data.item_card_display_price.discount;
  const rating = nonNeg(data.item_rating.rating_star);
  const seller = sellerType(asset.seller_flag);
  return {
    item_id: digits(card.itemid),
    title: text(asset.name, 500),
    price,
    optional: {
      shop_id: digits(card.shopid),
      category: digits(data.catid),
      shop_title: text(data.shop_data.shop_name, 120),
      price_before_discount: price !== undefined && struck !== undefined && struck > price ? struck : undefined,
      // 0 = no discount: left out
      discount_pct: typeof discount === "number" && Number.isInteger(discount) && discount > 0 && discount <= 100 ? discount : undefined,
      // 0 stars = not rated yet
      rating: rating !== undefined && rating > 0 && rating <= 5 ? Math.round(rating * 100) / 100 : undefined,
      sold_monthly: nonNeg(data.item_card_display_sold_count.monthly_sold_count),
      sold_lifetime: nonNeg(data.item_card_display_sold_count.historical_sold_count),
      sold_text: text(asset.sold_count.text, 120),
      image_id: text(asset.image, 100),
      shop_type: seller.shop_type,
      seller_flag: seller.seller_flag,
      brand: text(data.global_brand.display_name, MARKET_BRAND_MAX),
      category_path: categoryPath(data.global_cat?.catid),
    },
  };
}

/** How many page-1 cards an answer holds (0 when it has no card list). */
export function marketCardCount(body: unknown): number {
  return Math.min(cardsOf(body)?.length ?? 0, MARKET_MAX_CARDS);
}

/** The ad tag a card carries: `display_ad_tag` on the card, its item_data or its displayed asset (first non-zero one, as is). */
function adTagOf(card: Record<string, unknown>): unknown {
  const data = isRecord(card.item_data) ? card.item_data : {};
  const asset = isRecord(card.item_card_displayed_asset) ? card.item_card_displayed_asset : {};
  // 0.3.56 (t3 verify note): a numeric-string zero ("0", " 0 ") or a blank string marks nothing, like the number 0
  const marked = (v: unknown) =>
    v !== undefined && v !== null && v !== 0 && v !== false && !(typeof v === "string" && /^\s*(0+(\.0*)?)?\s*$/.test(v)) && !(isRecord(v) && Object.keys(v).length === 0);
  return [card.display_ad_tag, data.display_ad_tag, asset.display_ad_tag].find(marked);
}

/** The answer's own count of ads (`total_ads_count`), or undefined when it has none. */
function totalAdsOf(body: unknown): number | undefined {
  if (!isRecord(body)) return undefined;
  const n = body.total_ads_count ?? (isRecord(body.data) ? body.data.total_ads_count : undefined);
  return typeof n === "number" && Number.isFinite(n) && n >= 0 ? n : undefined;
}

/**
 * A card is an ad when it carries a non-zero `display_ad_tag` (capture 2026-12-27: `adsid`, `campaignid`
 * and `deduction_info` are filled on organic cards of a body with `total_ads_count` 0 and no on-screen
 * label, so they mark nothing). A body whose `total_ads_count` is 0 marks no card.
 * INFERRED, not observed: a real ad card has the tag set and is counted in `total_ads_count`.
 */
function isAd(card: Record<string, unknown>, totalAds?: number): boolean {
  if (totalAds === 0) return false;
  return adTagOf(card) !== undefined;
}

/** Per keyword, for the run report: cards read, cards carrying the ad tag, the answer's `total_ads_count` (absent = -1). */
export interface MarketAdStats {
  cards: number;
  tagged: number;
  total: number;
}

export function marketAdStats(body: unknown): MarketAdStats {
  const cards = (cardsOf(body) ?? []).slice(0, MARKET_MAX_CARDS);
  return { cards: cards.length, tagged: cards.filter((card) => adTagOf(card) !== undefined).length, total: totalAdsOf(body) ?? -1 };
}

/** The answer says it holds ads, and no card carries the tag: the rule and the page disagree. */
export function marketAdMismatch(stats: MarketAdStats): boolean {
  return stats.total > 0 && stats.tagged === 0;
}

const BASIC_KEYS = [
  "itemid",
  "shopid",
  "catid",
  "name",
  "shop_name",
  "price",
  "price_min",
  "price_max",
  "price_before_discount",
  "raw_discount",
  "historical_sold",
  "sold",
  "image",
] as const;

/**
 * The page's answer cut down to the public card fields the mapper reads, so nothing else (tracking
 * ids, user fields, recommendations) ever leaves the page hook. Pure; the hook calls it.
 */
export function trimSearchBody(body: unknown): unknown {
  if (!isRecord(body)) return null;
  const cards = cardsOf(body);
  const out: Record<string, unknown> = { error: body.error ?? null };
  const total = totalAdsOf(body);
  if (total !== undefined) out.total_ads_count = total;
  if (cards === null) return out;
  out.items = cards.slice(0, MARKET_MAX_CARDS).map((card) => {
    // the tag as is (never a made-up marker): the mapper reads the trimmed card as it reads the full one
    const tag = adTagOf(card);
    const ad = tag !== undefined ? { display_ad_tag: tag } : {};
    if (isCurrentCard(card)) return { ...trimCurrent(card), ...ad };
    const basic = basicOf(card);
    const kept: Record<string, unknown> = {};
    for (const key of BASIC_KEYS) if (basic[key] !== undefined) kept[key] = basic[key];
    if (isRecord(basic.item_rating) && basic.item_rating.rating_star !== undefined) {
      kept.item_rating = { rating_star: basic.item_rating.rating_star };
    }
    if (isRecord(basic.item_card_display_sold_count)) {
      const sold = basic.item_card_display_sold_count;
      kept.item_card_display_sold_count = {
        monthly_sold_count: sold.monthly_sold_count,
        display_sold_count_text: typeof sold.display_sold_count_text === "string" ? sold.display_sold_count_text : undefined,
      };
    }
    return { item_basic: kept, ...ad };
  });
  return out;
}

const vnd = (value: unknown): number | undefined => {
  const n = nonNeg(value);
  return n === undefined ? undefined : Math.round(n / MARKET_PRICE_DIVISOR);
};

function median(values: number[]): number {
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? (sorted[mid] as number) : ((sorted[mid - 1] as number) + (sorted[mid] as number)) / 2;
}

/** The ingest post for one keyword's page-1 answer. `rows` is empty with `drift` set when it is not trusted. */
export function mapMarketSearch(keyword: string, body: unknown, capturedAt: number): Mapped {
  const date = gmt7Date(Math.floor(capturedAt / 1000));
  const missing: string[] = [];
  const unexpected: string[] = [];
  const rows: Row[] = [];
  const cards = cardsOf(body);
  const totalAds = totalAdsOf(body);
  if (cards === null) missing.push("items");
  /** Names the required fields a card lacks (once each). */
  const need = (fields: Record<string, unknown>) => {
    for (const [field, value] of Object.entries(fields)) {
      if (value === undefined && !missing.includes(`items[].${field}`)) missing.push(`items[].${field}`);
    }
  };
  /** Current cards left out for want of a verified price. */
  let unpriced = 0;
  for (const [index, card] of (cards ?? []).slice(0, MARKET_MAX_CARDS).entries()) {
    if (isCurrentCard(card)) {
      const { item_id, title, price, optional } = currentRow(card);
      need({ itemid: item_id, name: title });
      if (price === undefined) unpriced += 1; // this card only: never a price of an unverified shape
      if (item_id === undefined || title === undefined || price === undefined) continue;
      const row: Row = { keyword, sort: MARKET_SORT, page: 1, pos: index + 1, is_ad: isAd(card, totalAds), item_id, title, price };
      for (const [key, value] of Object.entries(optional)) if (value !== undefined) row[key] = value;
      rows.push(row);
      continue;
    }
    const basic = basicOf(card);
    const itemId = digits(basic.itemid);
    const name = text(basic.name, 500);
    const price = vnd(basic.price) ?? vnd(basic.price_min);
    need({ itemid: itemId, name, price });
    if (itemId === undefined || name === undefined || price === undefined) continue;
    const row: Row = { keyword, sort: MARKET_SORT, page: 1, pos: index + 1, is_ad: isAd(card, totalAds), item_id: itemId, title: name, price };
    const put = (key: string, value: unknown) => {
      if (value !== undefined) row[key] = value;
    };
    put("shop_id", digits(basic.shopid));
    put("category", digits(basic.catid));
    put("shop_title", text(basic.shop_name, 120));
    const min = vnd(basic.price_min);
    const max = vnd(basic.price_max);
    if (min !== undefined && max !== undefined && max > min) {
      put("price_min", min);
      put("price_max", max);
    }
    const before = vnd(basic.price_before_discount);
    if (before !== undefined && before > price) {
      put("price_before_discount", before);
      put("discount_pct", Math.min(100, Math.round(((before - price) / before) * 1000) / 10));
    }
    const raw = nonNeg(basic.raw_discount);
    if (row.discount_pct === undefined && raw !== undefined && raw > 0 && raw <= 100) put("discount_pct", raw);
    const rating = isRecord(basic.item_rating) ? nonNeg(basic.item_rating.rating_star) : undefined;
    if (rating !== undefined && rating <= 5) put("rating", Math.round(rating * 100) / 100);
    const display = isRecord(basic.item_card_display_sold_count) ? basic.item_card_display_sold_count : undefined;
    put("sold_monthly", nonNeg(display?.monthly_sold_count) ?? nonNeg(basic.sold));
    put("sold_lifetime", nonNeg(basic.historical_sold));
    put("sold_text", text(display?.display_sold_count_text, 120));
    put("image_id", text(basic.image, 100));
    rows.push(row);
  }
  // no card at all with a verified price: the answer's shape changed
  if (unpriced > 0 && rows.length === 0) need({ price: undefined });
  if (rows.length > 0) {
    const prices = rows.map((r) => r.price as number);
    if (prices.some((p) => p > MAX_PLAUSIBLE_PRICE_VND) || median(prices) < MARKET_MIN_PLAUSIBLE_VND) {
      unexpected.push("market:price_scale");
    }
  }
  const drift = missing.length || unexpected.length ? { unexpected, missing } : null;
  return {
    dataset: "market_search",
    endpoint: "search/search_items",
    date,
    orderType: null,
    granularity: "period",
    rows: drift ? [] : rows,
    drift,
  };
}
