# backend/src/juli_backend/services/action_cards

## Purpose

Manual-refresh pipeline persistence for **Decision** rows (Action Cards per
`CONTEXT.md` and ADR-021). Poll (optional) → scoring → Postgres upsert.
`persist_scoring_result` is also the durability boundary for **continuous**
scoring candidates on compute (#715, B-3) — idempotent, status-preserving,
and freshness-stamped so it is safe for a webhook-driven or hourly-reconcile
scoring stage to call repeatedly for the same shop without corrupting
in-flight card state. (Wiring a continuous compute trigger's scoring stage
— e.g. `cdp_speed.decision_rules_scoring_stage` — onto this function is not
owned by this module; see `services/cdp_speed/MODULE.md`.)

`emission_budget.apply_emission_budget` (#716, B-4) is a second, independent
durability boundary: it throttles which persisted candidates *surface* into
the Demo active set (D24.17: 5 new a day / 25 a week / 30 open, 7-day
validity, cooldown), on its own cadence,
separate from `persist_scoring_result`'s recomputation cadence. Wiring
`apply_emission_budget` onto a scheduled trigger is **not** done by this
slice — see "Out of scope".

## Public API

- `run_action_card_refresh(session, shop_id, *, poll=True)` → `list[ActionCard]`
- `persist_scoring_result(session, shop_id, result, *, emission_config=None)` → `list[ActionCard]`
  — thin wrapper over `emit_scoring_cards`, kept as the historic shape for both
  production callers. The list holds every card the run resolved to: rows it wrote
  and rows it deliberately left standing.
- `emit_scoring_cards(session, shop_id, result, *, emission_config=None)` →
  `ScoringEmissionReport` (#1703, ADR-087 d.1/d.3/d.6) — the same path, with the
  per-recommendation decision record: `decisions`, `emitted`, `cards`, `suppressed`
- `CardEmission` / `ScoringEmissionReport` (from `persist`) — one decision per ranked
  recommendation (`workflow_key`, `subject_type`, `subject_id`, `card`, revision,
  `suppressed_reason`, supersedes_card_id) and the run's collection of them
- `SUPPRESSED_REASON_BASIS_UNCHANGED` / `SUPPRESSED_REASON_ACTIVE_CARD_EXISTS` /
  `REVISION_SUPPRESSED_REASONS` (from `persist`) — the **emission** suppression
  vocabulary. Disjoint from `emission_budget.SUPPRESSED_REASONS` and never written
  to `ActionCard.suppressed_reason` (see "Subject-scoped emission" below)
- `resolve_card_subject(session, shop_id, workflow_key)` → `CardSubject` (from
  `subjects`, #1703) — what a card about to be emitted is *about*; `UNSCOPED_SUBJECT`
  when the producer has no evidence naming an entity
- `card_subject_is_bindable(card)` → bool (from `subjects`) — the predicate the approve
  path applies, shared so a read surface cannot disagree with the write surface
- `BINDABLE_SUBJECT_TYPES` / `SUBJECT_TYPE_PRODUCT` / `SUBJECT_TYPE_UNSCOPED` /
  `UNSCOPED_SUBJECT` (from `subjects`)
- `compute_card_basis(...)`, `stored_basis(card)`, `basis_unchanged(previous, current)`,
  `BASIS_METADATA_KEY` and `BasisField` (from `basis`, #1703, ADR-087 d.6) — the
  per-field basis fingerprint and the per-workflow-key materiality catalog
- `IN_FLIGHT_STATUSES` — `frozenset[str]` (`approved`, `dismissed`, `executing`)
  — statuses `persist_scoring_result` will not overwrite on re-scoring (#715).
  **Unchanged by #716** (see "Collision 2" below) — the hard rule for B-4 was
  to resolve the dismiss-cooldown deadlock without narrowing this frozenset.
- `persist_legacy_recommendations(session, shop_id)` → `None` — sole write owner
  for retained `recommendations` rows (legacy GET /v1/recommendations refresh path)
- `maybe_poll_tiktok_data(session, shop_id)` — polls **that shop's own** TikTok data when
  `TIKTOK_APP_*` / `REDIS_URL` are set. Resolves through `resolve_read_credential_for_shop`
  (#1365) and lets `NoReadCredentialForShop` **propagate** — a shop with no read credential
  raises rather than skipping silently (#1995, ADR-103 d.11). The only remaining skip is an
  unconfigured deployment (missing TikTok/Redis env), which is a deployment state rather
  than a claim about the shop's data
- `enqueue_action_card_refresh(session, *, shop_id)` → Celery task id
- `emission_budget.apply_emission_budget(session, shop_id, *, now=None, config=None)`
  → `EmissionBudgetOutcome` (#716, B-4; D24.17) — expires surfaced cards past 7
  days, keeps the rest (sticky `surfaced_at`), surfaces new drafts under the
  D24.17 limits split into fixed daily executor slots (D24.21 (4)); writes
  only `surfaced_at` / `suppressed_reason` / the `expired` status, never
  candidate content. See "D24.17 card limits" below.
- `emission_budget.EmissionBudgetOutcome` — `surfaced` (the open set after the
  run), `newly_surfaced`, `expired`, `suppressed: dict[str, list[ActionCard]]`
- `emission_budget.SUPPRESSED_REASON_DAILY_CAP` (`daily_cap`) /
  `_WEEKLY_CAP` (= `_WEEKLY_NOVELTY_CAP`, `weekly_novelty_cap`) /
  `_ACTIVE_CAP` (`active_cap`, the open limit) / `_COOLDOWN` — the
  `ActionCard.suppressed_reason` values
- `emission_budget.SUPPRESSED_REASON_GROUP_CONTROL` (`group_control`, fast track P30,
  D34 / D39.3) — the draft is its group's delayed control, held until launch + 14 days;
  only while the shop's grouping is on (team tunable `card_groups`, unset = the quota mode)
- `card_groups.apply_groups(session, shop_id, drafts, *, now)` → `GroupPass` (eligible
  drafts in order, held controls, launched groups); `card_groups.measure_due_groups(...)`
  (day-14 verdicts: median CUPED-adjusted change treated − control, 90 % bootstrap
  interval, a permutation test below 5 controls, D31.7 wording, "Sơ bộ" / "Chưa đủ cơ sở"
  / "Đang đo" when the group's simulated false-alarm rate is above 15 % (T3.1; re-gated
  weekly to day 56 with the control's untouched post-launch pairs) -- D41.3, P31,
  pure maths in `group_stats.py`); `card_groups.group_views(...)` (Ops);
  `card_groups.seller_sentences(...)` (Quyết định "Kết quả nhóm"); pure
  `assign_arms(products, seed)`, `compare(...)`, `build_verdict(...)`,
  `seller_sentence(...)`, `card_group_key(card)`, `payload_group_key(payload)`,
  `control_count(n)`, `new_seed()`, `GroupKey`; tables `card_groups` /
  `card_group_members` (migration 089). Called by `apply_emission_budget` only when on
  (off: `measure_due_groups(..., only_ops=True)` still measures groups made in Ops)
- Ops groups and design numbers (fast track P36, D45, **Ops only**):
  `card_groups.create_ops_group(session, shop_id, *, lever, metric, channel, product_ids,
  reason, guard, created_by, now, stratify=False)` (lever `pack_option` "Quy cách mới" etc.;
  no card, nothing written to TikTok; `stratify` = D45.8 draw within high / low 30-day order
  strata via pure `order_strata(...)` / `assign_arms_stratified(...)`),
  `set_group_reason(...)` (one-line "lý do chọn thử nghiệm"), `GroupDesign`
  (`card_groups.design`, migration 092: source / reason / guard / created_by / strata),
  `guard_check(...)` (product-card CTR falls > `group_guard_ctr_drop` 15 %), `metric_specs`,
  `metric_summary`, `plan_view` (drift floor + traffic needed). Every verdict carries
  `metrics` (all-channel AOV, items per order) and, with a guard, `guard`; a card group's
  primary verdict keeps the P31 rule (seller sentence unchanged) and adds `ops_rule` (the
  D45.6 reading). Pure `group_stats.adjust_changes(units, *, two_window_min)` (P31 fitted θ, D47.1,
  below 15 products, two pre-period windows from 15; `None` = P31) and
  `group_design.drift_floor(...)` / `traffic_needed(...)`. Tunables `group_two_window_min`,
  `group_guard_ctr_drop`, `group_drift_sigma` in `DiagTunables`. Routes
  `POST /v1/ops/shops/{id}/groups`, `PATCH /v1/ops/shops/{id}/groups/{group_id}` (audited)
- EB-shrunk group lift (fast track P45, D52, **Ops only**): every verdict comparison
  stores `eb` (`card_groups.eb_block` → pure `group_stats.log_lift_of` / `shrink_lift`:
  `w·y + (1 − w)·μ`, `w = τ² / (τ² + se²)`, 90 % interval) with the default prior
  N(0, `group_eb_prior_sd`²) -- the measuring pipeline runs in the shop's scope. The Ops
  groups route re-shrinks with a pooled prior per lever × metric × channel:
  `card_groups.lift_draws(session)` (inside `ops_role` only; Postgres reads
  `public.ops_group_lift_draws()`, migration 093, SECURITY DEFINER, EXECUTE to `juli_ops`
  only, comparisons without product rows; since migration 107 only shops holding an open
  `pooled_training` grant, D76 / D11) → pure `apply_pooled_eb(views, draws, *, pooled,
  min_groups, default_sd, used_cells=None)`. `pooled=False` (the viewed shop has no
  `pooled_training` grant, `services.consent.has_consent`) ignores the draws: prior `own`
  (`own_data_prior`, the default's numbers), Ops shows "chỉ dữ liệu của shop này" --
  neither borrow nor lend (D11, confirmed by owner D17 2026-10-27). D14
  (`services.consent.pooling`): per comparison, leave-one-out, the first cell with ≥ 5
  contributing shops and none over 50 % of its measured comparisons -- `lever_type`
  (lever × metric × channel), else `metric_channel` (every lever) -- then
  `group_stats.estimate_prior` (a shop's groups combined by inverse variance,
  DerSimonian–Laird from `group_eb_min_groups` (3) shops); else the default. The prior
  JSON names its `cell`. D15: the route logs `pooled_contributor_set` (shop ids, SHA-256
  of the sorted list, per-cell counts; query-time, nothing stored). Only aggregates
  (μ, τ, n) reach the response. Label, strength, `seller_sentence(s)` never read `eb`
- Fleet calibration (D30.3) in the card plan: `calibration_stats(session, shop_id)` →
  `lever_flows.measurement.fleet_calibration_stats(session, applied_shop_id=shop_id)`
  (consenting shops via `ops_fleet_calibration_draws()`, migration 107, in `ops_role`;
  a shop without `pooled_training` gets none, D11 / D17; D14 per lever, else all levers
  under key `"*"` -- `prediction.fleet_stats_for`). The
  plan persists cards, so each pooled computation writes a `pooled_contributor_sets` row
  (D15, `ops_only`)
- Money metrics net of cancelled / refunded orders (fast track P47, D55.1, **Ops only**):
  `group_net` -- TikTok's GMV includes orders later cancelled / refunded. `order_coverage(
  session, shop_id, first, last)` (shop's `silver.orders` span days −42 … 13) →
  `load_order_days(...)` (`silver.orders` + `order_items` + `silver.returns`; pure
  `order_days(lines, refunds)`, `refund_counts(...)`) → pure `net_rows(rows, days)` (each
  analytics day's `sku_orders` / `items_sold` / `gmv` × (1 − that day's cancel / refund
  share)). `measure_due_groups` reads all-channel AOV / items per order on net rows
  (`metrics.*`, an Ops group's primary, replay, EB, guard text) with the TikTok-GMV reading
  under `gross`; a card group's primary stays gross (seller sentence) and adds `net`;
  `verdict.basis` = `{money: net|gross, text}`; `metric_summary(..., basis=)` labels "AOV
  (đã trừ huỷ/hoàn)" / "AOV (gồm đơn huỷ/hoàn, theo TikTok)". `plan_view` adds
  `revenue_basis` and `have_before.*.gmv_net` / `orders_net`. No migration
- `emission_budget.EXPIRED_STATUS`, `CAMPAIGN_PLAN_WORKFLOW_KEYS` (outside the
  limits; hook), `CONTENT_WORKFLOW_KEYS` (daily content slot; hook),
  `executor_slot(card)`, `daily_slot(card)`, `daily_slot_pick(...)`,
  `expired_card_returns(...)`
- `core.config.decision_emission_config()` / `DecisionEmissionConfig` —
  tunables consumed by `persist_scoring_result` (cooldown / expiry return),
  `emit_optimize_product_cards` (min stay) and `apply_emission_budget`
- `plan_optimize_product_cards(session, shop_id, *, now)` → `OptimizeProductPlan | None`
  (from `optimize_product_cards`, fasttrack P7-B, ADR-106, D21/D22) — reads the shop's
  daily product/SKU analytics and `products`, scores the whole catalog, keeps the top
  30 proposals per executor type (D24.17; Juli / Seller Center since D24.21 (4)) ranked by recoverable GMV per day × the shop's history weight
  for the lever (D24.6, `lever_history`); `None` when the shop has no product
  analytics (the rule pipeline's card then stands)
- `emit_optimize_product_cards(session, shop_id, plan, *, computed_at, emission_config)`
  → `list[CardEmission]` — one product-scoped `optimize_product_2` card per proposal
  through the ADR-087 ladder, payload `diagnosis` + `evidence`; called by
  `emit_scoring_cards`, which then skips the rule pipeline's `optimize_product_2`
- `withdraw_unranked_cards(session, shop_id, *, keep_subject_ids, now, op_plan,
  min_stay_days)` → `list[ActionCard]` — unranked drafts (and legacy rule cards) of
  this workflow move to `WITHDRAWN_STATUS` (`"withdrawn"`); a surfaced ADR-106 card
  stays at least 3 days (D24.17), withdrawn earlier only when `invalid_reason` says so
  (edited outside Juli, not on sale, out of stock, metric at target); after 3 days an
  unranked one is withdrawn
- `load_product_days(session, shop_id, first, last)`, `latest_product_analytics_day(...)`,
  `build_card_payload(...)`, `is_adr106_card(card)`, `OPTIMIZE_PRODUCT_WORKFLOW_KEY` —
  the pieces of the above, public for tests and the read side
- `OptimizeProductPlan` / `WITHDRAWN_STATUS` — the plan one scoring run reads once per
  shop, and the status of a withdrawn draft
- `is_quick_card(card)` — fast track P17 (D26): whether a card came from the quick
  scan (`diagnosis.quick_scan`)
- `quick_card_evidence(session, shop_id)` — the TikTok codes open quick cards carry,
  fed to the full diagnosis as evidence
- `WITHDRAW_QUICK_NOT_CONFIRMED` / `WITHDRAW_QUICK_SUPERSEDED` — why a quick card left
  when the full run did not keep its lever
- `hash_basis_field(name, value)` / `product_basis_fields(session, shop_id, *,
  workflow_key, subject)` (from `basis`) — the basis fingerprint pieces for a producer
  with its own catalog
- `refresh_cooldown.get_refresh_cooldown_gate()` / `RefreshCooldownGate` (#899,
  ADR-061 §2b) — per-shop cooldown gate on `POST /v1/action-cards/refresh`;
  see "Per-shop refresh cooldown" below
- `GroupError` (from `card_groups`) — the error the Ops card-group routes turn into a
  4xx; re-exported at the package root (fast track P53, D62)
- `open_cell_counts(session, shop_id)` → `dict[str, int]` (from `emission_budget`,
  lazy) — the shop's open card cells for the Ops view; package root since P53 (D62)
- `rescore_shop_cards(session, shop_id, *, now)` (from `optimize_product_cards`, lazy)
  — the body of the `rescore_shop_cards` worker task; package root since P53 (D62),
  resolved on first access so importing the package does not pull `services.optimize_product`

### Card journey log (fast track P60-1a)

`emit_scoring_cards` (and the quick scan) end with
`card_events.record_emissions` -- a `proposed` row per written card (and
`superseded` on its predecessor); `apply_emission_budget` ends with
`card_events.record_budget_outcome` -- `shown` for newly surfaced cards and
`expired` for cards past validity. Same transaction, never raises (see
`services/card_events/MODULE.md`).

### Optimize-product window read (fast track P62-B, D72.3)

`optimize_product_cards.load_product_days` reads product-grain rows with only the columns it
uses (`_PRODUCT_DAY_COLUMNS`, breakdown JSON included) and lets Postgres sum SKU-grain rows per
(product, day, window) -- one row per product-day instead of one per SKU-day. Semantics are
unchanged (same daily check, same fallbacks).

## HTTP (via `api/routes/action_cards.py`)

- `POST /v1/action-cards/refresh` — 202 Accepted, enqueues Celery task; 429
  Too Many Requests (with `Retry-After`) when the shop is inside its refresh
  cooldown (#899)
- `GET /v1/action-cards` — persisted active cards only (no regeneration)

## Dependencies

- `juli_backend.services.scoring.pipeline` — `run_daily_scoring_for_shop` (unchanged)
- `juli_backend.repositories.repos.ActionCardsRepo` — idempotent `(shop_id, workflow_key)` upsert
- `juli_backend.workers.services.polling` — optional client shop A poll before scoring
- Celery enqueue via injectable `RefreshDispatcher` — production adapter in
  `juli_backend.workers.dispatch_binding` (bound at API/worker startup; #554)
- `refresh_cooldown` — Redis app cache DB /0 (ADR-041) for the per-shop cooldown
  key only; production adapter bound at API startup via
  `bind_action_card_refresh_cooldown_gate()` (`api/main.py` lifespan). Reuses
  the `services.analytics_kpi_cache` process-lifetime `redis.asyncio` client
  (#927) rather than opening a second connection — see "Per-shop refresh
  cooldown" below

## Key behaviors

- Identity is `(shop_id, workflow_key, subject_type, subject_id)` since #1701/#1703
  (ADR-087 d.1/d.2): a full unique over the chain including revision, plus a
  **partial** unique on the same tuple minus revision `WHERE status = 'active'`.
  The single-key uq_action_cards_shop_workflow is gone. Re-refresh no longer
  updates a live card in place — see "Subject-scoped emission" below
- Sole write owner for `action_cards` and retained legacy `recommendations` tables
- Card persistence itself has no Redis; Postgres is the sole store for
  `ActionCard` rows (ADR-021) — the `refresh_cooldown` module below is a
  separate, narrowly-scoped Redis key that never touches card content
- HTTP handlers never run scoring inline — same pattern as `execution/dispatch.py`
- `DAILY_SCORING_CRON_UTC` remains unused (manual refresh only)
- Analytics-backed CTR (#428) ranks mid/large Ads workflows (`create_activity_7a`,
  `update_activity_7c`) through unchanged `run_action_card_refresh` →
  `persist_scoring_result`; ROAS/CAC cards appear only when spend ETL supplies denominators
- List API freshness: `metadata.computed_at` (scoring run) and `updated_at` (row bump);
  `recommendation.computed_at` duplicates the same timestamp — no separate envelope field (#429)
- **Freshness column (#715, B-3, ADR-038):** `ActionCard.computed_at` (nullable
  `DateTime(timezone=True)`, migration `026_action_cards_computed_at`) carries the
  scoring run's `ScoringSignals.computed_at` on a real, queryable column — the
  same "when did this compute run finish" semantics as `GoldKpiEnvelope.computed_at`
  / `AnalyticsKpiEnvelope.computed_at` — in addition to the pre-existing
  `metadata.computed_at` / `recommendation.computed_at` JSON copies (kept for
  backward-compatible reads; #429). The dedicated "promotion"/`surfaced_at`
  timestamp landed in #716 (B-4) — see "Decision emission/surfacing budget"
  below; it is written only by `emission_budget.apply_emission_budget`, never
  by `persist_scoring_result`.
- **Idempotent emission + status-preservation (#715 B-3, re-keyed by #1703):**
  `emit_scoring_cards` looks up the newest revision for
  `(shop_id, workflow_key, subject_type, subject_id)` before writing anything.
  A card in `IN_FLIGHT_STATUSES` (`approved` / `dismissed` / `executing`) is
  still left completely untouched — no status, content, or computed_at
  change — and is still included in the returned list so callers see the full
  candidate set for the run. `ActionCardsRepo.upsert` is **no longer used on
  this path**: its natural key is `(shop_id, workflow_key)` alone, which with
  chained revisions matches several rows and would update an arbitrary one.
- **Negative-path / atomicity:** `persist_scoring_result` performs no `commit`
  itself (same as before) — a caller wrapping the call in a transaction that
  rolls back on failure (e.g. the Shared Compute Orchestrator's isolated
  scoring failure domain, #713) leaves previously-committed cards exactly as
  they were; a failure partway through one run's recommendation loop leaves no
  partial row from that run visible after rollback.

## Subject-scoped emission, revisions and named suppression (#1703, ADR-087)

`emit_scoring_cards` resolves what each card is **about**, keys the row on that
subject, and then either writes a row or suppresses with a named reason.

**Subject resolution (`subjects.py`).** The scoring pipeline computes shop-level
KPI aggregates and WorkflowRecommendation carries no entity reference, so
"which subject?" has no automatic answer. optimize_product_2 resolves a
**product** — the shop's top-revenue listing, revenue descending with
tiktok_product_id ascending as tiebreak, the ordering ADR-082 decision 2
defined and ADR-087 decision 1 *relocates* from approval time to generation
time. Every other key emits unscoped, because the orders /
inventory_items / campaigns / returns rows their subjects would point at
are empty on every shop (ADR-087's own Consequences: *"Only
optimize_product_2 is provable today"*), and `create_*` keys act on something
that does not exist yet (decision 4). A subject is **never invented to satisfy a
downstream guard** — a shop with no products gets an unscoped card and an honest
refusal from approve, not a run pointed at an arbitrary listing.

unscoped is therefore a live emission value, not only #1701's backfill marker,
and it is not approvable. `approval._BINDABLE_SUBJECT_TYPES` is unchanged;
widening it is #1704's seam.

**Basis (`basis.py`).** ADR-087 decision 6 gates a revision on the subject's
basis having moved, with materiality defined *per workflow key*. A hash can only
say same/different, so materiality lives in what gets hashed: KPI signals enter
the fingerprint as their **severity bucket** (a metric that drifts without
changing what Juli would say has not changed the basis), and
optimize_product_2's stock enters as the boolean in_stock (ADR-087's
"crossing zero", not the level) while its price enters raw (this workflow writes
the price; any move is news). computed_at, priority and generated copy are
deliberately **outside** the basis — folding any of them in would make
`basis_unchanged` unreachable. The fingerprint is stored in
`metadata_json["basis"]`; no column and no migration.

**The decision ladder**, per recommendation:

1. no row for this subject yet → emit revision = 1;
2. basis unchanged vs. the newest revision → suppress `basis_unchanged`;
3. basis changed but a card is still **standing** → suppress
   active_card_exists. Standing = a *surfaced* `active` row, an
   `approved`/`executing` row, or a `dismissed` row inside its cooldown. A row
   with executed_at set never stands — that is the revision a successor
   follows;
4. basis changed and the newest row is an unsurfaced **draft** → recomputed in
   place (#716's Collision 1 contract, unchanged: a budget-suppressed candidate
   keeps its copy current while it waits for a slot; rewriting a draft destroys
   nothing the seller was shown);
5. otherwise → a chained successor at revision + 1 with supersedes_card_id
   set and a payload built from the current run alone (ADR-087 decision 3: the
   predecessor is reached by reference, never copied).

**Two vocabularies, two carriers.** The emission reasons above live on the
returned `ScoringEmissionReport` and in the action_card_emission_suppressed
log line. They are never written to `ActionCard.suppressed_reason`, which is the
emission *budget*'s (`active_cap` / `cooldown` / `weekly_novelty_cap`). That
separation is what makes "distinguishable" structural rather than a naming
convention.

**#1701 coexistence bridge.** Every deployed row carries
`subject_type='unscoped'`. On the first subject-scoped emission for a workflow,
a *standing* unscoped candidate is completed in place — subject stamped, content
refreshed — rather than having a second live card inserted beside it. An
unscoped row the seller already actioned is left alone: back-filling a subject
onto an approved or dismissed card would falsify the record.

**Collision 2 narrowed.** #716 reset a dismissed card in place once its 7-day
cooldown elapsed, on the clock alone. Under ADR-087 decision 6 the clock is a
secondary cap on churn and the basis is the trigger, so an unchanged card is not
re-offered when its cooldown expires, and a changed one returns as a chained
successor instead of a reset that erases the dismiss. #716's actual requirement
— that the cooldown clock can finish — is unchanged.

**D24.21 (3) replaces that for dismissed cards** (owner, 2026-10-10): a card the
seller rejected / declined / reverted returns as a chained successor 7 days after
that action whether or not its basis moved — the same strict 7-day rule as the
Optimize Product and content cards (whose seller-reason cooldown no longer lifts
early on a > 20 % data change, D24.21 (1)). Inside the 7 days it stays dismissed.

## D24.17 card limits (fasttrack P14-A, owner 2026-10-10) — supersedes the #716 caps below

One limit for every shop: at most 5 cards surfaced for the first time per shop day,
25 per shop week (Vietnam time, weeks from Monday), 30 open. Campaign-plan cards
(`CAMPAIGN_PLAN_WORKFLOW_KEYS`) are outside the limits and the validity clock.

- **Sticky**: `surfaced_at` is set once, when a card is first surfaced, and never
  rewritten while it stays open (it used to be re-stamped on every run).
- **Validity**: 7 days after `surfaced_at` the budget sets `status = "expired"`
  (`metadata_json.expired_at` stamped). The same action on the same subject returns
  as a new revision 7 days after expiry (`persist` → `expired_cooldown` revision
  suppression until then; Optimize Product checks the lever, so a different action on
  the product may come at once).
- **Minimum stay**: the producer (`withdraw_unranked_cards`) keeps a surfaced card at
  least 3 days unless it is no longer valid.
- **Re-scored in place**: an open Optimize Product card whose diagnosis is unchanged
  gets its numbers, rank and `computed_at` rewritten daily; `surfaced_at` stays.
- **Fixed daily slots** (D24.21 (4), owner 2026-10-10; replaced D24.17's first-day
  mix): every shop day — the first one included — at most 3 `juli`/`juli_with_photo`
  (legacy cards with no lever take these too, after the ADR-106 Juli cards),
  1 `seller_center`, 1 content (video/LIVE: `CONTENT_WORKFLOW_KEYS` or payload
  `executor_type`), each type in its own priority order. A slot with no candidate
  stays empty (no backfill); cards surfaced earlier the same day use up their slot.
- **Ledger**: `decision_emission_novelty_ledger` holds one row per surfacing
  (`workflow_key` = `<card id hex>@<shop day yyyymmdd>`, `week_start` = shop Monday);
  the per-day and per-week counts read it (no schema change).
- Env: `CDP_DECISION_EMISSION_DAILY_NEW_CAP`, `_WEEKLY_NEW_CAP`, `_MAX_OPEN`,
  `_COOLDOWN_DAYS`, `_VALIDITY_DAYS`, `_MIN_STAY_DAYS`, `_DAILY_SLOTS`
  (`juli=3,seller_center=1,content=1`). The seller's "Số thẻ mở cùng lúc" rule
  (5–30, default 30, D24.21 (2)), when set, lowers the open limit.

The #716 sections below (max active, per-workflow caps, soft novelty quota) describe
the superseded design and are kept as history.

## Decision emission/surfacing budget (#716, B-4, ADR-038 §6)

Throttles which persisted candidate Action Cards *surface* into the Demo
active set — max 5 active, 7-day per-workflow cooldown after a terminal
action, soft weekly novelty cap of 3 (all tunable via
`core.config.decision_emission_config()` / `CDP_DECISION_EMISSION_MAX_ACTIVE`,
`CDP_DECISION_EMISSION_COOLDOWN_DAYS`, `CDP_DECISION_EMISSION_WEEKLY_NOVELTY_CAP`
— never hardcoded at call sites). Lives in `emission_budget.py`, deliberately
separate from `persist.py`: **surfacing and scoring are independently
gated** — `apply_emission_budget` runs on its own cadence and never touches
candidate content; `persist_scoring_result` runs on its own cadence and
never touches the surfacing columns.

### Per-workflow caps (fasttrack P7-B, ADR-106 decision 6)

`DecisionEmissionConfig.workflow_max_active` (default `(("optimize_product_2", 5),)`,
env `CDP_DECISION_EMISSION_WORKFLOW_MAX_ACTIVE=key=cap,...`) lets a workflow surface
several cards — one per subject — while taking ONE of the `max_active` slots: its first
surfaced card takes the slot, further cards surface up to its cap, the rest are
`active_cap`. Any other workflow takes one slot per card, so with at most one card per
workflow the budget behaves exactly as before. A multi-card workflow is one novelty for
the weekly quota and gets one ledger row.

### Soft novelty quota = fill to cap (operator decision, #716 B-4 cycle 2)

The quota shipped in cycle 1 was, as built, a **hard gate**:
`apply_emission_budget` ran cooldown → novelty → active_cap as three
sequential unconditional suppressions. Because `weekly_novelty_cap` (3) <
`max_active` (5) and novelty ran first, a shop with more than 3 new
workflows in a week could never reach 5 surfaced Decisions — `max_active`
was structurally unreachable through fresh candidates, even though the PRD
and ADR-038 §6 call the quota *soft*. Review ruled this a defect; the
operator decided **soft means "fill to cap"**: the weekly novelty cap is a
**churn target**, not a supply ceiling — `max_active` is the only hard
ceiling on surfacing. Once the weekly quota is consumed, additional novel
candidates still surface as long as the surfaced set is below `max_active`
— they fill the remaining slots rather than leaving them idle.

`apply_emission_budget` now runs three passes, in this order:

1. **Cooldown (hard, unconditional, unchanged).** A workflow inside its
   `cooldown_days` window after a terminal action never surfaces, no matter
   how many slots are free. This gate was not touched by the cycle-2 change.
2. **Weekly novelty quota (soft — orders preference, does not eliminate).**
   Candidates that pass cooldown are partitioned, in priority order, into a
   **within-quota** group (any candidate whose `workflow_key` was already
   counted novel earlier this week, plus the first `weekly_novelty_cap`
   distinct *new* `workflow_key`s) and a **novelty-overflow** group
   (additional new `workflow_key`s beyond the quota). Priority order is
   preserved inside each group. This partitioning by itself never removes a
   candidate — it only decides who gets first claim on a scarce slot.
3. **Active cap (hard, the only real supply ceiling).** The within-quota
   group is walked first, then the overflow group, surfacing candidates
   until `max_active` is reached; everything left over — from either
   group — is suppressed as `active_cap`.

**Suppression-reason consequence:** because step 2 no longer eliminates
candidates, `SUPPRESSED_REASON_WEEKLY_NOVELTY_CAP` (`"weekly_novelty_cap"`)
is **structurally unreachable** under current code — every suppression is
now either `cooldown` (step 1) or `active_cap` (step 3, whether the
candidate was within-quota or overflow). The constant and its
`SUPPRESSED_REASONS` membership are kept — the `ActionCard.suppressed_reason`
column, `EmissionBudgetOutcome.suppressed` dict shape, and the
`emission_budget_applied` log's `suppressed_weekly_novelty_cap` aggregate
field all still reference it (always `0`/empty under current semantics) —
for schema/API stability and in case a future slice reintroduces a
hard-gate mode. `test_weekly_novelty_cap_reason_is_structurally_unreachable`
in `tests/unit/test_decision_emission_budget.py` documents this rather than
leaving it as silent dead code.

**Worked example** (defaults: `max_active=5`, `weekly_novelty_cap=3`,
`cooldown_days=7`), 6 brand-new candidates in one week, none in cooldown:
the first 3 (priority order) fill the quota, the other 3 overflow it; the
active-cap pass then surfaces 5 of the 6 (quota-satisfied first, then the
best-priority overflow candidate) and suppresses the 6th as `active_cap` —
zero slots left idle. See
`test_worked_example_six_novel_candidates_default_config_fills_zero_idle_slots`.

**Ledger accounting stays truthful:** `DecisionEmissionNoveltyLedger` only
ever gets a row for a candidate that actually ends up in the surfaced set
this run — including novelty-overflow candidates that made it in because a
slot was free (the weekly counter must track real surfacings for tuning,
not just quota-abiding ones) — and never for a candidate suppressed by
`active_cap`, novelty-overflow or not.

### Emission/surfacing persistence model — columns, not a status enum

Two models were on the table (per the issue): a new `status` enum
(`candidate`/`surfaced`/`suppressed`) or additive **columns**
(`ActionCard.surfaced_at`, `ActionCard.suppressed_reason`). **Columns were
chosen.** `ActionCard.status` already carries the seller-lifecycle meaning
established in ADR-021/#303 (`active` = un-actioned candidate, `approved` /
`dismissed` / `executing` = seller/dry-run decisions) and is read by
`ActionCardsRepo.list_active`, `GET /v1/action-cards`, and B-3's
status-preservation guard. Repurposing it into a *different* three-state
axis (candidate/surfaced/suppressed) would collide with that existing
meaning and reach into the public read API (#718, B-6) and dry-run execution
(#717, B-5) — both explicitly out of this slice. Additive columns answer
"is this candidate currently surfaced" (`surfaced_at IS NOT NULL`) and "why
not" (`suppressed_reason`) without touching `status` at all — queryable
separately from "all scored rows" via `ix_action_cards_shop_surfaced_at`
(migration `027_decision_emission_budget`). The two columns are mutually
exclusive after each `apply_emission_budget` run (surfaced clears the
reason; suppressed clears `surfaced_at`).

### Collision 1 — US-11 (recompute must survive suppression)

Resolution: a **no-op by construction**, once the columns model is chosen.
`persist_scoring_result` only ever skips upserting a candidate when its
`status` is in `IN_FLIGHT_STATUSES` — a budget-suppressed candidate keeps
`status == "active"` (it is never demoted to a third status), so every
scoring run refreshes its content exactly like a surfaced candidate's. The
"nowhere to live" risk named in the issue is specifically the failure mode
of the *other* model (a `status == "suppressed"` value would have needed
adding to some skip-set to avoid the emission budget's own decision being
clobbered by recompute, and a bug there would silently freeze suppressed
candidates forever) — the columns model sidesteps that risk entirely because
`persist_scoring_result` and `apply_emission_budget` write disjoint columns.
Proven by `test_suppressed_candidate_is_still_recomputed_on_next_scoring_run`
(`tests/unit/test_decision_emission_budget.py`).

### Collision 2 — the cooldown must be able to finish

`dismissed` is (unchanged) inside `IN_FLIGHT_STATUSES`, so B-3's guard alone
would freeze a dismissed row forever — a 7-day cooldown that starts on
dismiss but structurally can never re-open, because nothing ever produces a
fresh candidate for that `workflow_key` again. **Resolution chosen: let a
post-cooldown candidate legitimately supersede the `dismissed` row** —
`IN_FLIGHT_STATUSES` itself is **not** narrowed (still exactly `approved` /
`dismissed` / `executing`; `test_in_flight_statuses_...` in both #715's and
#716's test files assert this). Instead, `persist.py` adds one additional
check purely on the `dismissed` branch:
a terminal-cooldown check on that branch, named _terminal_cooldown_expired
since #1703 and _dismiss_cooldown_expired before it — true only when the run's
clock minus the most recent terminal marker is at least `cooldown_days`. When
true the fresh candidate is allowed through; when false, behavior is
byte-for-byte what B-3 shipped. **#1703 changed what "allowed through" means**:
the successor is a new chained row rather than an in-place reset, so the
dismiss stays on the record, and the basis must also have moved (ADR-087 d.6
makes the clock a cap, not a trigger). #1703 also widened the marker from
dismissed_at alone to the most recent of the three terminal timestamps,
because a chained successor carries none of its predecessor's and the emission
budget's own cooldown gate — which reads a card's OWN markers — therefore
cannot see them. ADR-087 decision 9 assumed the budget covered this "for free";
under chained revisions it does not, so the floor lives here. `approved` and `executing` are **not** given
this escape hatch — only an explicit outcome should ever move a workflow out
of those, not the mere passage of time; this is intentional, not an
oversight, and is proven by
`test_approved_and_executing_are_never_time_boxed_superseded`. B-3's own
`test_inflight_status_not_overwritten_by_rescoring` in
`tests/unit/test_action_card_freshness_persistence.py` is untouched and
still passes unmodified — its 2-hour rescore gap never reaches the 7-day
default cooldown, so behavior there is identical to pre-#716.

### Durable weekly novelty counter (Postgres, not Redis)

`DecisionEmissionNoveltyLedger` (`decision_emission_novelty_ledger`, migration
`027_decision_emission_budget`) — one row per `(shop_id, week_start,
workflow_key)`, inserted the first time a workflow_key actually surfaces in
an ISO week (never for a candidate that only got *classified* novel but was
then suppressed by `active_cap`). `apply_emission_budget` reads this table
(never Redis) to know how much of the week's novelty quota is already
spent — across calls, across processes — so the churn target holds even if
`apply_emission_budget` runs more than once in the same week. A
workflow_key already in this week's ledger surfaces "for free" (it joins
the within-quota group with no further novelty cost); the quota only
partitions *new* workflow_keys entering the surfaced set for the first time
that week into within-quota vs. novelty-overflow (#716 B-4 cycle 2 —
fill-to-cap; see "Soft novelty quota = fill to cap" above) — it no longer
gates them outright as long as room remains under `max_active`.

## Per-shop refresh cooldown (`refresh_cooldown.py`, #899, ADR-061 §2b)

`POST /v1/action-cards/refresh` is authenticated and shop-scoped, so Nginx
(network-origin throttling, issue #898) cannot express a useful limit — every
caller for a shop shares an address and a session, and the handler enqueues a
real TikTok-poll + full-scoring-pipeline Celery job on every call. This is the
one application-level rate limit in the epic, keyed on shop identity.

- `refresh_cooldown_seconds()` — the cooldown window, in seconds; overridable
  via `ACTION_CARD_REFRESH_COOLDOWN_SECONDS` (default 300s), never a literal
  in the route handler.
- `RefreshCooldownGate` (protocol, `async def try_acquire`) /
  `RedisRefreshCooldownGate` (production, Redis `SET NX EX` per shop on app
  cache DB /0, ADR-041) / `UnavailableRefreshCooldownGate` /
  `InMemoryRefreshCooldownGate` (test double).
- `get_refresh_cooldown_gate()` raises `RuntimeError` until
  `bind_action_card_refresh_cooldown_gate()` runs — called from `api/main.py`
  lifespan, mirroring `bind_celery_dispatchers()`.

**Async by construction (#927).** `infra/systemd/juli-api.service` runs
uvicorn with `--workers 1` — one event loop serves every shop. Every concrete
gate's `try_acquire` is `async def` and the route `await`s it
(`api/routes/action_cards.py`); `RedisRefreshCooldownGate` takes an async
(`redis.asyncio`) client — specifically the same process-lifetime client
`services.analytics_kpi_cache.get_shared_redis_client()` already warms and
closes on lifespan shutdown (ADR-041), reused via
`bind_action_card_refresh_cooldown_gate()` rather than opening a second
connection. That module also sets explicit `socket_timeout` /
`socket_connect_timeout` on the shared client, so an unreachable Redis fails
fast into the 429 path instead of blocking for the OS TCP timeout. The
original #899 slice used the *synchronous* `redis` client called without
`await`/`asyncio.to_thread`, which blocked that sole event loop on a slow or
hung connection — stalling every request for every shop, the exact
availability failure ADR-061 §2b exists to prevent, reintroduced inside the
control meant to prevent it. `tests/unit/test_action_card_refresh_cooldown.py::test_slow_backing_store_does_not_stall_the_event_loop`
is the regression test: a real (not instantly-erroring) slow TCP listener
stands in for Redis, and a concurrent request to an unrelated route must
still complete quickly.

**Fails closed, deliberately.** `bind_action_card_refresh_cooldown_gate()`
binds `UnavailableRefreshCooldownGate` — which denies every request — when
`REDIS_URL` is unset, and `RedisRefreshCooldownGate.try_acquire` denies (does
not raise, does not allow) on any `redis.exceptions.RedisError`. An unset or
unreachable backing store must not silently become "no limit" — this
codebase already has two controls that took that shape
(`SUPABASE_JWT_SECRET` defaulting to `""`; `REDIS_URL` warming "fail-open if
unset" for the unrelated analytics cache in `api/main.py`). This is the
deliberate third case that does not repeat it. See
`tests/unit/test_action_card_refresh_cooldown.py`.

## Out of scope

- Celery beat / scheduled scoring
- Redis read-through cache for card content (emission-budget state included —
  Postgres is SoT per ADR-038; `test_no_redis_dependency_in_emission_budget_module`
  guards `emission_budget.py` specifically). `refresh_cooldown.py` is a narrow,
  intentional exception scoped to the single cooldown key (#899).
- Seller-facing "Decision" UI (`web/`)
- Wiring `apply_emission_budget` onto a scheduled/webhook trigger was
  originally out of scope for this slice (mirroring how B-3 shipped
  `persist_scoring_result` before B-2/orchestrator wiring landed), but a
  Meta routing correction under the #716 (B-4) issue added a real production
  caller: `cdp_speed.decision_rules_scoring_stage` (commit `fc75b3ac`) now
  invokes `apply_emission_budget` immediately after `persist_scoring_result`
  on every continuous-trigger compute run — see
  `services/cdp_speed/decision_rules_scoring.py` and
  `tests/unit/test_cdp_speed_decision_rules_scoring_emission.py`.
- Public Decision read API — #718, B-6
- Demo dry-run execution — #717, B-5
