# ADR-125: TikTok ads from the Business API — one advertiser grant per shop, a daily pull into `campaign_metrics_daily`

**Status:** Accepted (owner decisions D473, batch-1215-restructure track R0-tiktok-ads)
**Date:** 2026-12-15
**Related:** ADR-034 (TikTok Business app and redirect URIs), ADR-116 (data use), migration 140 (`campaign_metrics_daily`), migration 153 (`source`), migration 158 (`158_b12_tiktok_ads_daily`; parked as 155, renumbered on the deploy tip, ETL-B12).

## Context

TikTok Shop sellers buy ads (GMV Max product / LIVE and auction campaigns) in TikTok Ads Manager.
The Shop Open API does not report ad spend, so Juli's ad cost and ROAS for TikTok shops had no
source. The TikTok Business app already existed (advertiser OAuth start and callback), but the
callback stored the token as a `tiktok_credentials` row for a synthetic user and nothing read it.

## Decision

1. **The grant belongs to a shop.** The advertiser OAuth start requires the seller's active,
   writable shop (`X-Shop-Id`); the signed state carries the shop id. The callback re-checks the
   seller may write that shop, exchanges the code and stores the long-term advertiser token sealed
   in `tiktok_business_grants` (kind `advertiser`, no refresh token, no expiry). Every advertiser id
   the token covers becomes a `tiktok_ads_links` row (added once; a reconnect adds a newer grant and
   no duplicate link). No `tiktok_credentials` row and no synthetic user. When the shop has a
   numeric TikTok shop id, the callback reads each advertiser's GMV Max stores
   (`/gmv_max/store/list/`) and records on the link the store whose id equals that numeric id
   (`tiktok_ads_links.store_id`, owner Q155, 2026-12-15); a failed read maps nothing and the grant
   is stored all the same.
2. **One daily job, one table.** `juli_backend.tiktok_ads_daily` (beat 23:13 UTC = 06:13 GMT+7)
   reads, per linked advertiser, the GMV Max PRODUCT and LIVE reports once per store that maps to
   the shop (the link's `store_id`, else `shops.tiktok_numeric_shop_id`; the report's documented
   parameter is the list `store_ids` and no `store_id` dimension is documented, so it is called
   with one store at a time) and the integrated auction report, for the last 7 days, and upserts one `campaign_metrics_daily` row per
   (shop, day, campaign) that spent or sold, with `source = 'api'` and `platform = 'tiktok'`
   (migration 158 adds `platform` and `business_id` and two checks). A Connector row is never
   overwritten. Amounts are stored in the advertiser's currency, never converted. A new link starts
   `juli_backend.tiktok_ads_backfill` (90 days) once; an enqueue failure never fails the callback.
   A store of the advertiser that maps to no linking shop is another TikTok shop: it is never
   read, and the run logs how many (`unmapped_stores`, a count, never an id). An advertiser whose
   GMV Max stores all map elsewhere writes nothing, auction ads included; one with no GMV Max
   store writes its auction ads. No new migration: `store_id` already exists (153) and is set at
   INSERT, and a link is unique per (shop, advertiser), so no store index is needed.
3. **Throttle and token errors.** Code 40100 stops the run until the next 00:00 UTC. An invalid
   token marks the grant that carried it `needs_reauth` (owner Q153, 2026-12-15: migration 158
   grants `juli_app` `UPDATE (status, last_error)` on `tiktok_business_grants`, a column grant
   only; `last_error` keeps the TikTok code, never the token) and the run continues with the next
   shop. The status read then answers `needs_reauth` and the seller sees "Kết nối lại".
4. **Status is read only.** `GET /v1/tiktok-ads/status` (seller, active shop) and
   `GET /v1/ops/shops/{id}/tiktok-ads` (Ops, Xem+) answer connected / not_connected /
   needs_reauth / error and the
   newest stored day; no token or advertiser id leaves the server. The reviewer reads the seller
   status route like `/v1/shops/me/permissions` (owner Q154, 2026-12-15, reviewer
   `ALLOWED_ENDPOINTS`): the sample shop has no grant, so it answers `not_connected`. The
   advertiser connect start stays on the reviewer CLOSED list.
5. **Secrets.** `TIKTOK_BUSINESS_APP_ID`, `TIKTOK_BUSINESS_APP_SECRET`,
   `TIKTOK_BUSINESS_REDIRECT_URI` come from the AWS secret; `TIKTOK_BUSINESS_API_BASE_URL` is an
   optional override. Missing app credentials are an `info` boot line, not a warning.

## Consequences

- TikTok ad spend reaches the same table the Shopee ads views read, keyed by `platform`.
- Open follow-ups: writing `tiktok_ads_campaigns` config rows; confirming on a live grant that a
  GMV Max `store_id` equals the Open Platform numeric shop id (the corpus notes do not say so).
  Until then a shop whose store does not match writes no GMV Max rows and is counted unmapped.
