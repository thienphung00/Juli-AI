# Market search reader (Connector 0.3.5, P92 B-10) — what is captured, what is assumed

Status: **the current answer is read at paths verified on a real page.** Source: read-only capture of
2026-12-01 (one search page load and one sort click, the page's own
`GET /api/v4/search/search_items`, `by=sales`): 60 cards in `items[]`, `item_basic` null on all. A
CAPTCHA (`scene=crawler_item`) appeared on that page load and was solved by hand. The capture
recorded paths and checks against the screen, not the raw answer. Everything marked *to verify* is
on no capture. Tests use made-up values (`apps/connector/test/fixtures/market/`:
`search_items_current.json` follows the captured paths, `search_items.json` the old guess).

## What the reader does
Weekly per keyword (server list `GET /v1/ingest/market/keywords`, 1–3 main keywords per product,
de-duplicated, max 12 per run, never the same keyword twice in 6 days), the Connector opens
`https://shopee.vn/search?keyword=<kw>` in a background tab, keeps the page's own page-1 answer,
posts it to `shopee/market_search` and closes the tab. One tab at a time, 20–45 s between tabs.

## Current answer (verified paths, per card)
| Row field | Path | Rule |
|---|---|---|
| `item_id`, `shop_id` | `itemid`, `shopid` | top level |
| `title` | `item_card_displayed_asset.name` | required |
| `price` | `item_data.item_card_display_price.price` | ÷ 100 000 = đồng (15 cards equal to the screen); required, see below |
| `price_before_discount` | `item_data.item_card_display_price.strikethrough_price` | same unit; only when above the price (null = no discount) |
| `discount_pct` | `item_data.item_card_display_price.discount` | integer percent 1–100; 0 = none, left out |
| `rating` | `item_data.item_rating.rating_star` | 2 decimals; 0 = not rated, left out |
| `shop_title` | `item_data.shop_data.shop_name` | |
| `sold_monthly`, `sold_lifetime` | `item_data.item_card_display_sold_count.{monthly_sold_count, historical_sold_count}` | the screen shows the monthly figure, rounded |
| `sold_text` | `item_card_displayed_asset.sold_count.text` | the text on the card |
| `image_id` | `item_card_displayed_asset.image` | |
| `is_ad` | top-level `adsid`, `campaignid`, `ads_keyword` | present but null on every captured card; a value marks an ad (to verify) |

Nothing else leaves the page hook (`catid`, `rating_count`, `shop_icon`, `images`, `liked_count`,
`is_sold_out`, `deduction_info`, `display_ad_tag` are dropped). `price_min` / `price_max` are not
sent for a current card.

**A price is posted only in the captured shape.** The card is left out (the others are posted, at
their true positions) when its price is missing, not a positive whole multiple of 100 000, differs
from `item_card_displayed_asset.display_price.price`, comes with a `hidden_price_display_text`, or
with a `price_min` and `price_max` that differ. The capture had no hidden or range card and does not
say which object holds the hidden text, so the objects around the price are all checked. An answer in
which no card has such a price is drift (`items[].price`).

## Open LIVE checks
1. **An ad card has never been observed** (sales sort, `total_ads_count` 0): confirm which keys are
   set on one. Until then an ad marked only by another key counts as organic in the statistics.
2. **The relevancy answer** (the Connector's own sort) **and a price range card have never been
   observed**: confirm the same paths, and how a range or hidden price looks. A range carried some
   other way than listed above would post its `price` number.
3. Whether the Connector's background tab loads without a CAPTCHA or a login.

## Older assumptions (page behaviour and the `item_basic` answer; all *to verify*, that answer not seen on a real capture)
| Item | Assumed |
|---|---|
| Page | `https://shopee.vn/search?keyword=...` loads without login |
| Answer | `GET /api/v4/search/search_items?by=relevancy&keyword=...&limit=60&newest=0&page_type=search` (JSON); `newest>0` (page 2+) is ignored |
| List | `items[]`, each `{ item_basic: {...}, adsid?, campaignid?, ads_keyword? }` |
| Fields in `item_basic` | `itemid`, `shopid`, `name`, `shop_name`, `price`, `price_min`, `price_max`, `price_before_discount`, `raw_discount`, `historical_sold` (lifetime), `sold` (assumed recent/monthly), `image` (image id), `item_rating.rating_star` |
| Optional sold display | `item_card_display_sold_count.monthly_sold_count` and `.display_sold_count_text` |
| Money unit | VND × 100 000 (`12900000000` = 129 000 đ); `MARKET_PRICE_DIVISOR` |
| Ad flag | a card with `adsid` / `campaignid` / `ads_keyword` is an ad: kept with `is_ad = true`, position stays true |
| Position | `pos` = 1-based index in `items[]` (ads included) |
| Pagination | page 1 only (60 cards); no scrolling |
| Block | HTTP 403/429 or `error: 90309999`, a `/verify/*` page, or a redirect to `/buyer/login` |

Ingest row (snake_case, contract fields only): `keyword, sort, page, pos, is_ad, item_id, shop_id,
shop_title, title, price, price_min, price_max, price_before_discount, discount_pct, rating,
sold_monthly, sold_lifetime, sold_text, image_id`. (`title` / `shop_title`, not `name`.)

## Run report
Each run that ends (finished, stopped or expired) sends one Connector tick
(`POST /v1/ingest/connector-ticks`, `kind: run`, `trigger: market`) with one entry,
`outcomes.market_search` = `<head>|keywords=<read>/<planned>,cards_read=N,cards_saved=N,stopped=<reason|none>[,queued=N][,failed=N]`.
`cards_saved` is what Juli answered it accepted. Counts and reasons only, never a keyword.

| Head | When |
|---|---|
| `done:market_search=posted` / `=queued` / `=ignored` | cards accepted / waiting to be sent again / only empty answers |
| `blocked:market_captcha`, `blocked:market_login` | a wall: the run stops there. The `market_` prefix keeps it out of the Seller Centre block bar |
| `error:market:<reason>` | `price_scale`, `drift`, `dataset_stopped`, `refused`, `expired`, `nothing_saved` |

A CAPTCHA is never solved or bypassed and the run opens no further page; the 6–72 h cool-down
holds until it ends or the seller presses "Đồng bộ" / "Đối chiếu ngay".

## Drift (dataset paused for this extension version, nothing posted)
No card list; a card without item id / title; an old-shape card without a price, or no current card
with a price in the captured shape; median price < 100 đ or any price above `MAX_PLAUSIBLE_PRICE_VND`
(wrong scale). Reported through the usual `/v1/ingest/status` drift call.

## Constraints
Public search pages only; no login, no cookies read, no buyer data (a search card has none; the hook
keeps only the fields above and drops everything else before leaving the page); never clicks, scrolls,
solves a CAPTCHA or logs in; sends no request of its own on the page (no header replay); assisted only;
runs for the paired shop, and Juli's server decides per shop whether it has keywords to read; a block
closes the tab, stops the run and cools down 6–72 h.
Host permission added: `https://shopee.vn/*` (content scripts only on `https://shopee.vn/search*`).
