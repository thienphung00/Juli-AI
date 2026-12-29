# Module: execution

## Responsibility

Celery-backed dispatch for approved tool calls (P2-B4 / #305). HTTP handlers enqueue
work and return immediately; workers execute tools and persist queryable outcomes.

Reopened #305 adds dispatch infrastructure for P2-B6/B7 real executors: workflow routing,
sandbox write guard contract, idempotency key threading, and error taxonomy.

## Public Interface

- `enqueue_approved_tool(session, shop_id, approval_id, tool_name, payload, idempotency_key=None)` —
  persist queued record + dispatch Celery task
- `resolve_tool_name(workflow_key)` / `resolve_tool_name_for_workflow(workflow_key)` —
  map Action Card `workflow_key` → registered Celery `tool_name` (mirrors
  `services/tiktok/webhook_catalog.py` lookup shape)
- `get_task_dispatcher()` / `set_task_dispatcher()` — inject dispatcher in tests
- `get_workflow_outcome_recorder()` / `set_workflow_outcome_recorder()` — inject outcome
  recorder in tests (production adapter bound in `workers/dispatch_binding.py`)
- `run_tool(tool_name, payload)` — worker-side registry in `runner.py` (not for HTTP handlers)
- `register_tool(name, handler)` — extend tool catalog for P2-B6+ executors
- `load_sandbox_write_resources(session, app_key, app_secret)` — SANDBOX_VN write path for real tools
- Production write per shop (fast track P61-B, D71.2, `production_write.py`):
  `load_production_write_resources(session, shop_id, capability, app_key, app_secret)`
  builds the shop's own guarded write resources from the resolver's marker
  (`PRODUCTION_WRITE_CAPABILITY`, `is_production_capability`), re-checking marker ↔ shop ↔
  credential (`ProductionWriteBindingError`); `is_shop_production_write_enabled` reads the
  owner's production_write_shops row; `production_write_possible` = global flag AND that
  row; `record_listing_write_values` persists a live listing edit's before/after values in
  run_write_values through `diff_listing_write` / `listing_field_values` (`LISTING_FIELDS`,
  `LISTING_WRITE_TOOL_NAME`, `AFTER_SOURCE_READ_BACK`, `AFTER_SOURCE_INTENDED` — restated from
  the agent's `write_capture`, pinned equal by test, because importing `services/agent` here
  would close a dependency cycle)
- `PRODUCTION_WRITE_CAPABILITY` — the `capability` value of the resolver's production marker
- `is_production_capability` — whether a value is that marker
- `ProductionWriteBindingError` — marker, shop and credential do not name the same shop
- `CREATE_HERO_PRODUCT_TOOL` / `OPTIMIZE_PRODUCT_TOOL` — the listing tool names (`listing_handlers.py`)
- `resolve_write_capability` (`production_write_resolver.py`) now also requires the shop's
  production_write_shops row: without it the call takes the sandbox path exactly as with
  the flag off. Two more refusal names, raised by `listing_handlers.py` before the resolver
  so no authorization is spent: mutation_not_allowed_in_production (price update, product
  create — D13) and no_workflow_run
- `listing_handlers.py` (`CREATE_HERO_PRODUCT_TOOL`, `OPTIMIZE_PRODUCT_TOOL`): the outcome
  carries write_mode (simulated on the sandbox, live after every gate passed); the
  authorization is matched on the tool's own name, never the payload's mutation_kind
- `record_refused_attempt(...)` + `PreconditionName.STAGED_IMAGE_ON_SANDBOX` /
  `REVERT_OF_SIMULATED_RUN` (fast track P61-F): the audit row of a production write the
  agent run's resume leg refused before the resolver ran (authorization_id NULL, the named
  reason); the agent path's use of `resolve_write_capability` is
  `services/agent/composition.resolve_agent_write_leg`
- `refuse_reviewer_off_sandbox(session, shop_id)` (batch-1201, #174): inside a partner
  reviewer's request or marked task, raises `PreconditionFailure(reviewer_session)` for every
  shop but Juli's writable TikTok sandbox; `resolve_write_capability` calls it first (so the
  sample shop never falls back to the sandbox merchant) and the agent worker calls it before
  building a runner. No-op for a seller
