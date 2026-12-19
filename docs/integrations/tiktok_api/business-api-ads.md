# TikTok Business API (ads) — what Juli reads

R0-tiktok-ads, ADR-125. Shapes below are the documented v1.3 shapes; test fixtures are synthetic.

## Connection

| Step | Route | Notes |
|------|-------|-------|
| Start | `GET /v1/auth/tiktok/business/start` | bearer + `X-Shop-Id` (writable shop); answers `authorize_url` with a signed state naming the user and the shop |
| Callback | `GET /v1/auth/tiktok/business/callback?auth_code=&state=` | exchanges the code (`/open_api/v1.3/oauth2/access_token/`), stores the long-term token sealed in `tiktok_business_grants`, links every `advertiser_ids` entry in `tiktok_ads_links`, starts the 90-day backfill for new links |
| Status | `GET /v1/tiktok-ads/status`, `GET /v1/ops/shops/{id}/tiktok-ads` | read only: `status`, `advertiser_count`, `last_sync_day`, `connected_at` |

The advertiser token has no refresh token and no expiry; the refresh beat never touches it.

## Calls (header `Access-Token`, envelope `{code, message, request_id, data}`)

| Call | Path | Used for |
|------|------|----------|
| Advertiser info | `/advertiser/info/` | currency |
| GMV Max stores | `/gmv_max/store/list/` | the store that is the linking shop (its id = `shops.tiktok_numeric_shop_id`, kept on `tiktok_ads_links.store_id`); other stores are counted unmapped, never read (Q155) |
| GMV Max report | `/gmv_max/report/get/` (`PRODUCT`, `LIVE`), once per mapped store (`store_ids=[store]`) | `cost` → spend, `gross_revenue` → GMV, `orders`, `roas_bid` → ROAS target |
| Integrated report | `/report/integrated/get/` (`AUCTION_CAMPAIGN`) | `spend`, `impressions`, `clicks`, `onsite_shopping` → orders, `total_onsite_shopping_value` → GMV |

Rows are keyed `dimensions.campaign_id` + `dimensions.stat_time_day` (`YYYY-MM-DD 00:00:00`).

## Errors

| Code | Meaning | Juli |
|------|---------|------|
| 40100 | rate limit | stop the run, retry after 00:00 UTC |
| invalid access token | grant revoked or replaced | mark the grant `needs_reauth` (`last_error` = the code only), continue with the next shop; the seller sees "Kết nối lại" |

## Storage

`campaign_metrics_daily`: `source = 'api'`, `platform = 'tiktok'`, `derivation_version = 'r0_tiktok_ads_v1'`,
`currency` as reported (never converted). Only campaigns that spent or sold that day get a row.
A row whose `source` is not `api` (Connector) is never overwritten.
