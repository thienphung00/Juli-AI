# Seller Centre "Quân Sư Bán Hàng" answers (SCA-P0)

Shopee Seller Centre answers for the two advisor reads (spec G-1221-sc-advisor v1, SCA-P0).
Field names, types and shapes come from the 2026-12-22 field capture (names and types only,
no values; capture cache key `shopee-quan-su-ban-hang`, `fields-20261222.md`). **Every value
in this folder is synthetic.** No value was copied from a real shop.

The one set for every later SCA test: SCA-B1 builds its post bodies from these values, and
SCA-C1's readers run against these answers. Drift and missing-field cases are mutations made
inside those tests, not new files here.

| File | Endpoint | Origin | Shape |
|---|---|---|---|
| `top_keywords_3x30.json` | `GET /api/mydata/v3/seller-coach/top-keyword/overview/` | captured shape | `{code:0,msg,result:[3 x {l1_cat_id,l1_cat_name,items:[30 x {keyword,search_cnt,score}]}]}`; score desc, top item int 100, rest float |
| `competing_products_5.json` | `GET /api/mydata/v4/seller-coach/seller-competing-products/` | captured shape | bare `result[]` of 5 `{shopid,itemid,title,image,price,price_min,price_max,units_sold}` |
| `competing_products_1.json` | same | captured shape | 1 row: a valid read, not empty, not an error |
| `competing_products_empty.json` | same | **derived, not captured** | `{code:0,msg,result:[]}` |
| `refused.handbuilt.json` | both (same envelope) | **hand-built** (no failure shape was captured) | `{code:<non-zero>,msg,result:null}` |
| `competing_requests.json` | request side of seller-competing-products | synthetic support file, not a Shopee shape | 3 own products (`itemid`, `l2catid`, `l3catid`) -> answer file (many / one / none); the own item id is not echoed in the answer |

## Notes
- Empty: Shopee's real "no matches" answer was never captured. `[]` is the most likely shape
  (the one-match answer is a bare array). C1's drift guard must treat `result: []`,
  `result: null` and a missing `result` key explicitly, never by assumption.
- Refused: a refused read is keyed on `code != 0` only, never on the shape of `result`.
- `image` is a 32-char hash, not a URL. Prices are stored as read (micro-units).

## SCA-P0 page check results (page check 2026-12-23, D585; ledger fact `sca_p0_page_check`)

- PRICE-SCALE: x100000, confirmed by order of magnitude only (raw / 100000 = VND; card prices
  were in the 1e4-1e5 ₫ range, raw capture in the 1e9-1e10 range). Source: page check 2026-12-23 (D585).
  No fixture value changes; prices are stored as read and scaled once at display.
- PRICE-RANGE: ranges with `price_min < price_max` occur on the page. Row 2 of
  `competing_products_5.json` has `price_min < price_max` with `price == price_min` (as in every
  captured row); the other rows keep `price_min == price_max == price`. Source: page check 2026-12-23 (D585).
- SEARCH-CNT-PERIOD: unconfirmed (spec Q6 stays open); no period is stamped. The page labels its
  index window "7 days ending yesterday", but no tooltip and no readable answer body ties
  `search_cnt` to it. Source: page check 2026-12-23 (D585).
- SCORE-RELATION: no relation assumed between `score` and `search_cnt` (the answer body was not
  readable to check one). Values are independent descending numbers. Source: page check 2026-12-23 (D585).

## Wire contract: what the Connector posts (SCA-B1 server, for SCA-C1)

The server side is `services/ingest/schemas.py` (`ShopeeScTopKeywordRow`,
`ShopeeScCompetingProductRow`) and `services/ingest/sc_advisor.check_post`; the producer-side
bodies are built in `tests/unit/test_sca_b1_ingest.py` (`keyword_rows`, `competing_rows`).

- Endpoints: `POST /v1/ingest/shopee/sc_top_keywords` and `POST /v1/ingest/shopee/sc_competing_products`,
  Connector **0.3.52+** (D654). An older version gets the plain 403 (`ads_types_version`).
- Flat rows, one scalar row per data item: one row per keyword (`l1_cat_id`, `l1_cat_title`,
  `rank` 1..30 within its category, `keyword`, `search_cnt`, `score`), one row per match
  (`own_itemid`, `l2catid`, `l3catid` from the request, then `shopid`, `itemid`, `title`,
  `image`, `price`, `price_min`, `price_max`, `units_sold` as Shopee sends them). Ids are digit
  strings. A field Shopee leaves out is left out (stored NULL, never 0).
- **`l1_cat_name` is posted as `l1_cat_title`.** The payload allowlist refuses any key containing
  `name` (it drops it silently from the stored copy), so a row posting `l1_cat_name` loses the
  category title. Same precedent as `shop_title`. The table column stays `l1_cat_name`.
- **`code`** (Shopee's envelope code) rides on every row; `0` for a good read.
- **Refused or empty read = one marker row with no data fields.** Refused (`code != 0`):
  `{"code": <code>}` for Top Từ Khóa, `{"own_itemid", "l2catid", "l3catid", "code": <code>}` for
  Cạnh Tranh. Empty (`code: 0`, no result): the same row with `"code": 0`. A Cạnh Tranh post may
  carry several own products; each own product's rows are either its matches (at most 5) or its
  one marker row. A Top Từ Khóa post is the whole read (at most 3 categories x 30) or one marker.
- **Period = the VN read day:** `period.start == period.end ==` the Asia/Ho_Chi_Minh calendar day
  of `captured_at`, `granularity: "period"`. Anything else is a 422 (`sc_period_not_read_day`).
  `search_cnt` claims no window.
- What to read: `GET /v1/ingest/market/keywords` answers `sc_enabled`, `sc_due_items` (`itemid`,
  `l2catid`, `l3catid`, at most 10 a run) and `sc_keywords_due` (no ok Top Từ Khóa read this VN
  week).
