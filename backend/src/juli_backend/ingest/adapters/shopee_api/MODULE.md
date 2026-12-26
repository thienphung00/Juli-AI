# Module: ingest/adapters/shopee_api

## Responsibility
The Shopee Open API puller (spec G-1218-shopee-api v3 §6.1 row 4, §6.3, §6.5; SAPI-R1). Reads a
shop's orders, income, products, promotions and returns (`erp`), its CPC ads (`ads`, SAPI-R2)
and its affiliate reads (`ams`: shop totals, SAPI-R2 Q209; conversions, product / KOL
performance and the targeted campaign list, SAPI-R2-affiliate-detail D639)
with the C1 client
(`integrations/shopee`), passes every answer through its payload allowlist before anything maps
it, and posts the rows through the one ingest gateway (`services/ingest`) with `source="api"`,
platform `shopee`. The gateway ranks them over the Connector's rows (API 4 > extension 3, a NULL
never clears), stores the allowlisted raw copy and emits `shop.ingested`. Maps fields only;
computes no metric.

## Public Interface
- package root (`juli_backend.ingest.adapters.shopee_api`): `pull`, `JOBS`, `JOB_DATASETS`,
  `JOB_ENDPOINTS`, `PullOutcome`, `ShopeeCaller`, `all_endpoints`
- `puller`: `pull(session, shop_id, job, *, client, now, budget=CALL_BUDGET) -> PullOutcome`
  (`state` ok / partial / shopee_error / rejected / no_order_ref_key), `last_api_post`,
  `SOURCE_VERSION` (`shopee-api-1`), `CALL_BUDGET`
- `endpoints`: the paths of each job and the app that owns them (`JOB_ENDPOINTS`)
- `windows`: `update_window` (last API post - 15 min, at most 15 days), `wall_clock`
  (Unix seconds -> Vietnam wall clock), `vn_today`
