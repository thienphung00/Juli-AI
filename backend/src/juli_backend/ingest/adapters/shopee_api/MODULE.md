# Module: ingest/adapters/shopee_api

## Responsibility
The Shopee Open API puller (spec G-1218-shopee-api v3 §6.1 row 4, §6.3, §6.5; SAPI-R1). Reads a
shop's orders, income, products, promotions and returns (`erp`), its CPC ads (`ads`, SAPI-R2)
and its affiliate shop totals (`ams`, SAPI-R2 Q209)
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
  `promotions.map_programmes`, `promotions.map_vouchers`, `returns.map_returns`,
  `ads.map_campaign_days` (`ads_campaign_daily`, order type `placed`, counts and money only)
- `windows.finished_ads_days`: the 7 newest Vietnam days whose ads day closed (06:00 VN)
- `affiliate.map_shop_day` (`affiliate_shop_period`, one shop row per day; a shifted
  `fetched_date_range` is counted, never posted), `affiliate.affiliate_days` (last post's day to
  Shopee's latest data date, at most 7)

## Dependencies
- `integrations.shopee` (`ShopeeError`; the client is passed in, bound to
  `ShopeeClient.call(path, *, params=None, body=None)`)
- `services.ingest` (`ingest`, `IngestBody`, `IngestRejected`, `order_ref`)
- `services.privacy.payload_allowlist` (`allowlist_payload`, `shopee_api_endpoint`)
- `models.ingest.IngestRawPayload` (the cursor: newest API post of the dataset)

## Invariants
- Every endpoint read has its own allowlist entry `api.<module>.<call>`; an answer is
  allowlisted before any mapper sees it (tests: `test_shopee_api_allowlist.py`,
  `test_shopee_api_puller.py`)
- The order number is never posted or stored: rows carry the shop's keyed `order_ref`, the
  Connector's and the file import's function, so API rows join Connector rows
- A field the answer does not state is absent from the row, never 0
- `pull` never raises for Shopee, a refused post or a missing order-ref key: it returns a state
  and logs `shopee_api_pull` (counts, no buyer data) (G-NOBLOCK)
- The caller holds the shop scope and commits; nothing here commits

## Not here
- Affiliate product / KOL performance, conversions, campaign lists and GMV Max
  (SAPI-R2-affiliate-detail, W5); the affiliate beat (held for the source comparison, SAPI-V1)
- `item_snapshot`, combo, flash sale and follow prize (SAPI-R1-unhoused, Q205); the split of
  the order's buyer-side vouchers onto its lines (the gateway's rule B, Q204: `income` posts
  `order_shop_voucher` / `order_platform_voucher`, the gateway splits them)
- Scheduling: `workers/tasks/shopee_api_pull.py`