- ETL-B15 (ADR-085 amendment 2026-12-24, D626): TikTok promotion, coupon, price and
  variation production writes. `write_kinds.py` is the vocabulary (the eleven tool names, which
  are the mutation kinds; `B15_KINDS`, `PRODUCT_LEVEL_KINDS`, `SHOP_LEVEL_KINDS`,
  `activity_type_refusal`, `coupon_refusal`). `tiktok_write_leg.open_write_leg` is the listing
  edit's production leg generalised: pre-resolver refusals (`mutation_shape_not_opened` always;
  `product_level_without_product`, an activity on another product and `no_workflow_run` when
  the write would go live), then `resolve_write_capability` with the tool's own name and the
  call's `target_id`, then `load_production_write_resources`; `TikTokWriteLeg.outcome` stamps
  `write_mode`. `promotion_handlers.py` registers `promotion.{create,update,delete}_activity`
  (product-level), `promotion.{create,update,deactivate}_shipping_discount` and
  `promotion.{create,update,deactivate}_coupon` (shop-level: no product, a target);
  `price_handlers.py` registers `product.update_price` (records each SKU's price before the
  write; `revert_of_run_id` restores the recorded price under a new authorization) and
  `product.set_variations` (product PUT; records the SKUs it replaces). Every opening write
  names its `closing` write in the outcome. `is_shop_production_write_enabled(...,
  mutation_kind=)` / `production_write_possible(..., mutation_kind=)`: a `production_write_shops`
  row decides (`enabled`); without one only the B15 kinds are on. `tool_routing.TIKTOK_STRATEGY_WRITES`
  / `resolve_tiktok_strategy_write` map the engine v3 W* strategies to kinds;
  `TIKTOK_RECOMMEND_ONLY_STRATEGIES` lists those with no write
- ETL-B15 verify fixes (F1-F4). `write_kinds.activity_body` is THE activity body (the shape
  check and the chain read the same object; `activity_body_refusal` refuses a call carrying
  more than one of `activity` / `activity_body` / `update_body`; `activity_refusal` = both
  checks). `variation_edit_refusal` (`VARIATION_EDIT_KEYS`, `VARIATION_SKU_KEYS`): a variation
  set carries only `skus`; its PUT is the current listing read back plus the SKU list, an
  existing SKU keeps its price and inventory, no SKU is dropped. `open_write_leg(...,
  before_resolve=, read_before=)`: the hook runs before the resolver with read-only resources
  on the shop's own credential (`production_write.load_production_read_resources`), so the
  price write reads every target SKU's before-price with nothing consumed
  (`before_value_unreadable` when any cannot be read; a revert refuses a SKU with no recorded
  price). Every pre-resolver refusal on a live shop is audited via `record_refused_attempt`
  (except `no_workflow_run`: the audit row's run is NOT NULL)
- ETL-B15 re-verify (2026-12-28). `worker._tool_payload` drops every payload `_execution_*` key
  before setting the record's (a payload cannot name a run). `ProductionWriteAuthorizationsRepo`:
  a no-target lookup matches only `target_id IS NULL` rows; `issue` takes a target of ASCII digits
  or `new` only. `write_kinds.tiktok_id_refusal` (ASCII digits, refused not normalised) guards
  every product, target, SKU and activity-line id before the resolver (`product_lines_refusal`,
  `price_update_refusal`). `KINDS_NOT_RELEASED_FOR_PRODUCTION` = {`product.set_variations`}:
  refused on a live shop with `kind_not_released` (audited, nothing consumed), sandbox works.
  `product.set_variations` is Partial Edit 202509 (`products.partial_edit`), body `skus` only,
  existing SKUs copied whole from the read (`PARTIAL_EDIT_SKU_FIELDS`; `READ_ONLY_SKU_FIELDS`
  not sent; anything else `variation_field_not_carried`). The before-read is skipped under the
  kill switch, and a shop with no production write credential is refused
  `no_production_credential` before the resolver
- ETL-B15 rulings 2026-12-28 (2) / Re-verify 2. One DB-only credential predicate for every kind
  before the resolver (`core.security.find_write_credential_for_shop`: the same eligibility as
  `resolve_write_credential_for_shop`, no `_lazy_refresh`, no network): none ⇒
  `no_production_credential`, audited. A variation set refuses a SKU with a non-empty
  `combined_skus` or `global_listing_policy` (`SYNC_SKU_FIELDS`; `bundle_not_released`, the
  sandbox path too); `status_info` is left out. Read prices are `sale_price` only (no
  `tax_exclusive_price` fallback). The SKU ids sent equal the read's exactly (`sku_set_changed`
  for a missing, new, unknown or duplicate id; no new-SKU path in B15); only `sales_attributes`
  change. `kind_not_released` is checked again after the resolver (a flag flip between the two).
  Every B15 write path builder takes ASCII-digit ids only (`constants._strict_tiktok_id`)
