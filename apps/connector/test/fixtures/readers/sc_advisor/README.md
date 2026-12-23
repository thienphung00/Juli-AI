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

## Pending SCA-P0 page check (D585)
Until the page check is recorded in the ledger, these lines hold the neutral defaults. Each
line below names the answer that changes it; the post-check edit is mechanical.

- PRICE-SCALE: pending page check (raw capture is in the 1e9-1e10 range).
  - Changed by Q1a: replace with "x<scale> (confirmed <date>, ledger <fact id>)". No fixture value changes.
- PRICE-RANGE: every competing row has `price_min == price_max == price` (6/6 captured rows).
  - Changed by Q1b: if the page shows a range "₫a-₫b" with a != b, one row of
    `competing_products_5.json` gets `price_min < price_max` (`price == price_min`), and this line says so.
- SEARCH-CNT-PERIOD: unconfirmed (spec Q6); no period is stamped.
  - Changed by Q2a/Q2b/Q2c: replace with the recorded period, or keep "unconfirmed".
- SCORE-RELATION: no relation assumed between `score` and `search_cnt`; pending SCA-P0 page check.
  - Changed by Q2c: if `score ~= 100 x search_cnt / max` is confirmed, regenerate
    `top_keywords_3x30.json` with `score = round(100 x search_cnt / max(search_cnt), 2)` per
    category (top item int 100) and replace this line.
