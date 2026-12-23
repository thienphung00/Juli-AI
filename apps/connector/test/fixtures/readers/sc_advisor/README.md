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