- mappers: `orders.map_order_lines`, `income.map_order_income`, `products.map_catalog`,
  `products.map_item_snapshots` (`item_snapshot`: price, stock, gallery URLs + Shopee image ids;
  D666), `promotions.map_programmes`, `promotions.map_vouchers`, `promotions.map_combos`
  (`combo_settings`; no status: the API's `time_status` codes differ from the Connector's),
  `promotions.map_flash_sales` (`promotions`, Flash Sale named "Flash Sale", Q268),
  `promotions.map_follow_prizes` (`voucher_settings`, `purpose` 3 = Shopee's shop_follow, Q268), `returns.map_returns`,
  `ads.map_campaign_days` (`ads_campaign_daily`, order type `placed`, counts and money only)
- `windows.finished_ads_days`: the 7 newest Vietnam days whose ads day closed (06:00 VN)
- `affiliate.map_shop_day` (`affiliate_shop_period`, one shop row per day; a shifted
  `fetched_date_range` is counted, never posted), `affiliate.affiliate_days` (last post's day to
  Shopee's latest data date, at most 7)
- `affiliate.map_conversions` (`affiliate_order_lines`, one row per order item: placed time ->
  `ordered_at`, `verified_status` -> `valid`, order number -> keyed `order_ref`; no affiliate
  name or username), `affiliate.conversion_window` (30 Vietnam days ending on the last second of
  the latest data date), `affiliate.map_product_page` / `map_partner_page`
  (`affiliate_product_period` / `affiliate_partner_period`, one post per day; a shifted range
  is counted, never posted), `affiliate.map_campaigns` (`affiliate_shop_campaigns`, today's
  snapshot; a rate range stays `extra.min_rate` / `max_rate`)

## Dependencies
- `integrations.shopee` (`ShopeeError`; the client is passed in, bound to
  `ShopeeClient.call(path, *, params=None, body=None)`)
- `services.ingest` (`ingest`, `IngestBody`, `IngestRejected`, `order_ref`; `schemas.GALLERY_MAX`)
- `services.privacy.payload_allowlist` (`allowlist_payload`, `shopee_api_endpoint`)
- `models.ingest.IngestRawPayload` (the cursor: newest API post of the dataset)

## Invariants
- Every endpoint read has its own allowlist entry `api.<module>.<call>`; an answer is
  allowlisted before any mapper sees it (tests: `test_shopee_api_allowlist.py`,
  `test_shopee_api_puller.py`)
- The order number is never posted or stored: rows carry the shop's keyed `order_ref`, the
  Connector's and the file import's function, so API rows join Connector rows
- A field the answer does not state is absent from the row, never 0; on `item_snapshot` the
  writer's partial-source rule then keeps the stored value for it (D666)
- The products job makes no extra call for `item_snapshot` (same base-info / model reads); the
  promotions job adds the combo, flash sale and follow prize lists, one call per status
  (upcoming, ongoing) each: +6 calls per shop per daily pull
- `pull` never raises for Shopee, a refused post or a missing order-ref key: it returns a state
  and logs `shopee_api_pull` (counts, no buyer data) (G-NOBLOCK). In the affiliate job a refused
  detail read (`refused_reads`, logged as `shopee_api_refused_read` with the read and Shopee's
  code) or a missing order-ref key (`no_order_ref_key`, conversions only) leaves the other reads
  posting and the outcome `partial`; the pages a refused read already answered are posted
- A conversion line's `model_id` is keyed exactly as the Connector's (`digits`: 0 is "0"), so the
  same line from both sources is one `affiliate_lines` row
- The caller holds the shop scope and commits; nothing here commits

## Affiliate edge cases (doc schema only; check on the live shop in SAPI-V1)
- The sandbox has no AMS data and its login cannot accept the AMS terms (Q250): every detail
  mapping is from Shopee's API reference, not a captured answer.
- `get_conversion_report` refuses a place-order window ending after the data date ("too late");
  the window ends on the last second of `last_report_date` (Vietnam). Whether Shopee takes that
  exact second, or only an earlier one, is unverified.
- Conversion times are strings `YYYY/M/D H:M:S`, assumed Seller Centre's wall clock (Vietnam).
- `items[].price` / `purchase_value` are documented "in cents (or smallest currency unit)";
  they are posted as stated. The Connector rows hold whole VND (29,750..459,000 in the shape
  probe): a 100x or 100000x scale on the live answer would show at once in the comparison.
- `cost` is `item_brand_commission`; the Connector's is Seller Centre's "Chi phí". If that is
  commission plus `seller_service_fee`, the two differ by the fee (Q251).
- Statuses: the API says Completed / Cancelled / Pending / Unpaid, the Connector COMPLETED /
  CANCEL / PAID / UNPAID. The text is passed as stated; the readers classify by words. `Pending`
  (title case) is not the lower-case `pending` the KOL profit reader treats as unpaid.
- `verified_status`: the request lists Unverified / Valid / Invalid, the response text says
  Unverified / Verified. Valid and Verified map to true, Invalid to false, the rest unknown.
- No affiliate handle on API conversion lines (Q251): an API-only line has no `kol_key`; a line
  the Connector posted first keeps its handle (a NULL never clears).
- `get_targeted_campaign_list` answers no `has_more`: pages are read until `total_count` rows.
- A campaign with a rate range (min != max) gets no `commission_rate`; the range is in `extra`.

## Not here
- GMV Max, content performance and the open-campaign product list (SAPI-V1 / not read); the
  affiliate beat (held for the source comparison, SAPI-V1, D639 b)
- Flash sale items and follow prize discount values (`get_shop_flash_sale_items`,
  `get_follow_prize_detail`: one call per programme, not read); the split of
  the order's buyer-side vouchers onto its lines (the gateway's rule B, Q204: `income` posts
  `order_shop_voucher` / `order_platform_voucher`, the gateway splits them)
- Scheduling: `workers/tasks/shopee_api_pull.py`
