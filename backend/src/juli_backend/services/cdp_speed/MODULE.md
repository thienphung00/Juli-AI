# backend/src/juli_backend/services/cdp_speed

## Purpose

CDP **Speed layer** helpers for webhook-driven, OLTP-shaped freshness (ADR-047 A1).
This package plans **bounded Partner fetches** after material webhooks — not full
Client shop A poll cycles or unbounded analytics fan-out.

## Public API

Import from the package root:

```python
from juli_backend.services.cdp_speed import (
    plan_targeted_fetch,
    TargetedFetchPlan,
    FetchResource,
    run_shared_compute_job,
    SharedComputeJob,
    scoring_stage_enabled,
    decision_rules_scoring_stage,
)
```

- ``plan_targeted_fetch(*, shop_id, catalog_id=None, event_type=None, payload_hints=None)``
  → ``TargetedFetchPlan`` — resolves catalog id (directly or via ``event_type`` using
  ``webhook_catalog``), returns **empty** plan for non-material events, otherwise a
  bounded tuple of named ``FetchResource`` entries (endpoint path + ``ProductionReadResources``
  attribute). Testable without live Partner.
- ``TargetedFetchPlan`` — ``catalog_id``, ``shop_id``, ``resources``; ``is_empty`` when
  no fetch is required.
