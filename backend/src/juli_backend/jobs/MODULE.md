# workers

Background workers: Celery task execution, scheduled polling sync.

**Includes:** TikTok polling (`services/polling/`), webhook receiver (`api/services/webhook/`).

## The per-shop job chain (batch 1217 ETL-R2, spec v7 §6.3)

Ingest (`services/ingest`) commits a post and emits `shop.ingested`
(`services/ingest/events.py`, dispatched after the outermost commit); it rebuilds nothing
inline. `tasks/shop_chain.py` coalesces the events per (shop, platform) in Redis (one shop lock, `SET NX EX` 1 h, renewed by
every step of a live chain; later events queue and re-arm the chain when it ends); the 10-minute beat `shop_chain_restart_stranded` (Q248) restarts a shop whose pending list waits behind an expired lock, as a catch-up through the same lock and runs
`shop_chain.STEPS` as one Celery chain: facts -> gold -> windows -> bottleneck -> card_sync -> signals ->
cards -> measurement -> record. A failed step stops that shop's chain only (logged
`shop_chain_step_failed`, type only); a KPI refusal in `windows` is an answer, not a failure.
`windows` first writes the L3 windows and baselines (ETL-B18, `metric_windows.py`, both
platforms, shadow) of the days gold rebuilt (`ctx["gold_days"]`, from `apply_gold`; in a
catch-up also every gold day built since the gold step started): window end days D … D+n-1,
baseline end days D … D+90 / D+108 / D+263; a failure there is logged
(`shop_chain_metric_windows_failed`, type and frames only) and the step goes on.
`bottleneck` (ETL-B4, `bottleneck_signals.py`, both platforms) runs the engine on the newest
stored end day of each window and replaces that key's `bottleneck_signals` rows (one transaction
per window, plus one `judged` marker row so a clear day differs from a day it did not run;
`stale` (Shopee, rule A, D684 1b) = the newest complete confirmed gold day (`orders` and `views` stated; `MetricWindowsRepo.newest_complete_day`) is `STALE_TAIL_DAYS` (2) or more days before yesterday VN; the end day is never the partial current day: not stale = the newest stored end day at or before the newest complete day, stale = the newest stored end day at or before yesterday; logged per shop and window as `bottleneck_stale_tail` (judged end day, tail length, flag, `basis=newest_complete`); TikTok = newest stored end day at or before yesterday, NULL, no log; NULL for the backfill; the Ops freshness alert no longer feeds it); a failed window is logged
(`shop_chain_bottleneck_failed`) and recorded in `ctx["bottleneck"]`, never a stop. Its deploy
backfill (`workers/tasks/bottleneck_signals_backfill.py`, queued at `worker_ready`) writes the
two stored end days before the newest judged end day per shop and window (that one is the chain step's, which knows
`stale`; none judged yet: before the newest stored end day at or before yesterday VN, passed in by the task; never after yesterday), skipping end days stamped with the current `ENGINE_VERSION`, re-checked under the key's
advisory lock.
ETL-B5 t5 (D846): the engine input (`metric_windows.load_engine_input`) also carries, per funnel
metric, the worst day of the products whose rule 1 reaches (a) (one row per product and metric),
one extra statement per engine run when there is such a product, none otherwise; candidates whose check could not run are logged as a
count (`a_leave_one_out_unavailable`).
`card_sync` (ETL-B5, `card_sync.py` + `domains/decisions/card_sync.py`) runs for a platform the
kill switch `BOTTLENECK_CARD_SYNC_PLATFORMS` lets through (`core/config/card_sync.py`, read per
call; unset = `shopee`, empty = nowhere and every shop keeps today's cards step). It reads the
shop's Settings window (`engine_window`), the end day `bottleneck` wrote for it and the end day
before, and moves engine cards by key (create + send, update in place, resolved after 2 clear
days, expired after one window unanswered, window changed; none on stale data or on a key held by
a running, manual or other open card), logged `card_sync_done` with counts only; a failure is
logged (`shop_chain_card_sync_failed`) and recorded, never a stop. The switch is per shop (D690, D853):
the owner's `bottleneck_engine` shop rule (`shop_rules.bottleneck_engine_on`), read once, first,
in its own session; a failed read is off (`card_sync_switch_read_failed`). Not the ETL-R5
`decision_read_switches`. Not set = the engine cards are hidden (shadow,
`decisions.reader.is_shadow`) and the `cards` step runs `daily_generation` whole. Set = visible
engine cards and `daily_generation.run_one(bottleneck=False)` (no bottleneck path; the
opportunity, listing and KOL passes, the expiry and the lifecycle sweep run), also on a day card
sync failed. TikTok is not wired (`CARD_SYNC_WIRED`: the TikTok emission runs from the ingest
scoring, not this chain): naming it logs `card_sync_platform_not_wired` and changes nothing.
The `facts` step also turns a Shopee title edit (an item-level `platform_item_snapshots` row a
committed `item_snapshot` post wrote with a new title) into an `external_changes` row through
`product_history.store.record_title_change` (`record_title_edits`, D665 / Q261; idempotent on the
snapshot id; a failure is logged and stops nothing).
Every step lands its read-cache bumps. `record` writes one `system_shop_chain` Ops audit row per
run. Beat `shop-chain-catchup` (19:00 UTC = 02:00 GMT+7) runs the full chain, with the whole
14-day / 90-day gold window, for EVERY active shop, through the same shop lock (a shop with a
running chain gets its catch-up right after it), and its first step takes the events a lost
chain left queued; then it starts the history extension and product fanout. A shop that is NOT
active but still has open cards (R1, owner 2026-12-20) gets the close rules only from the same
catch-up (`catchup_plan` mode `close_rules`, `shop_chain.run_close_rules`: TikTok the sweep (quá
hạn, không kết luận, the overdue close) and the stored fields; Shopee the 7-day card expiry and
the lifecycle sweep), no data rebuild and no other step; a failure is logged by type and stops no
other shop. The `alerts` step logs a failed stock compute and goes on (market and record
still run) and writes the ready mark once per shop per GMT+7 day. The Connector's
daily-run tick and the sample-shop load hand the shop's chain an event instead of calling a
job. `shop_chain.OFF_BEAT_JOBS` lists the tasks the chain replaced on the beat; they stay
registered for a manual run. ETL-R5: the Shopee `cards` step first copies the shop's legacy cards
and plans into `decision_cards` / `decision_plans` (`domains/decisions` backfill, also the off-beat
task `juli_backend.decisions_backfill`); a failed copy is logged and never stops the generation.
The 07:00 stock alert
keeps its own beat for now. TikTok cards (Q187, owner 2026-12-20): the full lifecycle tick
(`juli_backend.tiktok_card_lifecycle`: start-time writes, write retries, the quá hạn / close
rules, the stored API fields) is the chain's `cards` step, so it runs after each ingest and in the
02:00 catch-up; beat `tiktok-card-retry` (`juli_backend.tiktok_card_retry`, hourly at :14, 24 fires
a day, was 96 on :14/:28/:44/:58) does the start-time writes and the write retries only, so a
due start fires with no ingest. The beat table fires 542 times a day (614 before Q187).

## Retired: the reference-shop KPI beats (fast track P61-D, owner D72.5, 2026-10-21)

`mock-analytics-hourly-reconcile` (#533, ADR-038 §5) and `analytics-backfill-topup` (#791)
recomputed / topped up ONE shop (`DEMO_REFERENCE_SHOP_ID`) for the public
`GET /v1/demo/analytics` envelope, which the web app no longer reads. Route (now 410 Gone),
beats, tasks and the env read are gone (Supabase egress). Every shop's analytics lands through
its own `poll_shop` cycle; no worker reads `DEMO_REFERENCE_SHOP_ID`.

## Stored errors carry no data (D16, 2026-10-27)

`shop_ingestion_state.last_error` and `tiktok_sync_state.last_error` (and the
`poll_step_outcome` / `shop_bootstrap_failed` log fields) hold
`core.privacy.error_label(exc)` -- the class and the vendor's numeric code
(`TikTokAPIError code=105001`) -- never `repr(exc)`, which can echo a vendor body or
the buyer data a validator rejected. Worker engines set `hide_parameters=True`
(`database.ENGINE_DEFAULTS`). `tests/unit/test_no_raw_buyer_stores.py` fails on a new
`repr(exc)` into a `last_error`; older rows are relabelled by
`services/privacy/payload_cleanup`.

## Boot env report (fast track P61-D)

`celery_app.py` (worker and beat) and the API lifespan call
`core.config.log_runtime_env_report(process)`: one `runtime_env_missing` WARNING per missing
required variable / flag that is off, never a value. `_skip_if_unconfigured`
(`tasks/shop_ingestion.py`) logs `shop_ingestion_skipped_unconfigured` at WARNING with the
missing names on every skip.

## Partner reviewer mark (batch-1201, owner decision #174)

`reviewer_mark.connect_reviewer_mark()` (called by `celery_app`) connects Celery's
`before_task_publish`, `task_prerun` and `task_postrun`: a message published inside a partner
reviewer's request (or inside a task so marked) carries the `juli_reviewer_session` header, and
its run in the worker is inside `reviewer_session`. `tasks/agent_workflow._construct_runner`
and the production write resolver (tool executions) then refuse every shop but Juli's writable
TikTok sandbox (`services/execution.refuse_reviewer_off_sandbox`). A beat that picks up a row
later publishes unmarked.

## Keyword roles run inside the nightly Shopee rebuild (batch-1201-c M2)

`shopee-layer4-rebuild` (22:27 UTC daily, `tasks/shopee_layer4_rebuild.py`) first calls
`services/shop_keywords/role_job.run_assign_roles`: every enabled keyword seed with no role, of
every active Shopee shop, gets one by the fixed rules (`shop_keywords/roles.py`), so no
Connector post or Ops action is needed. One session, shop scope and commit per shop; a failing
shop stops no other. The role step and the rebuild run on one event loop and neither can skip the
other. Task result keys `keyword_roles_set`, `keyword_role_shops_failed` (absent when the role
step itself failed: log `shop_keyword_roles_failed`).

## Status: LEGACY (fast track P53, D62, 2026-10-18)

Marker only — no behaviour changed, nothing moved or deleted (owner-approved audit cleanup,
`juli-audit/backend.md`). `tenant_context_wrapper.py` (`task_with_tenant_context`, ADR-085 d.2) is used by no task; tasks set their shop scope themselves. RLS-adjacent, so kept. `tasks/client_shop_a_poll_beat.py` (`client_shop_a_poll_cycle`, `shop_id=None`) was deleted by fast track P61-D (D71.4, audit C4) together with the shop-less poll paths only it used.

## Worker database connections (fast track P62-B, D72.4 -- not changed)

`database.ensure_worker_session_factory` builds one engine per process with `NullPool`
(#871): every Celery task enters through `asyncio.run()`, i.e. a fresh event loop, and a
pooled asyncpg connection is bound to the loop that opened it ("Future attached to a
different loop"). So each worker *session* opens a new pooler connection (TCP + TLS +
Supavisor auth -> `pgbouncer.get_auth`, then `DISCARD ALL` on close). `DATABASE_URL` is the
Supavisor SESSION pooler (port 5432, ADR-086): prepared statements and a client-side pool
would be safe there; the transaction pooler (6543) would need `statement_cache_size=0`.
A pooled worker engine needs a per-process persistent event loop for every task (21 task
modules call `asyncio.run`) -- deliberately not done in P62-B (owner, 2026-10-21: skip if
risky before the cycle reset); see fasttrack/DEBT.md.

`processed_events_retention` (nightly 20:34 UTC): D72.2, see `services/etl/MODULE.md`.

## Old paths (W3 move, ETL-MC-leaf)
`celery_app`, `agent_broker_guard`, `agent_runtime_boot`, `dispatch_binding`, `reviewer_mark`,
`tenant_context_wrapper`, `shop_chain` and `tasks/{database,ops_audit_retention,ops_openai_alert,
privacy_account_purge,reaper,shop_chain}` moved here from `workers/`. The old dotted paths are
`sys.modules` shims (same module object) until Phase 5, so `celery -A juli_backend.workers.celery_app`,
string patch targets and Celery task names are unchanged. `workers/tasks/__init__.py` stays the
registration list and `celery_app.autodiscover_tasks(["juli_backend.workers.tasks"])` is unchanged;
other modules' task files stay in `workers/tasks` until their own move. Ratchet:
`tests/unit/test_jobs_move.py`.
