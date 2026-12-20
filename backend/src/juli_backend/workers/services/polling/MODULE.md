# backend/src/juli_backend/workers/services/polling

## Purpose

Polls TikTok Shop resources on a schedule, respects rate limits, and hands each
fetched record to the ingest pipeline (ETL). Maintains incremental sync state per
shop. Client shop A production-read orchestration is the Phase 2 P2-A1 entry point.

## Public API

- `run_client_shop_a_poll_cycle(*, session, config, oauth_service, rate_limiter, handoff_fn, shop_id, resolve_credential=None, factory=None, create_resources=None, sync_state_repo=None, sleep=asyncio.sleep)` — scheduled/manual poll for orders, products, returns, inventory, and analytics; refreshes tokens, persists sync state, backs off on rate limits (also the ADR-021 manual-refresh poll hook). the required shop_id keyword names the shop being polled (#1995; required since fast track P61-D, which deleted the shop-less `client_shop_a_poll_beat`): the credential is resolved by core.security's per-shop read resolver and must be a read capability **owned by that shop**, so a connecting seller polls under their own token; there is no fallback to the configured production merchant
- `run_client_shop_a_material_resource_fetch(...)` — same parameters and the same shop_id semantics; the material-precompute entry point
- `ResolveCredentialFn` — `Callable[[AsyncSession, uuid.UUID | None], Awaitable[TikTokCredential]]`; the credential-resolution seam both entrypoints inject. Widened by #1995 to carry the shop, because the poll is per-shop and the one-parameter alias could not express `resolve_read_credential_for_shop`
- `ClientShopAPollConfig(app_key, app_secret)` — app credentials for poll cycles
- `SyncOutcome(resource, shop_id, fetched, persisted, failed, pages, backfill, skipped, error)` — what one step actually did (#1950's triple). `ok` is false when the fetch errored, any row was rejected, or the step dropped everything; `dropped_everything` is `fetched > 0 and persisted == 0`. `persisted` counts rows the ETL handoff accepted without raising, which is NOT proof of a committed row: `HandoffFn` is typed `-> None` and `make_etl_handoff` discards `EtlConsumer.ingest`'s verdict, so a DLQ'd row counts as accepted
- `PollStepDroppedRowsError(outcome)` — raised by a step that fetched rows from the vendor and persisted none of them. Carries the `SyncOutcome`
- `PollCycleTimeoutError(*, stage, budget_seconds, elapsed_seconds)` — raised when a cycle outruns its wall-clock budget, naming the stage it stopped at
- `PollCycleFailedError(failures, *, shop_id)` — raised at the END of a cycle in which any step landed nothing it should have landed (#1950 criterion 2): a failed vendor fetch, or rows fetched and all rejected. Narrower than `ok=False` on purpose — a PARTIAL persist does not fail the cycle, because one malformed row in 3,581 must not fail a seller's manual refresh; it is recorded instead, as tiktok_sync_state.last_outcome='failed' with real counts and no advance of .last_success_at, and as `degraded_steps` on the `poll_cycle_outcome` record. This is what turns the three fetch-error arms that `report` and return (`sync_orders`/`sync_products`/`sync_returns`) into a failed poll instead of a silent one; it is raised AFTER `sync_state` and the outcome records are written, so the evidence survives the failure. Carries the failing `SyncOutcome`s
- `cycle_budget_seconds()` — the cycle's wall-clock budget, from `CYCLE_BUDGET_SECONDS_ENV` (`TIKTOK_POLL_CYCLE_BUDGET_SECONDS`, default 1800s). Bounds *scheduling*, not execution: it refuses a stage that has not begun and cancels one parked on an `await`, but cannot preempt a synchronous `requests` or redis-py call in flight. The stage's remaining budget is published as the enclosing `pagination_scope`, so a per-fetch budget composes with it by `min` rather than by addition; the residual overrun is one in-flight vendor request (the 15s socket timeout) plus the current page's handoff loop
- `CYCLE_BUDGET_SECONDS_ENV` — name of that environment variable
- `sync_orders(*, resource, rate_limiter, handoff_fn, app_id, shop_id, sync_state)` — returns a `SyncOutcome`
- `sync_products(*, resource, rate_limiter, handoff_fn, app_id, shop_id, sync_state)` — returns a `SyncOutcome`
- `sync_returns(*, resource, rate_limiter, handoff_fn, app_id, shop_id, sync_state)` — returns a `SyncOutcome`
- `sync_inventory(*, resource, rate_limiter, handoff_fn, app_id, shop_id, sync_state, list_product_ids, page_size=DEFAULT_INVENTORY_PAGE_SIZE)` — returns a `SyncOutcome`; Search Inventory full-snapshot backstop; flattens nested SKUs before `tiktok.inventory.raw` handoff. `list_product_ids` is required, not defaulted: the endpoint hard-requires `product_ids` (#1948), and a default would reintroduce the silent empty fetch. Raises `TikTokAPIError` and `ValueError` rather than swallowing them — an empty `list_product_ids` result is a clean zero, not a failure. `pages` is always 0 by construction: Search Inventory is a single POST per batch and never walks a cursor, so nothing increments the scope's page counter (#1969 review F6)
- `sync_analytics(*, resource, rate_limiter, handoff_fn, app_id, shop_id, sync_state, promotion_resource=None, now=None)` — returns a `SyncOutcome` whose `fetched` counts rows offered (the step fans out over ~10 endpoints, so no single vendor row count exists); Analytics GET wire set (A-31–A-39) + optional A-25; date-window + pagination; hands normalized rows to ETL (#425). Each endpoint's `*_last_sync_at` watermark is STAGED where the write used to be and committed only if that endpoint's own rows landed (#1950 criterion 3) — an endpoint that offered rows and persisted none is held back and logs `poll_watermark_held_back`; an endpoint that offered nothing still advances, because a genuine empty window is not a failure
- `sync_creators(*, resource, rate_limiter, handoff_fn, app_id, shop_id, sync_state)` — returns `None`
- `backfill_shop(*, creators_resource, rate_limiter, handoff_fn, app_id, shop_id)`
- `ProductIdsFn` — `Callable[[], Awaitable[list[str]]]`; the shop's already-synced TikTok product ids that `sync_inventory` batches through, `page_size` at a time
- `DEFAULT_INVENTORY_PAGE_SIZE` — product ids per Search Inventory request (30; the only batch size confirmed against the live endpoint)

### Raw -> canonical (P101 W2)

- `sync_orders` / `sync_returns` take an optional `canonical` (`services.ingest.TikTokCanonicalSync`): the orders a step fetched are mapped to `order_lines` / `order_settlements` in the same job; the returns re-map the orders whose lines they name. `_PollStep.wants_canonical` marks those two steps; `_run_poll_step(..., canonical=)` passes it to them only.
- `sync_orders`' first read (no watermark) is bounded to the connect window by `create_time` (`services.ingest.order_search_kwargs`: the last `connect_days()` = 90 VN days).
- `finish_canonical(canonical, *, resources, rate_limiter, app_id, shop_key, queue=None, settled_since=None)` (orchestrate) ends the commerce steps of `run_shop_cycle`, the bootstrap fast phase and `_poll`: only ids queued BEFORE the cycle (the nightly reconcile's gaps, a previous job's returned orders) are re-fetched by id (Get Order Detail, 50 ids a call, one rate-limiter token a call); returned orders this cycle did not fetch are queued for the next cycle (no queue = not fetched), and the finance rows read since the cycle started become settlements. Never fails the cycle.
- `run_shop_cycle(..., refetch_queue=None)`: `poll_shop` passes the Redis queue the nightly `tiktok_canonical_reconcile` beat fills. `TIKTOK_CANONICAL_SYNC=0` turns the wiring off.

### Per-shop ingestion (fast track P1-B)

- `run_bootstrap_fast_phase(*, session, config, shop_id, rate_limiter, handoff_fn, ...)` — a connecting shop's fast phase: commerce cold start + the last `fast_days()` (env `FAST_DAYS_ENV`, default 30) days of analytics as one date-range pass, then scoring + card persistence through the injected `ScoreFn`; writes the shop's bootstrap state row and emits the bootstrap latency events. Returns `FastPhaseResult`
- `run_history_chunks(...)` — walks analytics backwards in `history_chunk_days()` chunks from the earliest stored day with NO look-back cap (ETL-B17, D500) until every dataset (SKU, product, shop) was refused as out of range (each refusal narrows the window to that dataset's limit; a dataset whose walk ended is skipped for the rest of the run) or `HISTORY_EMPTY_DAYS_TO_STOP` (60) days in a row had no data (counted in days, stored in `history_empty_chunks`); each recorded chunk also reads the orders created in it before the connect read (`sync_orders` on a `create_time` window; a refusal ends the order reads for the run). A walk the old code stopped at its 180-day cap (`stopped_at_old_cap`: earliest day == done day − `OLD_MAX_LOOKBACK_DAYS`, fewer than 60 empty days) is reopened once and its channel-block re-read restarts. Past A-33's look-back window (TikTok `28001022`, about 180 days) a chunk reads products from the list alone: one probe call finds the end (`a33_ended_before`), older chunks make no A-33 call. The end is stored across runs in `sync_state` key `shop_product_detail_lookback_ended_before` (endpoint `shop_product_detail_lookback`, `A33_LOOKBACK_STATE_KEY`, `load_a33_end` / `store_a33_end`; never moved back), so a later run makes no refused call. A `28001022` is read as that end only for a window starting more than `A33_LOOKBACK_MIN_AGE_DAYS` (150) days ago whose message names the look-back window (`is_a33_lookback_end`); any other is a product error (R2-2). Resumable, a rate-limited chunk is not recorded, stops between chunks when `history_budget_seconds()` runs low. Returns `HistoryResult`
- `run_shop_cycle(...)` — the scheduled cycle: the four commerce steps every time; analytics at most once per UTC day, from the last fully-fetched day + 1 to the probed latest available date, zero detail calls when nothing is new; re-scores after a day's pass (D11). Returns `ShopCycleResult` (`needs_bootstrap=True`, without polling, for a shop whose fast phase never completed)
- `enumerate_pollable_shops(session) -> list[PollableShop]` — the fan-out work list (migration 074's definer function on Postgres); since P64 (D73.2a) it also lists the sandbox shop (the current, non-colliding `sandbox_write` credential's own shop), which polls through that row (`ClientFactoryConfig.own_shop_sandbox_read`, `ReadOnlyTransportGuard`) and never for any other shop
- `sync_analytics_range(...)` — A-31/A-33/A-36 over a date range with bounded-parallel detail calls (`detail_concurrency()`, default 5) in worker threads; handoffs stay on the event loop; never stores a non-daily row. ETL-B13: the A-34 product list is read ONE CALL PER DAY and the A-33 detail once per listed product per window with `granularity=1D` (`PRODUCT_DETAIL_GRANULARITY`), each day's list row merged into that day's detail row. ETL-B17: out of range is per dataset (`refused_datasets`; `skip_datasets` leaves ended ones out; `HISTORY_DATASETS`). Returns `AnalyticsRangeResult`
- `reread_product_blocks(...)` (P101 W3, owner W3-Q4 = D) — one window (newest first) of the re-read of the A-34 channel blocks back to `blocks_reread_floor(today, history_floor)` (the history walk's earliest day, ETL-B17 A7; 90 days before the walk has stored any): one A-34 list call per day, one A-33 detail call per product for the window, each day's list row merged into its detail row (the A-33 content types are written back, never wiped); a failed detail hands off nothing. Cursor `shop_product_blocks_reread_through` in `sync_state` (endpoint `shop_product_blocks_reread`) moves only on a complete window; `None` once the floor is reached. Past A-33's look-back window the window is read from the list alone and is complete (`a33_ended_before`, `LOOKBACK_REFUSAL_CODE`), so it never repeats
- `ingestion.run_blocks_reread(...)` — the nightly `tiktok-layer4-rebuild` beat's per-shop re-read (up to 3 windows, under the shop's `cycle` lock), then the layer-4 rebuild of the re-read days. `ingestion.refresh_analytics_layer4(run, analytics)` — the shop cycle rebuilds the layer-4 rows of the days its analytics pass landed (no vendor call)
- `RedisShopIngestLock` / `ShopIngestLock` — per-shop mutexes and enqueue de-duplication markers (`LockName`)

All three entrypoints resolve the shop's own credential (under that shop's
plain scope), assert it, then hold the sticky shop scope for the run. Celery
wrappers: `workers/tasks/shop_ingestion.py`.

```python
from juli_backend.workers.services.polling.analytics_range import (
    AnalyticsRangeResult,
    DeadlineLike,
    DETAIL_CONCURRENCY_ENV,
    MAX_RANGE_DAYS_ENV,
    MergeListRowFn,
    HISTORY_DATASETS,
    A33_LOOKBACK_STATE_KEY,
    A33_LOOKBACK_MIN_AGE_DAYS,
    LOOKBACK_REFUSAL_CODE,
    a33_window_is_old,
    is_a33_lookback_end,
    load_a33_end,
    store_a33_end,
    PRODUCT_DETAIL_GRANULARITY,
    a33_needed,
    is_lookback_refusal,
    acquire_or_wait,
    blocks_reread_floor,
    detail_concurrency,
    is_out_of_range,
    iter_windows,
    max_range_days,
    parse_vendor_date,
    probe_latest_available_date,
    sync_analytics_range,
    utc_today,
)
from juli_backend.workers.services.polling.ingestion import (
    BOOTSTRAP_BUDGET_SECONDS_ENV,
    FAST_DAYS_ENV,
    HISTORY_BUDGET_SECONDS_ENV,
    HISTORY_CHUNKS_PER_TASK_ENV,
    HISTORY_CHUNK_DAYS_ENV,
    HISTORY_EMPTY_DAYS_TO_STOP,
    OLD_MAX_LOOKBACK_DAYS,
    stopped_at_old_cap,
    FastPhaseResult,
    HistoryResult,
    PollableShop,
    ScoreFn,
    ShopCycleResult,
    bootstrap_budget_seconds,
    enumerate_pollable_shops,
    fast_days,
    history_budget_seconds,
    history_chunk_days,
    history_chunks_per_task,
    log_transition,
    max_stored_analytics_day,
    run_bootstrap_fast_phase,
    run_history_chunks,
    run_shop_cycle,
)
from juli_backend.workers.services.polling.shop_lock import (
    InMemoryShopIngestLock,
    LockName,
    RedisShopIngestLock,
    ShopIngestLock,
    shop_lock_key,
)
```

Out-of-scope workers removed (Phase 2 cleanup): `sync_livestreams`,
`sync_settlements`. Incremental inventory changes use webhook `#68 INVENTORY_CHANGED`
(catalog → `tiktok.inventory.raw`); poll remains the reconciliation backstop.

## Dependencies

- `juli_backend.integrations.tiktok` — resource modules, `RateLimiter`, `ProductionReadClientFactory`, exceptions
- `juli_backend.core.security` — `resolve_production_read_credential` (fleet-wide entry only), `TikTokOAuthService`, and since #1995 the per-shop read resolver #1365 added beside them
- `juli_backend.repositories.repos` — `TikTokSyncStateRepo`
- `juli_backend.services.ingest_dispatch` — `HandoffFn` type

## Key Behaviors

- `run_client_shop_a_poll_cycle` accepts any **read-capable** credential (production_read or seller_connect) owned by the shop named by its required shop_id; it rejects SANDBOX_VN by capability *and* by merchant id. The guard runs before the sticky shop scope is entered, so an unverified credential never confers a tenant scope (#1995)
- The vendor client signs with the credential's own merchant authorization id, not the deployment-configured production merchant constant — the change that lets two shops call the vendor under their own authorizations
- Token refresh via `refresh_merchant_tokens` before each cycle
- Sync cursors persisted in `tiktok_sync_state` per shop + endpoint (`orders`, `products`, `returns`, `inventory`, analytics keys)
- Inventory uses `inventory_last_sync_at` watermark only (Search Inventory has no `update_time` filter)
- Analytics uses `start_date_ge` / `end_date_lt` (YYYY-MM-DD) one-day UTC windows; LIVE A-26–A-29 not wired
- Rate-limit backoff waits for Redis TTL via `RateLimiter.is_exhausted` / `time_until_reset`.
  A cycle can now fail in three ways, all loud: MID-CYCLE on an inventory vendor error or a
  non-dict inventory response (#1948, aborts before `sync_analytics`); mid-cycle on a
  `PollStepDroppedRowsError`; and AT THE END on `PollCycleFailedError` when any step reported
  `ok=False` (#1950). The last one is what closes the swallow #1969 left in place: a fetch error
  in orders/products/returns is reported by the step and returned, and before #1950 the cycle
  completed over it. Every path persists what completed — `orchestrate.py::_record_cycle` writes
  partial `sync_state` AND the per-endpoint verdicts before the exception propagates, so a
  step-4 failure discards neither steps 1–3's watermarks nor the record of what broke. Analytics
  not running at all on an inventory failure remains a known, accepted cost
- `handoff_fn: Callable[[str, str, bytes], Awaitable[None]]` — invoked with
  `(channel, shop_key, payload_bytes)` per record
- Rate limit denied → logs `rate_limited` and returns without handoff
- `TikTokAPIError` → logged with the step's outcome at ERROR, no state update, and the step's
  `ok=False` verdict fails the cycle at the end (#1950). `sync_inventory` re-raises on the spot
  instead (#1948), and creators scope errors re-raise for re-consent
- `PermissionDeniedError` on creators → re-raised for re-consent flows
- `sync_state` updated **only** when at least one record was handed off — for the four search steps inline (`if rows and outcome.persisted`), for the ~10 analytics endpoints through `_StepRun.stage_watermark` / `flush_watermarks`, which charges each endpoint the rows offered between its stage point and the next one. The flush also runs from `_StepRun.__exit__`, so a step that dies at endpoint 4 of 10 keeps the three that worked
- `tiktok_sync_state` also records the LAST VERDICT per endpoint (#1950 criterion 4), in six columns owned by `backend/models`: tiktok_sync_state.last_outcome (one of ok, skipped, dropped, failed), .last_outcome_at, .last_fetched, .last_persisted, .last_error and .last_success_at. Written by `TikTokSyncStateRepo.record_outcomes`, which INSERTS a row for an endpoint that has no cursor. The analytics step records ONE verdict row, keyed tiktok_sync_state.endpoint = 'analytics', rather than fanning out over the seven analytics endpoints — fanning out stamped a success on an endpoint a cycle never ran (A-25 without `promotion_activity_ids`), and `load` ignores that row because `_ENDPOINT_STATE_KEYS` has no such key — so `last_success_at IS NULL` answers "has this endpoint ever succeeded" instead of it being inferred from a missing row. This is the only half of the outcome that survives the Celery worker, where `logger.extra` fields are dropped (#1978)
- Channel names: `tiktok.orders.raw`, `tiktok.products.raw`, etc.
- `app_id, shop_id` — rate-limiter bucket and ETL shop key

## Wiring

Use `make_etl_handoff(etl_consumer)` from `juli_backend.services.ingest_dispatch`
the same way as the webhook receiver. The scheduled poll is `run_shop_cycle`
(`ingestion.py`), enqueued per shop by `shop-poll-fanout`.