- ``FetchResource`` — ``name``, ``endpoint_path``, ``resource_attr``.
- ``static_fetch_resource(name)`` → ``FetchResource`` — canonical named resource
  definition, for callers outside the material matrix (e.g. the hourly gap plan)
  that must not duplicate endpoint-path literals inline (#880).
- ``CLIENT_SHOP_A_POLL_RESOURCE_NAMES`` — frozenset of domain poll attrs
  (``orders``, ``products``, ``returns``, ``inventory``) for negative tests vs
  ``_CLIENT_SHOP_A_POLL_STEPS``.
- ``run_shared_compute_job(session, job)`` / ``SharedComputeOrchestrator.run(job)``
  → executes **bronze append → silver upsert → gold envelope write → Decision scoring
  branch** in order for one shop-scoped material trigger (ADR-046 Q4). Accepts
  ``enqueue_reason``, ``TargetedFetchPlan``, and a per-trigger ``idempotency_key``.
- **Decision scoring branch (#713 / B-1):** after the gold KPI envelope commits, the
  orchestrator dispatches an injectable ``scoring_stage`` callable — same enqueue, same
  ``job`` inputs already fetched into bronze/silver this run, **no second Partner fetch
  cycle**. Gated by ``scoring_stage_enabled()`` (env ``CDP_DECISIONS_SCORING_ENABLED``,
  default **OFF**) or an explicit ``scoring_enabled=`` override on the orchestrator /
  ``run_shared_compute_job``. **Isolated failure domain:** a scoring exception is caught,
  logged (``shared_compute_scoring_stage_failed``), and rolled back on its own — it never
  fails or reverts the already-committed KPI write. ``SharedComputeResult.scoring_dispatched``
  / ``.scoring_succeeded`` (``None`` when the branch was skipped) surface the outcome. The
  default ``scoring_stage`` (when no override is injected) is a **safe no-op stub** —
  B-1 is wiring/dispatch only. KPI freshness and Decision surfacing cadences stay
  independently controllable (dual cadence, ADR-038 §6) — this seam does not implement
  or throttle surfacing.
- ``decision_rules_scoring_stage(session, job)`` **(#714 / B-2; wired to persistence
  by the #715 / B-3 Meta routing correction; wired to the emission/surfacing budget
  by the #716 / B-4 Meta routing correction):** the real ``ScoringStageFn``
  implementation — adapts the seam's ``(session, SharedComputeJob)``
  signature onto ``juli_backend.services.scoring.pipeline.run_daily_scoring_for_shop``,
  the **same** callable manual refresh (``POST /v1/action-cards/refresh`` ->
  ``run_action_card_refresh``) uses (ADR-021). One scoring implementation, no forked
  math. Computes the ``DailyScoringResult`` candidate, **persists** it via
  ``juli_backend.services.action_cards.persist.persist_scoring_result`` — the same
  idempotent, status-preserving persistence boundary the manual refresh path uses, no
  second persistence path (ADR-021) — then **applies the emission/surfacing budget**
  via ``juli_backend.services.action_cards.emission_budget.apply_emission_budget``
  immediately after, on the same compute run (PRD #599: "candidate upsert -> emission
  filter"), and returns the ``DailyScoringResult`` unchanged. Every ranked
  recommendation is still persisted as an ``"active"`` candidate regardless of budget
  outcome — the budget only decides ``surfaced_at`` / ``suppressed_reason`` on top of
  that. **Dual-cadence commit boundary:** the persisted candidates are committed
  (``await session.commit()``) *before* the emission budget runs, so a budget failure
  can never roll back what ``persist_scoring_result`` just wrote; the budget's own
  writes are rolled back on failure and the exception is re-raised (logged with stage
  context first) rather than swallowed, landing in the orchestrator's own isolated
  scoring failure domain exactly like a persistence failure would (rolled back there,
  never touching the already-committed KPI envelope). Wired as the default
  ``scoring_stage`` at **both** production continuous-trigger call sites —
  ``services/webhook/material_worker.py``'s ``_default_shared_compute`` (material
  webhook trigger) and, until fast track P61-D retired it (owner D72.5), the hourly
  reference-shop reconcile (``mock_analytics_reconcile``,
  PRD #599 user story 30 — gap reconciliation must heal Decision staleness the same
  way it heals KPI envelope staleness); actual execution still stays gated by
  ``scoring_stage_enabled()`` (default OFF) — wiring the callable does not flip the
  rollout flag. The A2 Batch reconcile path (``services/cdp_batch/batch_reconcile_orchestrator.py``,
  out of scope for A1) constructs ``SharedComputeOrchestrator`` directly and is not
  wired here.
- ``webhook_catalog_enqueue_reason(catalog_id)`` → ``webhook_catalog:<id>`` for material dispatch.
- ``job_correlation_token(shop_id, idempotency_key)`` — bounded log/bronze correlation token.
- ``execute_targeted_fetch_to_bronze`` — production fetch boundary via ``targeted_fetch_sync``
  (orders/returns only; no workers imports). P101 W2: the fetched orders and returns are also
  mapped to the canonical tables in the same job (``services.ingest.tiktok_canonical``, one
  ``TikTokCanonicalSync(scope_each_call=True)`` per job, then ``finish`` queues the returned orders it
  did not fetch for the shop's next poll cycle; a webhook job never fetches order detail by id); ``TIKTOK_CANONICAL_SYNC=0`` turns it off.
- ``make_targeted_fetch_bronze_handoff`` — Speed-layer adapter that delegates append-only
  persistence to the ETL-owned bronze writer.
- ``SharedComputeJob`` — ``shop_id``, ``shop_key``, ``enqueue_reason`` (``webhook_catalog:<id>`` or
  ``reconcile_hourly``), ``fetch_plan``, ``idempotency_key``, optional ``event_type``.
- ``SharedComputeResult`` — ``bronze_appended``, ``silver_promoted``, ``gold_written``.
- ``QUOTA_GUARDED_RESOURCE_NAMES`` — frozenset of resource names blocked on routine
  material/hourly paths: A-38/A-39 bestselling ranks (ops-only, never a Demo KPI input)
  and A-31/A-33 unbounded order/video detail fan-out. Standalone module with no
  orchestrator dependency — reusable by the hourly client shop A Mock reconciler (#632).
- ``is_quota_guarded(resource_name)`` → ``bool`` — O(1) membership check.
- ``quota_guard_reason(resource_name)`` → structured defer reason string; raises
  ``KeyError`` if the resource isn't guarded (call after ``is_quota_guarded``).

## Event → resource matrix (material catalog)

Locked material ids from ``webhook_catalog.MATERIAL_CATALOG_IDS`` (#532 / ADR-038):

| Catalog | Event type | Partner resources (named) |
|---------|------------|---------------------------|
| **#1** | ``ORDER_STATUS_CHANGE`` | ``orders``, ``analytics_shop`` |
| **#2** | ``REVERSE_STATUS_UPDATE`` (legacy v1; replaced by #11 + #12) | ``returns``, ``orders``, ``analytics_shop`` |
| **#5** | ``PRODUCT_STATUS_CHANGE`` | ``products``, ``analytics_shop``, ``analytics_products_list`` |
| **#11** | ``CANCELLATION_STATUS_CHANGE`` | ``orders``, ``analytics_shop`` |
| **#12** | ``RETURN_STATUS_CHANGE`` | ``returns``, ``orders``, ``analytics_shop`` |
| **#27** | ``INVENTORY_STATUS_CHANGE`` | ``inventory``, ``products``, ``analytics_shop`` |
| **#39** | ``ACTIVITY_STATUS_CHANGE`` | ``promotion_activity`` (from payload hint), ``analytics_shop`` |
| **#67** | ``REFUND_SUCCESS`` | ``returns``, ``orders``, ``analytics_shop`` |
| **#68** | ``INVENTORY_CHANGED`` | ``inventory``, ``analytics_shop`` |

**Analytics scope:** material plans may list shop/list analytics resources for future
bronze tables, but the Shared Compute executor **defers** fetch for domains without
bronze persistence (``analytics``, ``products``, ``inventory``, ``promotion``) and logs
``targeted_fetch_bronze_deferred``. ``orders``, ``returns``, ``ctor`` (A-34), and
``live_hours`` (A-28) sync through ``targeted_fetch_sync`` into bronze today (#880);
the remaining resource_attrs above stay deferred.

**Forbidden on material path:** ``_CLIENT_SHOP_A_POLL_STEPS`` (all four domain polls),
``run_client_shop_a_poll_cycle``, unbounded ``sync_analytics`` A-31–A-39 fan-out. The hourly
reference-shop gap plan (orders, analytics_shop, ctor, live_hours) was retired with
``GET /v1/demo/analytics`` (fast track P61-D, owner D72.5); ``live_hours`` bronze is now
requested by no plan builder (DEBT P61-D). The executor (P61-D, owner-approved) resolves the
JOB shop's credential (``resolve_job_read_credential`` → ``resolve_read_credential_for_shop``,
exported here) and signs with that credential's merchant id; ``credential_belongs_to_job``
requires the job's shop, a read capability, a merchant id, and never the sandbox merchant.

## Extending the matrix

1. Add or confirm the webhook in ``services/tiktok/webhook_catalog.py`` (catalog id,
   ETL channel, ``MATERIAL_CATALOG_IDS`` when compute-enqueueing).
2. Add a row to ``_MATERIAL_FETCH_MATRIX`` in ``targeted_fetch_planner.py`` with the
   **minimal** Partner resource keys implicated by the event (reuse keys from
   ``_STATIC_RESOURCES`` or add a resolver like ``promotion_activity``).
3. Add unit tests in ``tests/unit/test_cdp_speed_targeted_fetch_planner.py`` for the
   new catalog id (non-empty bounded plan + negative vs full poll stack).
4. Update this table.

Do **not** wire A2 Batch governors (Postgres I/O budget, fleet defer) through this
planner — batch gap plans live under ``cdp_batch`` (A2).

## Dependencies

- ``juli_backend.services.tiktok.webhook_catalog`` — material classification + event lookup
- ``juli_backend.integrations.tiktok.constants`` — Partner API path constants
- ``juli_backend.services.etl`` — one-writer-owned bronze append facade
- ``juli_backend.services.scoring.pipeline`` (``decision_rules_scoring.py`` only, #714 /
  B-2) — the shared rules-scoring pipeline.
- ``juli_backend.services.action_cards.persist`` (``decision_rules_scoring.py`` only,
  #715 / B-3 wiring) — reuses ``persist_scoring_result`` to make continuous-trigger
  scoring candidates durable; no second persistence path.
- ``juli_backend.services.action_cards.emission_budget`` (``decision_rules_scoring.py``
  only, #716 / B-4 wiring) — reuses ``apply_emission_budget`` exactly as built to
  decide which persisted candidates surface; no forked cap/cooldown/novelty logic.
  ``shared_compute_orchestrator.py`` itself stays decoupled from ``services.scoring`` /
  ``services.action_cards`` (guarded by ``test_default_scoring_stage_is_wiring_only_stub``);
  only the adjacent ``decision_rules_scoring.py`` module carries these dependencies

## Must not

- Import or invoke ``cdp_batch`` governors or fleet defer knobs
- Import or invoke ``run_client_shop_a_poll_cycle``, ``run_client_shop_a_material_resource_fetch``,
  or ``_CLIENT_SHOP_A_POLL_STEPS`` on the material Shared Compute path
- Return the full client shop A poll quadruple for a single material event
- Expand material analytics to ``sync_analytics`` detail fan-out
