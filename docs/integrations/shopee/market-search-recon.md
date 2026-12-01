# Market search reader (Connector 0.3.5, P92 B-10) — what is captured, what is assumed

Status: **the current answer's field list is captured; its price unit is not, so nothing is posted
from it yet.** Source: read-only probe P7 of 2026-12-01 (the page's own
`GET /api/v4/search/search_items`, `sortBy=sales`): 60 cards, `item_basic` null on all. The probe
recorded paths and counts, not the raw answer. Everything marked *to verify* or *unverified* is on
no capture. Tests use made-up fixtures (`apps/connector/test/fixtures/market/`:
`search_items_current.json` follows the captured paths, `search_items.json` the old guess).

## What the reader does
Weekly per keyword (server list `GET /v1/ingest/market/keywords`, 1–3 main keywords per product,
de-duplicated, max 12 per run, never the same keyword twice in 6 days), the Connector opens
`https://shopee.vn/search?keyword=<kw>` in a background tab, keeps the page's own page-1 answer,
posts it to `shopee/market_search` and closes the tab. One tab at a time, 20–45 s between tabs.

## Current answer (captured paths, P7)
| Row field | Path on a card | |
|---|---|---|
| `item_id` | `itemid` | captured, 60/60 |
| `shop_id` | `shopid` | captured, 60/60 |
| `title` | `item_card_displayed_asset.name` | captured, 60/60 |
| `price` | `item_data.item_card_display_price.price` / `MARKET_CARD_PRICE_DIVISOR` | path captured 60/60; **unit unverified**, the constant is `null` |
| `sold_monthly` | `item_data.item_card_display_sold_count.monthly_sold_count` | captured; meaning from the key name |
| `sold_lifetime` | `item_data.item_card_display_sold_count.historical_sold_count` | captured; meaning from the key name |

Also seen and dropped in the page hook: `item_data.shop_data` (its keys were not recorded),
`item_data.{liked_count, catid, is_sold_out}`.

Left out of the row because no capture shows them (never 0, never guessed): `rating`,
`discount_pct`, `price_before_discount`, `price_min` / `price_max`, `shop_title`, `sold_text`,
`image_id`. The ad marker is not captured either: the row carries `is_ad: true` only when one of
the old guessed keys is present, and no `is_ad` otherwise. **The server reads a missing `is_ad` as
false**, so the marker must be captured before the price divisor is set.

While `MARKET_CARD_PRICE_DIVISOR` is `null`, a current answer is drift
(`market:price_scale_unverified`): nothing is posted, one search page is opened, and the dataset
pauses for that extension version.

## Next read-only capture (must record)
The page's own request only: no header replay, stop at a CAPTCHA. Keys, types and a few raw values
beside what the screen shows; the raw answer is not committed.
1. **Price unit:** the raw `item_card_display_price.price` of at least 5 cards beside the price on
   screen, one discounted and one with a price range among them; the other keys of that object.
2. **Ad marker:** the keys that differ between a card labelled as an ad and an organic one.
3. **Rating:** path and raw value beside the stars shown.
4. **Discount:** path of the percent and of the struck-through price beside the badge.
5. **Shop name:** the keys inside `item_data.shop_data`.
6. **Đã bán:** raw `monthly_sold_count` and `historical_sold_count` beside the card's sold text
   (which one is shown); the sold-text key if there is one.
7. **Paths:** the list key (`items` or `data.items`) and that `item_card_displayed_asset` sits at
   the card's top level; the image id path.
8. **The Connector's own page** (`/search?keyword=...`, relevancy, background tab): same call and
   shape; whether it answers without a login.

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
| `error:market:<reason>` | `price_scale_unverified`, `price_scale`, `drift`, `dataset_stopped`, `refused`, `expired`, `nothing_saved` |

A CAPTCHA is never solved or bypassed and the run opens no further page; the 6–72 h cool-down
holds until it ends or the seller presses "Đồng bộ" / "Đối chiếu ngay".

## Drift (dataset paused for this extension version, nothing posted)
No card list; a card without item id / title / price (a zero price on a current card counts as
none); an unverified price unit; median price < 100 đ or any price above `MAX_PLAUSIBLE_PRICE_VND`
(wrong scale). Reported through the usual `/v1/ingest/status` drift call.

## Constraints
Public search pages only; no login, no cookies read, no buyer data (a search card has none; the hook
keeps only the fields above and drops everything else before leaving the page); never clicks, scrolls,
solves a CAPTCHA or logs in; sends no request of its own on the page (no header replay); assisted only;
runs for the paired shop, and Juli's server decides per shop whether it has keywords to read; a block
closes the tab, stops the run and cools down 6–72 h.
Host permission added: `https://shopee.vn/*` (content scripts only on `https://shopee.vn/search*`).
