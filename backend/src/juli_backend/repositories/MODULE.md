# backend/src/juli_backend/repositories

## Purpose

Data access, one module per aggregate, all on the contract stated in `_base.py`:
a repository borrows the caller's `AsyncSession` and never commits; anything
under a shop extends `ShopScopedRepo` so `shop_id` filtering is structural;
`get` raises `NotFound` while `find`/`get_by_*` return `None`; timestamps are
naive UTC (`utc_now_naive`, #1138); `upsert` is declared via `_lookup_attrs`
and inherited, refusing stale `update_time` and surviving a concurrent insert.

## Public API

Import from the package root: `from juli_backend.repositories import OrdersRepo`.
`repos.py` re-exports the same names for callers written before the split.

| Module | Owns |
|--------|------|
| `identity` | `UsersRepo`, `ShopsRepo` |
| `tiktok_credentials` | `TikTokCredentialRepo` (tokens encrypted at rest; `has_scope` fails closed on empty/NULL scopes), `TikTokSyncStateRepo`, `parse_granted_scopes` |
| `commerce` | `OrdersRepo`, `OrderItemsRepo`, `ReturnsRepo`, `ProductsRepo`, `InventoryRepo`, `SettlementsRepo` |
| `analytics` | `CreatorsRepo`, `LivestreamsRepo`, `AnalyticsPerformanceRepo`, `GoldKpiEnvelopesRepo`, `AnalyticsKpiEnvelopesRepo` |
| `decisions` | `AlertConfigsRepo`, `AlertHistoryRepo`, `RecommendationsRepo`, `ActionCardsRepo` |
| `graph` | `GraphRepo` |
| `bronze` | `BronzeRawPayloadsRepo` base + the four bronze table writers |
| `workflow` | `WorkflowWebhookSignalsRepo`, `WebhookRawEventsRepo`, `ToolExecutionsRepo`, `WorkflowOutcomeRecordsRepo` |
| `backfill` | `AnalyticsBackfillPartitionsRepo`, `redact_secrets` |
| `production_write` | `ProductionWriteAuthorizationsRepo` |
| `metric_windows` | `MetricWindowsRepo` (ETL-B18, module metrics): the one writer of `metric_windows` / `metric_baselines` (replace the rows of a set of end days) and the gold day reads they are built from (confirmed basis); `newest_complete_day` (ETL-B5 rule A): one statement, the newest confirmed shop day on or before a bound (within a lookback) with `orders` and `views` both stated, or None; `newest_end_days` takes an `on_or_before` bound; `worst_funnel_days` (ETL-B5 t5): one statement, one row per (a) candidate and funnel metric: the window's worst day (ties: earliest) with the window's stated sums and day count |
| `bottleneck_signals` | `BottleneckSignalsRepo` (ETL-B4, module cards): the one writer of `bottleneck_signals` (`replace`: DELETE + INSERT of one shop, window and end day under a transaction advisory lock; called by `jobs.bottleneck_signals.write_end_day` only) and its key read; ETL-B5 readers `latest_judged` (the newest judged end day's marker of a window) and `signals` (that end day's signal rows by rank, optionally one level / item) behind `services/bottleneck_signals`; no UPDATE |
| `shop_diagnosis` | `ShopDiagnosisReportsRepo` (stored ADR-108 reports, one per shop / end date / ranking), `ShopMetricRankingsRepo` (ADR-109 d.5 rankings, one per shop / end date / stream / metric) |
| `shopee_analytics` | read-only Shopee queries behind `services/shopee_analytics` (P90 step 7): `ShopeeOrderLinesRepo`, `PlatformDailyMetricsRepo`, `PlatformPeriodMetricsRepo`, `PlatformItemsRepo` (for a TikTok shop also its `products` names and one product's price / SKU quantities), `PlatformItemSnapshotsRepo`, `PlatformPromotionsRepo`, `ShopRulesReadRepo`, `ShopKeywordSeedsReadRepo`, `AdCampaignPurposesReadRepo`, `PlatformFeeFormulasReadRepo`, `MarketKeywordMetricsReadRepo`. No writes: the ingest gateway is the writer of these tables |
| `shopee_product_ads` | `product_ads_days`, `sum_product_ads_days`, `ProductAdsDay`: per-product Shopee ads per day from the 1-day `ads_campaign_period` rows (ETL-B9, D651). Read only |

## Adding a repository

Read `_base.py`. Set `_model` and, for synced entities, `_lookup_attrs`. Build
every query through `self._scoped(shop_id, ...)`. Put it in the module that owns
its aggregate, or add a module if it is a new aggregate, and export it from
`__init__.py`. Test it the way `tests/unit/test_repositories_commerce.py` does.

## Must not

- `commit()` or `rollback()` — the transaction belongs to the caller.
- Hand-write `Model.shop_id == shop_id` inside a `ShopScopedRepo` subclass.
- Import from `services`, `api`, `workers` or `integrations`
  (`.importlinter.toml`: `repositories -> {models, database}`). The one
  grandfathered edge is `tiktok_credentials -> integrations.tiktok`, carried in
  the baseline and documented in that module.
- Write aware datetimes into `TIMESTAMP WITHOUT TIME ZONE` columns.
- Bypass the one-writer map for medallion tables (`database/MODULE.md`).
