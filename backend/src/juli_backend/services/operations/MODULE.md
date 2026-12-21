# Module: operations

## Responsibility

Phase 2 operations pipeline backend services. P2-B5 owns workflow outcome
instrumentation after approved tool execution. W8-C (#1655) adds the read-only
post-hoc chain over that instrumentation.

## Public Interface

- `record_workflow_outcome(session, execution, …) -> WorkflowOutcomeRecordResult` —
  persist `workflow_outcome_metrics` envelope after terminal execution (idempotent)
- `load_workflow_outcome_metrics(session, shop_id, approval_id) -> dict` — internal
  validation read model (no production caller since the route was removed)
- `build_workflow_outcome_metrics(…)` — ADR-013 envelope builder
- `list_impact_readings_honest(session, tool_execution_id) -> list[ImpactReading]` —
  ADR-085 d.8 (#1338): the countable readings only
- `COUNTABLE_CONFIDENCES` / `EXCLUDED_CONFIDENCES` — the single declaration of
  the #1226/#1338 exclusion rule; every surface answering "what was the impact"
  reads these instead of re-declaring the tier list
- `load_outcome_chain(session, workflow_run_id, *, now=None) -> OutcomeChain` —
  the five-link post-hoc chain (#1655), in ONE database call
- `LinkReason` (`pending` | `unavailable` | `missing`), `EmptyLink`, `OutcomeChain`
  and the five link payload types
- `Link` — the union the chain's link slots hold: the five populated link
  types below, plus `EmptyLink`
- `RecommendationLink` / `ActionLink` / `StateChangeLink` / `ObservedOutcomeLink` /
  `IncrementalImpactLink` — the five links themselves, one per chain step
- `ActionExecution` / `StateChangeRecord` / `ObservedMetric` / `CountableReading` /
  `ExcludedReading` — the payload records the links above carry
- `RunNotFoundError` — raised when the workflow run id has no row, so a missing
  run is distinguishable from a run with an empty chain

### Outcome tracking

- `record_workflow_outcome` returns `WorkflowOutcomeRecordResult` — the envelope
  write's outcome, including whether the call was the idempotent no-op
- `TERMINAL_SUCCEEDED` / `TERMINAL_FAILED` — the two terminal execution statuses,
  declared once rather than spelled as literals at each call site
- `VALIDATED_WORKFLOW_IDS` — the workflow ids whose outcome envelope is trusted
- `is_validated_workflow_id(workflow_id) -> bool` — the membership test for the above
- `extract_workflow_id(payload) -> str` — pull the workflow id out of an execution payload
- `WORKFLOW_DISPLAY_NAMES` — seller-facing name per workflow id
- `WORKFLOW_OUTCOME_SUCCESS_CRITERIA` — what counts as success, per workflow id
- `OUTCOME_CADENCE_IDS` (`realtime` | `daily` | `weekly` | `monthly`) and
  `CADENCE_LABELS` — the measurement cadences and their seller-facing labels

### Quality metrics and business impact types

- `RecommendationQuality` / `ApprovalRate` / `ExecutionQuality` — the result type
  returned by the three metric functions above
- `BusinessImpactResult` — the `BusinessImpact | NoReadings` union `business_impact`
  returns, named so callers can annotate it without restating the union

### Production write authorizations (#1335)

- `ProductionWriteAuthorizationService` — issue, revoke and query the
  authorizations that gate a production write
- `main(argv) -> int` and `build_parser() -> ArgumentParser` — the operator CLI
  entry point and its argument parser
- `issue_authorization(args) -> int` / `revoke_authorization(args) -> int` — the
  two CLI subcommand handlers, both `async`
- `write_platform_backfill` (ADR-116 §6, migration 106) — operator command, owner
  connection, dry run unless `--apply`: copies `tiktok_product_id` into the new
  `platform_product_id` on `production_write_authorizations` / `production_write_audit`
  where it is NULL (a data step, so not a migration; reads fall back until it runs)

## API

- None. `GET /v1/workflow-outcomes/{approval_id}` was removed in ETL-D1 (D554);
  `load_workflow_outcome_metrics` has no HTTP caller and is exercised by tests only.
- No route exposes `load_outcome_chain`: it is an operator/query surface, and
  rendering is deliberately out of W8 (PRD #1652).

## API

- None. `GET /v1/workflow-outcomes/{approval_id}` was removed in ETL-D1 (D554);
  `load_workflow_outcome_metrics` has no HTTP caller and is exercised by tests only.

## Dependencies

- `models.models.ToolExecution` — terminal execution records (no execution module import)
- `repositories.repos.WorkflowOutcomeRecordsRepo`
- `services.impact.windows.post_window` — the ONLY declaration of ADR-077 d.2's
  window lengths; `outcome_chain` never re-declares T+7
- `services.agent.status` — `NON_TERMINAL_STATUSES` / `WorkflowRunStatus`, the
  vocabulary `outcome_chain` classifies against (it adds no member to it)

## Invariants

- Execution payload must include a validated six-workflow `workflow_id`
- One outcome record per `(shop_id, execution_id)`
- Realtime cadence reflects execution status; other cadences remain preliminary stubs
- A `suppressed` or `confounded` `ImpactReading` is never counted as an impact
  and never collapsed into the other or into zero — one rule
  (`COUNTABLE_CONFIDENCES`/`EXCLUDED_CONFIDENCES`), never a second copy
- `load_outcome_chain` issues exactly ONE statement; reason classification is
  pure Python over that single result set plus an injectable clock
- An empty link always carries a `LinkReason`, never a bare `null`, and the
  vocabulary has exactly three members
- `workflow_runs.action_card_id IS NULL` reads `unavailable` (honest legacy
  data), never `missing`, and is never backfilled

## Out of scope (this module)

- Live OLAP-derived cadence rollups (P2-B8+)
- Dashboard loader swap
- Workflow-specific executors (P2-B6+)
- Rendering or serving the outcome chain (no route, no response model — W8 defers it)

## Owners

- domain: backend
- code: backend/src/juli_backend/services/operations/

---

## Quality metrics (#1656)

W8-D / P10-4 adds `quality_metrics.py`: three of P10's four questions, each
read-only, each from its OWN source and over its OWN denominator. Kept in a
delimited section because W8-D and W8-E (#1657, business impact) land in
parallel.

### Public interface

- `recommendation_quality(session, shop_id, *, since=None, until=None) -> RecommendationQuality`
  — "was Juli right", over **recommendations with an observed outcome**
- `approval_rate(session, shop_id, *, since=None, until=None) -> ApprovalRate`
  — "did sellers agree", over **cards surfaced**
- `execution_quality(session, shop_id, *, since=None, until=None) -> ExecutionQuality`
  — "did Juli do the job", over **runs started**
- `NoData` — the explicit empty-denominator value returned by every result's
  `ratio`; a type of its own, so it never compares equal to `0`/`0.0`
- `StopReasonCount` — one entry of execution quality's `stop_reason`
  distribution; a `None` stop reason stays `None`
- `APPROVED_STATUSES` / `DISMISSED_STATUSES` / `PENDING_STATUSES` /
  `EXPIRY_STOP_REASON` — the seller-decision mapping, declared once
- `RECOMMENDATIONS_WITH_AN_OBSERVED_OUTCOME` / `CARDS_SURFACED` /
  `RUNS_STARTED` — the three denominators, named

### The seller-decision mapping (stated, not invented)

`action_cards.status` has exactly four values in the tree — `active`,
`approved`, `dismissed`, `executing` (`services/action_cards/persist.py::
IN_FLIGHT_STATUSES` plus the `active` candidate status it upserts):

| Bucket | Read from |
|---|---|
| `approved` (the numerator) | `status in {approved, executing}` |
| `dismissed` (explicit negative) | `status == dismissed` |
| `expired` | run-level `StopReason.CONFIRMATION_EXPIRED` on a run created from the card |
| `pending` | `status == active`, the residual |

**Known vocabulary gap.** There is no `rejected` and no `expired`
`action_cards.status`, and card-level expiry does not exist at all: the only
expiry signal in the tree is `StopReason.CONFIRMATION_EXPIRED` at RUN level.
So approval rate reads exactly ONE fact from `workflow_runs` — whether a run
created from this card carries that stop reason — and nothing else about the
run. Adding a card status is a five-place change owned by another lane, not a
metric's business.

### Invariants

- **No blended figure.** No function, field or return value combines two of
  the three; no two share a denominator. Enforced structurally over `__all__`
  by `tests/unit/test_agent_quality_metrics.py::TestNoBlendedFigure`, not by
  review alone.
- Every result carries its **numerator and denominator**; `ratio` is a
  convenience over them, never a replacement.
- An **empty denominator returns `NoData`**, never `0` or `0%`. Counts are
  summed in Python from row groups so a Postgres NULL-over-zero-rows can never
  be coerced into a `0`.
- **Expiry is never collapsed into a dismissal** — a seller who ran out of
  time did not disagree — and takes precedence over the card's own status,
  which still reads `approved` from the approval that created the run.
- `required_steps_completed` is read as **its own fact** (#1220), never
  derived from or folded into `stop_reason`; `NULL` is "not yet determined",
  counted as neither success nor failure and named as `undetermined`.
- Recommendation quality consumes **`load_outcome_chain`** — one call per
  candidate run, never a second client-side join across the four tables — and
  reuses the chain's own `excluded_readings` so `suppressed`/`confounded`
  readings are never observed outcomes (#1226, #1338), with no second copy of
  the rule.

### Out of scope

- Business impact — that is #1657 (W8-E), and blending it in is the exact
  hiding PRD #1652 refuses
- Trends, thresholds, alerting, SLOs, judgement, rendering, any HTTP route

---

## Business impact (#1657)

W8-E adds the FOURTH unconflated metric: how much of the observed change Juli
actually caused. Documented here by W8-D (#1656) because both slices land in
parallel and only one of them can own this file at a time — **the module file
itself lands with #1657**, so these lines describe a surface this branch does
not yet contain. It is never blended with the three metrics above: a fourth
question gets a fourth answer, not a fourth term in an average.

### Public interface

- `business_impact(session, workflow_run_id, *, now=None) -> BusinessImpact | NoReadings`
  — the fourth unconflated metric (#1657), computed from the chain in ONE call
- `BusinessImpact` / `MetricImpact` / `UnmeasuredReading` / `NoReadings` and
  `KIND_PRECEDENCE` — the measured answer per metric, and the distinct type
  that says nothing was measured

### Dependencies

- `services.impact.windows.POST_WINDOW_DAYS` — the ONLY declaration of
  ADR-077 d.2's window lengths; `business_impact` derives
  `final`-supersedes-`preliminary` from it

### Invariants

- `NoReadings` is a distinct TYPE, never a zero, a `None` or a sentence —
  "we measured nothing" and "we measured no change" cannot share a
  representation (#1226)
- A delta is never reported without its `n`, and never summed across metrics
  (`incremental` is on each metric's own scale)
- `preliminary` vs `final` is chosen explicitly per metric so
  `uq_impact_readings_execution_metric_kind` cannot double-count one execution
- A countable reading with a NULL `incremental` is its own outcome, never a
  zero delta
- `business_impact` declares no threshold — floors and minimums stay in
  `services/impact`

### Out of scope

- Producing, scheduling or backfilling an impact reading (#1339, an owner act)

## Status: LEGACY (fast track P53, D62, 2026-10-18)

Marker only — no behaviour changed, nothing moved or deleted (owner-approved audit cleanup,
`juli-audit/backend.md`). Three modules here are test-only: `outcome_chain.py`, `business_impact.py` and `quality_metrics.py` (W8 observability, ADR-077; live wiring was deferred and never landed). The rest of the package is live; `production_write_authorizations_*` is security-relevant and stays untouched.