- ETL-B15 Re-verify 3 (R3-3). A SKU's `sales_attributes` sent in a variation set must be a
  non-empty list with the read's item count, each item an object carrying, non-blank, the id and
  value fields the read's items show (`id`, `name`, `value_id`, `value_name`; at least `name` and
  `value_name`), else `mutation_shape_not_opened`: an attribute cannot be blanked
  (`price_handlers._checked_attributes`).
- `build_sandbox_write_resources(config)` — lower-level guard entry when config is already resolved
- `is_noop_tool(tool_name)` — smoke-test tools that skip TikTok write guards
- `screen_and_reencode_image(image_bytes, filename)` — `file_screening.py`'s
  seller-image screen and re-encode, called by the agent's
  `upload_product_image` WRITE handler before any vendor upload. Documented
  here by #1704, which was the first change to touch that handler's module
  since the module-boundary gate stopped being vacuous (#1859) and so the
  first to surface a cross-module import that was already there
- `POST /v1/executions` — enqueue approved tool (202); optional `idempotency_key`
- `GET /v1/executions/{id}` — query status, outcome, `error`, `error_category`
- Celery task `juli_backend.execute_approved_tool`
- `ExecutionErrorCategory` — the coarse failure taxonomy persisted on
  `ToolExecution.error_category` and enumerated under "Error taxonomy" below.
  Recorded here as public because it is imported across a module boundary and
  always has been: the agent runner names it when it translates a guard
  rejection into a tool-result error envelope
  (`services/agent/runner/core.py`). It was reachable but undeclared, so the
  import read as a reach past this module's stated surface rather than as the
  ordinary use of a vocabulary type it is (#1706).

## Workflow → tool routing

Authoritative map: `services/execution/tool_routing.py` (`WORKFLOW_TOOL_CATALOG`).
Keys align with `WORKFLOW_COPY_TEMPLATE_KEYS` in `services/scoring/copy_layer.py`.

| workflow_key | tool_name (P2-B6/B7 registers handler) |
|---|---|
| `create_hero_product_1` | `listing.create_hero_product` |
| `optimize_product_2` | `listing.optimize_product` |
| `replenish_inventory_3` | `inventory.replenish` |
| `clear_excess_4` | `inventory.clear_excess` |
| `process_order_5` | `fulfillment.process_order` |
| `create_activity_7a` | `promotion.create_activity` |
| `update_activity_7c` | `promotion.update_activity` |
| `delete_activity_7b` | `promotion.delete_activity` |
| `prevent_cancellation_8a` | `returns.prevent_cancellation` |
| `prevent_return_8b` | `returns.prevent_return` |
| `prevent_refund_8c` | `returns.prevent_refund` |

`noop.ping` remains registered for smoke tests and is not routed from a workflow key.

## Sandbox write guard contract (P2-B6 / P2-B7)

Real (non-noop) tool handlers **must** call TikTok write endpoints only through guarded
sandbox resources from #301 — never instantiate `TikTokClient` directly.

```python
from juli_backend.services.execution.sandbox_guard import (
    is_noop_tool,
    load_sandbox_write_resources,
)

async def my_write_tool(payload: dict) -> dict:
    if is_noop_tool("listing.create_hero_product"):
        ...
    resources = await load_sandbox_write_resources(
        session,
        app_key=settings.tiktok_app_key,
        app_secret=settings.tiktok_app_secret,
    )
    # e.g. resources.products.create_product(...)
    idempotency_key = payload.get("idempotency_key")  # threaded by worker when set
```

`load_sandbox_write_resources` resolves the `sandbox_write` credential (by capability, P61-G; nothing configured) via
`resolve_sandbox_write_credential` and builds resources through `SandboxWriteClientFactory`
(`integrations/tiktok/factories.py`), which applies `SandboxOnlyWriteGuard` before signing.

## Idempotency

When `POST /v1/executions` includes `idempotency_key`, it is persisted on `ToolExecution`
and merged into the Celery worker payload as `payload["idempotency_key"]` before
`run_tool`. P2-B7 approve/reject handlers pass this through to TikTok write endpoints
that support `idempotency_key`.

## Error taxonomy

`ToolExecution.error_category` (coarse enum on `ExecutionErrorCategory`):

| category | meaning | examples |
|---|---|---|
| `validation` | terminal — bad input or guard rejection | `ValueError`, `TransportGuardError` |
| `tiktok_api` | terminal TikTok business error | most `TikTokAPIError` |
| `transient` | retryable | `RateLimitError`, `TikTokSystemError` |
| `unknown` | unclassified | other exceptions |

`error_message` remains human-readable detail for Outcome Tracking (#306).

## Dependencies

- `workers/celery_app` — Celery broker configuration
- `repositories.repos.ToolExecutionsRepo` — Postgres persistence
- `integrations/tiktok/factories` — sandbox/production capability-separated clients (#301)
- `core/security/credential_resolver` — `resolve_sandbox_write_credential`
- `services/reviewer` — `reviewer_work_allowed` (the reviewer's pin facts)

## Invariants

- HTTP route handlers must never call `run_tool` directly
- Write tools must route through sandbox capability guards (#301) — see contract above
- Execution status is shop-scoped — no cross-tenant reads
- Registry (`register_tool` / `run_tool`) lives in `runner.py`; `worker.py` orchestrates DB + outcome

## Listing executors (P2-B6 / #379)

Registered async tools in `listing_handlers.py`:

- `listing.create_hero_product` — Create Hero Product chain via sandbox write resources
- `listing.optimize_product` — Optimize Product chain (get → edit → update price)

Handlers load credentials through `load_sandbox_write_resources` and orchestrate calls in
`listing.py`. Multipart image/file upload uses `ProductsResource.upload_product_image` /
`upload_product_file` (contract-collection.md §B-2 / B-2a URI shapes).

## Leakage executors — inventory + promotion (P2-B7 / #380 sub-PR 1)

Registered async tools in `leakage_handlers.py`:

- `inventory.replenish` — Inventory Search → Update Inventory (workflow 3, FBS)
- `inventory.clear_excess` — Clearance chain: search → price update → promotion → zero stock
- `promotion.create_activity` — Create Activity → Update Activity Product (7a)
- `promotion.update_activity` — Update Activity metadata/products (7c)
- `promotion.delete_activity` — Get Activity → Deactivate (7b)

ETL-B15 moved the three promotion tools to `promotion_handlers.py` (production writes behind
ADR-085; the live deactivate skips the Get Activity read, which is not on the production list).

Chain logic lives in `inventory_leakage.py` and `promotion_leakage.py`. Returns workflows
(8a/8b/8c) and `replenish_inventory_3b` (FBT) are deferred to follow-up work — see
`docs/handoffs/scope-alignment-issue-380.md`.

## Out of scope (this module)

- Returns leakage executors (P2-B7 sub-PR 2)
- Redis action-card persistence
- Outcome tracking metrics (P2-B5) — see `services/operations/outcome_tracking.py`

## Owners

- domain: backend
- code: backend/src/juli_backend/services/execution/
