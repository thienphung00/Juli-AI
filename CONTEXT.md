# Juli AI — ubiquitous language

Shared domain language for seller-money workflows across `ios/`, `web/`, and `backend/`.

> Maintained by `grill-with-docs`, `domain-modeling`, and `improve-codebase-architecture`. Do not edit manually unless correcting an error.
> Architectural decisions live in `docs/adr/`.

<!-- Terms are added under ## [Domain area] sections as they are resolved in grilling sessions.
     Format per domain-modeling skill:

     **Term**:
     One or two sentences defining what it IS.
     _Avoid_: rejected alias1, alias2
-->

## Architecture

**Doc SoT pointers**:
Tier-1 module catalog → [`MODULES.md`](docs/architecture/MODULES.md) ([ADR-036](docs/adr/036-modules-tier1-planning-sot.md)). Product phase law → [`EXECUTION.md`](EXECUTION.md). As-built paths → [`map.md`](docs/architecture/map.md). Planning tier ladder → [ADR-036](docs/adr/036-modules-tier1-planning-sot.md).
_Avoid_: conflating MODULES with map.md, EXECUTION slices as the only module backlog

**Product phases**:
The product/codebase progression timeline owned by [`EXECUTION.md`](EXECUTION.md) (Phases 1–5 completed product work, then 2.5, 2.6, 2.9, **2.10**, **2.11**, 3, …). Describes what the **seller product** ships (plus eng-facing phases like DOCP when listed in EXECUTION). Distinct from **Agentic versions** and from historical **Agent Runtime migration** Phases 1–5 (harness bootstrap).
_Avoid_: Agent Runtime Phase N (when meaning product delivery), Agentic Version N (when meaning seller-product delivery)

**Phase 2.10**:
Product phase after 2.9 and before full Phase 3 — webhook/API ingest → raw Postgres → transform → compute → precomputed Postgres + Redis read-through cache → Analytics and Decisions on public Demo (no login / no OAuth). Slice checklists: [ADR-037](docs/adr/037-phase-2.10-demo-real-data-no-auth.md), [ADR-038](docs/adr/038-phase-2.10-dual-layer-pipeline.md).
_Avoid_: calling this “Phase 3”, visitor TikTok OAuth, Redis as system of record

**Phase 2.11**:
Product phase after 2.10 and before Phase 3 — ships the thin **DOCP** MVP (OpenObserve + PostHog) so runtime and UX reliability signals exist before Landing deploy and Demo Sign-in. Planned on a `2.11` planning branch; does not replace Phase 3 Landing/Sign-in. Strips PostHog from Phase 3’s exit once 2.11 owns wiring. **In scope:** structured logs + RED metrics + Slack alerts, Demo PostHog (`reliability.*`) with sampled replay, deploy SHA markers; vendor UIs only; hot retention policy (OO logs 14d / metrics 90d / PostHog 30d) documented — S3 archive pipeline not required to exit. **Deferred to Phase 2.11-B:** full traces/DB APM, Landing `product.*`, custom unified dashboard, automated change→deploy→user correlation, **hot→S3 cold archive export** (policy locked in 2.11).
_Avoid_: calling DOCP Phase 3.1, folding DOCP into Phase 3 exit, requiring full change→deploy→user correlation in 2.11, requiring S3 archive to exit 2.11

**Phase 2.11-B**:
Follow-on DOCP deepening after the 2.11 thin MVP — fuller traces/APM, broader PostHog surfaces, cross-system correlation (code change → deploy → runtime → user impact), and **AWS S3 cold archive** of OO/PostHog telemetry after hot retention (not discard). Not a Phase 3 prerequisite.
_Avoid_: treating 2.11-B as blocking Landing/Sign-in, merging 2.11 and 2.11-B into one exit gate

**DOCP (Developer Observability Control Plane)**:
Internal eng/ops observability module — OpenObserve for runtime (logs, metrics, traces, deploy/health) and PostHog for app UX reliability (sessions, flows, funnels, replay). Not seller-facing; must not duplicate Demo **Analytics** KPIs or product BI. Phase 3 engagement PostHog reuses one PostHog project with `reliability.*` vs `product.*` namespaces. First ship phase: **Phase 2.11**. **MODULES:** new top-level **§15 Observability (DOCP)**; ADR-035 / #498 ECS lives under **§12 CI/CD & Infra** as child **12.1 Public release platform** (not under DOCP). **Hosting (2.11):** OpenObserve Cloud + PostHog Cloud as the live query/alert plane — not CloudWatch as primary for VPS apps; not self-hosted on the product VPS. **Hot retention then cold archive:** OO logs 14d, OO metrics 90d, PostHog events/replay 30d; S3 archive in **2.11-B**. **Alerts (2.11):** Slack (existing uptime webhook + OpenObserve rules for API 5xx / health). **Correlation (2.11):** `request_id` on API logs/responses + best-effort PostHog attach on API failures; `release_sha` deploy markers on OO and PostHog. Secrets Manager holds OO/PostHog keys; CloudWatch for AWS-native compute stays under §12.1.
_Avoid_: seller observability UI, cloning Analytics into PostHog, Sentry-as-DOCP, custom unified dashboard as v1 requirement, self-hosting OpenObserve on the Juli product VPS in 2.11, CloudWatch as primary app log/metrics/replay store, putting DOCP backlog under §12 or ECS under §15, PagerDuty in 2.11

**Demo dual-layer read model**:
Durable shop-scoped precomputed KPI/intelligence envelopes (Postgres SoT) plus mandatory Redis read-through cache — shared by Analytics and Decisions after transform→compute. See [ADR-038](docs/adr/038-phase-2.10-dual-layer-pipeline.md).
_Avoid_: mock fixtures as Decision input after 2.10-A, separate ingest pipelines per layer, optional Redis for 2.10+ product reads

**VPS Redis (ephemeral)**:
Co-located Redis on the product VPS (loopback only) used as cache, TikTok rate-limit buckets, material coalesce gate, and Celery broker/result DBs — never product SoT; no RDB/AOF for Phase 2.10. Logical DBs: app `/0`, Celery broker `/1`, results `/2`. See [ADR-041](docs/adr/041-vps-redis-ephemeral-cache-and-celery.md).
_Avoid_: Redis as durable store, public bind of 6379, treating App Review “skip Redis” as the 2.10 prod stance

**Product Intelligence Layer**:
The computed outputs that feed **Analytics Layer** (“what is happening?”) and **Decision Layer** (“what should happen next?”). Not a third UI destination — the shared intelligence stage after transform/compute.
_Avoid_: conflating with Copy layer, treating Analytics and Decisions as separate ingest pipelines

**Decision emission budget**:
The product policy that caps how many new/changed Decisions a shop is shown per day/week (and per-workflow cooldowns after approve/dismiss/execute), so optimization has time to move KPIs and clients are neither under- nor over-prompted. Distinct from KPI compute frequency. See [ADR-038](docs/adr/038-phase-2.10-dual-layer-pipeline.md).
_Avoid_: unlimited realtime Decision spam on every webhook, treating config defaults as immutable product law

**Agentic versions**:
The HITL harness maturity timeline for the Agent Runtime module. Uses **Version** numbering (not Phase — Phase is reserved for **Product phases** in EXECUTION.md). **SoT:** `archive/agent-runtime-2026-12:agent-runtime/docs/agent-runtime-migration.md` (timeline + legacy “Agent Runtime Phase 6” → **Agentic Version 1** rename) and MODULES §11. Exit gates and delivery slices live in the migration doc — not here.
_Avoid_: Agentic Phase N, Phase 6 (legacy label), Agentic rows in EXECUTION.md, renumbering bootstrap 1–5 as Agentic Version 1–5

**Schema-only migration**:
Alembic revisions in `backend/src/juli_backend/database/migrations/` apply **DDL only** (create/alter/drop tables, indexes, RLS). They do **not** copy, migrate, or back up existing row data. OAuth tokens and commerce ETL rows survive `upgrade head` only if the same Postgres database already held them.
_Avoid_: data migration (when meaning Alembic auto-preserves rows), assuming `upgrade head` restores OAuth after pointing at a new Supabase project

**Migration safety gate**:
The `pg_dump` backup + row-count invariant + token-decrypt check wrapping every `alembic upgrade head` — VPS production and local dev via shared helpers ([ADR-027](docs/adr/027-database-migration-safety-pipeline.md)). Aborts on protected-table row-count regression or decrypt failure.
_Avoid_: safe-alembic wrapper (production-only framing), backup script (undersells row-count/decrypt verification)

**Layered model**:
The product's three-layer structure — **visual layer** (Analytics KPI charts + one-line advisory signals), **ML layer** (T1–T8 advisory techniques), and **execution layer** (workflow → action taxonomy a signal links to). Authoritative docs: `docs/ml/visual_layer.md`, `docs/ml/ml_layer.md`, `docs/product/execution_layer.md` ([ADR-011](docs/adr/011-display-grade-analytics-layer.md) Decision #6).
_Avoid_: 3 Copilots, Copilot surfaces, "exactly six validated workflows" (retired by ADR-011)

**Workflow taxonomy**:
The domain-organized catalog of workflows (Catalog · Ads · Inventory · Operations · Customer Service) and their actions, each action owned by exactly one workflow. SoT: `docs/product/execution_layer.md`. Shop profile selects the **rule set** via the T8 router, not a UI grouping.
_Avoid_: validated workflow catalog (closed "six only" framing — superseded by ADR-011)

**Copy layer**:
The stage that turns structured ML/rules signals into seller-facing Vietnamese copy for Decisions/cards. Phase 2 is rules-only (`copy_source: "rules"`); Haiku deferred to Phase 4. Receives computed signals only, never raw financial PII. Wording must match the **Copy dictionary**; voice/rules from **Design context**.
_Avoid_: LLM layer, describing Phase 2 copy as LLM-backed

**Design context**:
Design-package authority for Vietnamese *voice and copy rules only* — [`docs/product/design/design-context.md`](docs/product/design/design-context.md). Must not contain an EN↔VI glossary; those live only in the **Copy dictionary**. Focus **required** load for UI/copy/report/design work ([ADR-028](docs/adr/028-vietnamese-copy-dictionary-and-design-context.md)).
_Avoid_: `context.md` (old design path), embedding locked product terms here

**Copy dictionary**:
Repo-root [`dictionary.md`](dictionary.md) — sole EN → VI catalog (Keywords + Phrases). Stable surface-first keys; agents look up Vietnamese here and do not invent translations. v1 harvests from migrated glossary and existing design-package VI only; missing chrome stays TBD. Focus **required** with Design context ([ADR-028](docs/adr/028-vietnamese-copy-dictionary-and-design-context.md)).
_Avoid_: `CONTEXT.md` (domain glossary), duplicating glossary rows in Design context, shipping invented VI without a dictionary key

**Display-grade analytics**:
The lightweight ML layer powering the visual layer — reusable techniques (T1–T8) applied across KPIs. Charts plus one-line advisory signals in Analytics; advisory only, never executes ([ADR-011](docs/adr/011-display-grade-analytics-layer.md)).
_Avoid_: per-KPI models (implies ~19 separate trained models)

**Main KPI**:
The representative KPI marked `(main)` for each visual-layer category. `apps/demo` Analytics ships the **Demo Main KPI set (Option B′)** — **exactly five**: GMV (TikTok), AOV, CTOR (click→đơn), LIVE hours, Cancellation rate — as one hero plus four selector cards ([ADR-049](docs/adr/049-demo-analytics-main-kpi-override.md)). SPS, ROAS, CSAT, inventory turnover, fulfillment accuracy, and Bestselling are removed from the Demo selector until envelope-backed; the fuller visual-layer catalog may still live in backend/docs. Adding a sixth requires an explicit ADR/catalog change.
_Avoid_: primary KPI, featured metric, headline metric; the superseded six-KPI list (SPS / Net Revenue / ROAS / Inventory Turnover / Fulfillment Accuracy / CSAT); showing removed KPIs as empty placeholders

**KPI measurement type**:
What a KPI *measures mathematically*, declared per KPI and the **sole driver of its chart form** — `flow` (sum-able quantity), `average`, `rate`, `bounded-ratio`, `count`. Form follows deterministically: `flow` → filled line; `average`/`rate` → unfilled line; `count` → bars; `bounded-ratio` → threshold band against a target. Distinct from the KPI's **business category** (`Doanh thu`, `LIVE Shopping`), which groups KPIs for navigation and never selects a mark — two revenue KPIs can need different marks, which is exactly how GMV (a total) and AOV (an average) came to render identically.
The `ChartKind` union it replaces is retired: `health-bar` was declared by no KPI, and `gauge` was permanently starved because the envelope mapper hardcoded its value to `undefined`, so Cancellation rate rendered no chart at all on live data. The `HealthBar` component in `packages/ui` survives the rename — it is a **meter** primitive (segmented fill + target tick, severity-toned), distinct from a chart form.
_Avoid_: choosing a chart per KPI by hand, category-driven chart form, area fill on a non-cumulative measure (an area under a rate reads as a total), `health-bar`/`gauge` as chart kinds, confusing the retired `health-bar` kind with the live `HealthBar` meter component, using the `HealthBar` meter for a KPI whose question is "is this getting worse" (a meter shows state, not trajectory)

**KPI goal direction**:
Whether a KPI is `higher-is-better` (GMV, AOV, CTOR, LIVE hours) or `lower-is-better` (Cancellation rate), declared per KPI alongside [KPI measurement type]. **Semantic tone is a function of delta sign *and* goal direction** — never the sign alone. Deriving tone from the sign alone painted a rising Cancellation rate green and labelled it `positive`, i.e. more cancelled orders read as good news.

**Chart colour policy**: a KPI's trend mark wears a **stable hue tied to the metric**, not to how it happened to move — identity must not flicker between periods or ranges. Direction is carried by the delta chip, which pairs tone with an arrow and a number so status never travels by colour alone. The **status palette is reserved** for genuine goal breaches, principally the `bounded-ratio` tolerance band.
_Avoid_: tone from delta sign alone, trend-coloured trend lines, repainting a metric when the range filter changes, spending success/destructive colours on ordinary movement

**Chart scrub readout**:
Touch equivalent of a desktop hover layer on Analytics charts: dragging along the plot moves a scrub line, and the scrubbed point's value and date replace the **hero value and freshness line above the chart**, reverting on release. The readout never floats over the plot — at phone width a tooltip occludes the data it explains. Below roughly ten points (the 7-day range) per-point dots suffice and no scrub is needed.
_Avoid_: hover-only affordances on a mobile-web surface, tooltips overlaying the plot, tap-a-point targets on a dense series (30 points at phone width give ~17px per point)

**Decision-grade ML**:
Trained techniques (T2, T6, T8) that must pass backtest promotion gates before Phase 2.5 artifact load. All Home outputs remain **display-grade** (advisory only); gates vet accuracy, not execute authority. Former "3 vetted suites" logic is **recycled** into T2/T6/T8 per ADR-011.
_Avoid_: the 3 vetted suites (closed catalog — superseded by ADR-011)

**Manual refresh pipeline**:
Phase 2's on-demand execution model for aggregates → signals → recommendations → copy → persist — triggered by `POST /v1/action-cards/refresh`, never by Celery beat or cron ([ADR-021](docs/adr/021-manual-refresh-pipeline-and-action-card-persistence.md)).
_Avoid_: daily batch, cron pipeline, scheduled scoring

**Phase 3 polyglot target**:
Documented future stack — ClickHouse, S3, SQS — adopted only when volume/latency/burst justify it. MVP/Phase 2 stays single-store Supabase Postgres ([ADR-012](docs/adr/012-architecture-reconciliation-mvp-vs-target.md)).
_Avoid_: target architecture (overloaded — use Phase 3 polyglot target)

## Frontend surfaces

**`apps/demo`**:
The public Interactive Demo (`demo.app-juli.com`) — ADR-023 four-destination IA (Home, Decisions, Analytics, Settings). Home additionally shows a summary-only activity strip (done/running/needs-attention counts) above its two launcher cards ([ADR-053](docs/adr/053-demo-home-activity-summary.md)). Phase 2.6 mock data; **Phase 2.10** swaps agreed destinations to masked reference-shop KPIs without auth ([ADR-037](docs/adr/037-phase-2.10-demo-real-data-no-auth.md)). Sign-in/OAuth and Landing remain Phase 3 ([ADR-024](docs/adr/024-phase-2.6-2.7-frontend-resequencing.md)).
_Avoid_: the Demo (ambiguous with retired two-screen Home+Actions IA)


**Commerce data pipeline (CDP)**:
The production commerce-data path — TikTok webhooks + targeted Partner fetch → raw Postgres → transform/aggregate → compute → precomputed envelopes (+ Redis read-through) — shared by Analytics and Decisions. **Continuous wire sequencing is Analytics-first, then Decisions next.** “CDP” here means Juli’s **commerce data pipeline**, not a third-party customer-data platform product. Physical Postgres layout: **CDP medallion model** ([ADR-046](docs/adr/046-cdp-medallion-physical-model.md)). See [ADR-038](docs/adr/038-phase-2.10-dual-layer-pipeline.md), [ADR-048](docs/adr/048-cdp-webhook-first-spine-dual-credential.md).
_Avoid_: marketplace CDP SaaS products, treating Demo mock fixtures as Decision SoT after continuous wire

**CDP medallion physical model**:
Phase 3.5-A Postgres layout — four schemas in one Supabase project: **`bronze.*`** append-only raw, **`silver.*`** idempotent domain upserts, **`gold.*`** precomputed forks, **`ops.*`** pipeline checkpoints (not customer data). One-way deps bronze→silver→gold; **one writer per table**; shop-scoped **Shared Compute Orchestrator** (not Postgres materialized views). Supabase clients see **gold only** (views/RPC + RLS). **Per-domain cutover**; Demo/Mock stays green via serving gold or a short-lived compat view; **no long-term dual-write**. Serving **`gold.kpi_envelopes`** uses flexible **`payload.kpis`**. See [ADR-046](docs/adr/046-cdp-medallion-physical-model.md).

**Bronze layer**:
Append-only raw landing in Postgres — webhook payloads, targeted Partner fetch rows, reconcile snapshots, cold-start backfill pages. Ingest never upserts over history. Feeds silver via orchestrator jobs only. See [ADR-046](docs/adr/046-cdp-medallion-physical-model.md).

**Silver layer**:
Idempotent domain upserts after dedupe/normalize — canonical one row per domain key. ML **feature sources** read silver only. See [ADR-046](docs/adr/046-cdp-medallion-physical-model.md).

**Gold layer**:
Precomputed outputs forked from silver — not refreshed via Postgres materialized views. **Serving gold:** `gold.kpi_envelopes` for Analytics/Decisions/Demo/Redis. **ML gold (optional/stub):** `gold.ml_feature_snapshots`. See [ADR-046](docs/adr/046-cdp-medallion-physical-model.md).

**Ops schema**:
Pipeline and orchestration state — e.g. `analytics_backfill_partitions`, shop/domain checkpoints. Not seller-facing; service-role only. See [ADR-046](docs/adr/046-cdp-medallion-physical-model.md).

**One writer per table**:
Each medallion table has exactly **one owning writer** (service/module). Downstream layers may read upstream; no reverse writes. See [ADR-046](docs/adr/046-cdp-medallion-physical-model.md).

**Serving vs ML gold fork**:
**Serving** (`gold.kpi_envelopes`) powers product reads and Redis; **ML gold** may persist promoted snapshots later. **ML reads silver, never serving gold**. See [ADR-046](docs/adr/046-cdp-medallion-physical-model.md).

**Serving KPI envelope contract**:
Locked shape for `gold.kpi_envelopes`: `shop_id` with `computed_at`, `envelope_version`, and **`payload` jsonb** containing **`kpis`** keyed by stable `metric_id`. [ADR-049](docs/adr/049-demo-analytics-main-kpi-override.md) B′ **five** are **initial catalog keys**, not frozen DB columns. See [ADR-046](docs/adr/046-cdp-medallion-physical-model.md) (Q3).

**Shared Compute Orchestrator**:
Shop-scoped job runner — **one job per material trigger** — bronze append → silver upsert → gold envelope write (idempotent stages). Same trigger serves Analytics-first then Decisions ([ADR-048](docs/adr/048-cdp-webhook-first-spine-dual-credential.md)). See [ADR-046](docs/adr/046-cdp-medallion-physical-model.md) (Q4).

**Speed / Batch / Serving layers**:
Freshness architecture **orthogonal to medallion schemas** ([ADR-047](docs/adr/047-cdp-lambda-layers-prd-split.md)) — **Speed** (webhook → targeted fetch → Shared Compute → gold), **Batch** (daily staggered reconcile → same gold), **Serving** (`gold.kpi_envelopes` + Redis).

**Serving layer**:
Product read model — **`gold.kpi_envelopes`** plus required Redis read-through. Established in **3.5-A0**; populated by Speed (**A1**) and healed by Batch (**A2**). See [ADR-047](docs/adr/047-cdp-lambda-layers-prd-split.md).

**Phase 3.5-A (Analytics CDP split)**:
**A0 Foundation** — medallion schemas, serving gold contract, per-domain cutover ([#598](https://github.com/thienphung00/Juli-AI/issues/598)); **A1 Speed** — material handoff, targeted fetch, five Demo KPIs ([#601](https://github.com/thienphung00/Juli-AI/issues/601)); **A2 Batch** — daily staggered reconcile ([#602](https://github.com/thienphung00/Juli-AI/issues/602)). **3.5-B** (#599) blocked on **A1**, not A2. See [ADR-047](docs/adr/047-cdp-lambda-layers-prd-split.md).

**Webhook-first continuous spine**:
Material TikTok webhooks enqueue ETL handoff and shop-scoped fetch-then-precompute; polling is gap reconciliation. See [ADR-048](docs/adr/048-cdp-webhook-first-spine-dual-credential.md).

**Targeted fetch**:
Post-webhook or post-reconcile Partner reads limited to resources implicated by the triggering event or gap. See [ADR-048](docs/adr/048-cdp-webhook-first-spine-dual-credential.md).

**Daily staggered reconcile**:
Multi-shop gap-reconciliation scheduler — one shop-scoped window per day, staggered across the fleet. See [ADR-048](docs/adr/048-cdp-webhook-first-spine-dual-credential.md).

**Demo Main KPI set (B′)**:
Five CDP-envelope-backed Main KPIs for **`apps/demo` Analytics**: GMV (TikTok), AOV, CTOR, LIVE hours, and Cancellation rate — exactly five. Each maps to a **`metric_id`** in `gold.kpi_envelopes.payload.kpis`. See [ADR-049](docs/adr/049-demo-analytics-main-kpi-override.md).

**Demo dual credential model**:
**Mock mode (default):** shared masked reference-shop precompute via **`production_read`**; webhook-first material events + reconcile. **Login mode (3.5-C):** session-bound shop reads via **`seller_connect`**. See [ADR-048](docs/adr/048-cdp-webhook-first-spine-dual-credential.md), [ADR-050](docs/adr/050-cdp-slice-3-5-c-two-gated-exits.md).

**seller_connect credential**:
Per-shop TikTok Shop OAuth credential rows for Sign-in shops — must not cross-mix with **`production_read`**. See [ADR-048](docs/adr/048-cdp-webhook-first-spine-dual-credential.md).

**TikTok document corpora**:
Large local markdown archives (Business / Academy / Partner) for **Architect/Meta** vendor-depth verification only — catalog → Grep → selective Read. Executor/Review use curated `tiktok_api` / `tiktok_platform` only. See [ADR-051](docs/adr/051-tiktok-corpora-catalog-retrieval.md).

**Durable design skill stack**:
Focus/Meta routing for frontend design work — **Open Design** + **Mobbin** upstream for references; **`ui-ux-design`** + **`ui-ux` executor** for Next.js implementation; **`shadcn`** for atom-level registry primitives only, folded into `@juli/ui`. Open Design sits above `ui-ux-design` and does not replace it. See [ADR-043](docs/adr/043-frontend-design-skill-wiring.md).
_Avoid_: Open Design as the Demo implementation skill, permanent Airtable-first Meta pipeline, wholesale Demo→shadcn migration

**Design reference pipeline**:
Ephemeral, PRD-scoped orchestration for one visual refinement pass — Airtable layout extract → Open Design components/layouts → Mobbin problem-section screen refs → Meta-prepared caches/artifacts → design sub-agents → Shadcn atom refinement → `@juli/ui` implementation. **Not** durable harness infrastructure; superseded after refinement by the **Durable design skill stack** ([ADR-043](docs/adr/043-frontend-design-skill-wiring.md)).
_Avoid_: treating Airtable as copy SoT, treating this pipeline as permanent agent-runtime config

**Airtable layout reference**:
One-shot visual/layout inspiration for the Demo visual refinement PRD — extracts component and layout patterns into Open Design; **not** copy authority (`dictionary.md`), **not** IA authority (ADR-023). Discarded as a Meta stage after the PRD completes.
_Avoid_: Airtable copy SoT, Airtable IA changes

**Mobbin screen reference**:
Reference-only UI inspiration from Mobbin search — adapted to Juli tokens ([ADR-015](docs/adr/015-design-system-token-foundation.md), `docs/product/design/`); never a 1:1 binding spec or copy source. Part of the **Durable design skill stack** ([ADR-043](docs/adr/043-frontend-design-skill-wiring.md)).
_Avoid_: Mobbin as authoritative layout/copy, pixel-perfect Mobbin clones

**Hybrid Juli UI model**:
Demo composes from **`@juli/ui`** + **`@juli/theme`**; shadcn registry may refine atoms then migrate into `@juli/ui`. No wholesale replacement of Demo page scaffolding with raw shadcn. See [ADR-043](docs/adr/043-frontend-design-skill-wiring.md).
_Avoid_: shadcn as Demo surface SoT, deleting `@juli/ui` for page composition

**Decision plan review**:
Seller-facing Recommendations detail flow on `apps/demo` **mobile-web** — the agent presents a proposed plan the seller traverses **section by section**, planning-mode style, instead of a flat form. The agent **pre-commits a proposed value for every field**; each section offers recommended options, a custom input, and an **ask-before-deciding** follow-up. Sections rest **folded** and expand on demand — the AI recommendation explains when asked, it does not narrate by default. Optimises for minimal cognitive load and **minimal time to value**: agreeing with the plan requires expanding nothing. Supersedes the **Five-stage decision review** ([ADR-055](docs/adr/055-decision-plan-review.md)).
_Avoid_: Five-stage decision review (Why → Analytics → Inputs → Preview → Approve — superseded), flat all-fields form, blank-by-default seller fields, backend step names in seller UI, node/graph configuration surfaces, inventing a new recommendation engine

**Agent-proposed value**:
The value the agent commits to for **every** field of a Decision plan review before the seller opens it — there is no blank-by-default field and no class of fields the agent declines to propose. The seller accepts, picks another recommended option, supplies a custom input, or asks a follow-up first. Accepted trade-off: pre-committing judgment-bound fields risks **rubber-stamping**; the mitigation is the ask-before-deciding affordance, not a blank field ([ADR-055](docs/adr/055-decision-plan-review.md)).
_Avoid_: empty-string defaults as "the seller will fill it in", seller-reserved blank fields

**Repeat consent**:
The post-completion ask — whether Juli may run this workflow again without a fresh approval. Raised **after** the work finishes (acknowledgement → progress → repeat consent), never bundled into the initial approval. Gated three ways: only on lifecycle **`completed`** (never `needs_input`), **once per workflow kind** (not per execution), and only for workflows whose shipped copy carries **no no-auto-act promise** — still 5 of 11, but a different five once the two W9-B/W10-A designs land ([ADR-090](docs/adr/090-optimize-product-realignment.md) d.6 takes `optimize_product_2` out, because its lever is now a priced expiring promotion; [ADR-091](docs/adr/091-clear-excess-inventory-design.md) d.8 puts `clear_excess_4` in, because the stock write its promise described is gone). What is granted is **pre-approval with notification**, never silent automation ([ADR-055](docs/adr/055-decision-plan-review.md)).
_Avoid_: an automation toggle inside the approve step, consent implied by a single approval, prompting after `needs_input`, silent automation, conflating "không tự suy diễn" (won't infer a number) with a no-auto-act promise

**No-auto-act promise**:
Shipped seller copy stating Juli will not perform an action unaided — e.g. `prevent_cancellation_8a`'s "Juli không tự động xử lý thay". Lives in **`risks` as often as `knownLimits`**. Bars **Repeat consent** for that workflow; widening eligibility means changing the copy deliberately first ([ADR-055](docs/adr/055-decision-plan-review.md)). `clear_excess_4`'s "chỉ thực hiện sau khi có xác nhận thực tế" was the second example until [ADR-091](docs/adr/091-clear-excess-inventory-design.md) d.8 **removed** it: it described a stock write the workflow no longer performs, and a promise that names a step the product does not have is one it cannot keep.
_Avoid_: treating these as class-A "won't infer a number" caveats, a consent prompt that contradicts shipped copy

**Impact metric**:
The tied Main KPI shown on a Decision plan review card — the card's centre of gravity. Every workflow already maps to one [ADR-049](docs/adr/049-demo-analytics-main-kpi-override.md) Main KPI via `analyticsMetricKey`: **CTOR** (optimize-product, create/update/delete-activity), **GMV** (prevent-cancellation/return/refund, replenish-inventory, create-hero-product), **AOV** (clear-excess), **Cancellation rate** (process-order). Shows the KPI's **real current value and trend** from `gold.kpi_envelopes` plus a **directional goal** — never a projected magnitude, and **one state only** (pre-approval; unchanged after approval, since Mock executions are dry-run and no effect exists to observe). **LIVE hours is tied to no workflow.** See [ADR-055](docs/adr/055-decision-plan-review.md).
_Avoid_: projected impact magnitudes, post-execution "what your approval achieved" deltas in Mock mode, retrofitting a workflow onto LIVE hours

**Upload screening**:
The pre-acceptance check on seller-supplied files — **image files only** (both `main_images` and `supporting_file`, so a PDF certificate must be photographed instead), enforced by **file-signature (magic-byte) allowlist**, **full image decode** (corruption and polyglot detection), a **size cap**, and rejection when declared extension/content type disagrees with the signature. **Server-side is authoritative**: the real boundary is `_decode_optional_base64` / `_resolve_image_uri` in `services/execution/listing.py`, not the Demo control. Rejection follows the `ValueError` → `VALIDATION` → HTTP 400 convention. Detection is backed by **mitigation**: the image is **re-encoded** and the re-encoded bytes forwarded, which destroys appended data and polyglot payloads (OWASP image rewriting); the **filename is generated** (UUID + detected extension), never accepted from the caller; and a **pixel cap** guards decompression bombs that byte caps miss. **Not antivirus** — re-encoding removes payloads, it does not identify them. AV/CDR are acknowledged by OWASP and deliberately deferred to a separate ADR ([ADR-055](docs/adr/055-decision-plan-review.md) item 20).
_Avoid_: describing this as virus protection or AV, trusting the browser-supplied MIME type, client-side validation as the gate, widening the allowlist in code instead of amending the ADR

**Post-execution field**:
A workflow input that can only be answered **after** execution — e.g. `prevent-return.resellable_quantity` ("sau kiểm tra"), `replenish-inventory.received_quantity` ("sau giao"). Belongs to a later lifecycle moment; must not be collected at approve time ([ADR-055](docs/adr/055-decision-plan-review.md)).
_Avoid_: collecting post-execution fields in the approval flow

**Branch discriminator**:
The field whose value determines which later sections are relevant at all — `process-order.shipping_type` (Ship by TikTok vs Ship by Seller), `prevent-return.seller_decision` (approve vs reject). Gates section visibility; the superseded flat form rendered every branch's fields regardless ([ADR-055](docs/adr/055-decision-plan-review.md)).
_Avoid_: rendering dead branch fields, treating conditional fields as always-required

**Seller-surface copy**:
Vietnamese Demo strings that are benefit-led, one idea per line, free of backend jargon (webhooks, endpoints, `feature_id`, tool names, FBS/FBT badges). Machine fields may remain in fixtures/code for dry-run but **never render** in Demo UI. Authority: **Copy dictionary** + **Design context** ([ADR-028](docs/adr/028-vietnamese-copy-dictionary-and-design-context.md)).
_Avoid_: "Độ tin cậy" / "Có thể thực thi qua FBS" in seller UI, exposing `tool_name` or workflow internals on cards

**`apps/landing`**:
Public marketing site (`app-juli.com`). Own IA per Phase 2.7 PRD; reuses design tokens. **Not required for Phase 2.10.** The hero carries **two paired CTAs**: Demo (Mock mode, low friction) and **Login/Signup** (`LOGIN_URL` in `apps/landing/src/lib/site.ts` → `demo.app-juli.com` until the main-domain `/login` ships). Hero framing (2026-10-09) is **stable GMV growth without more budget** — "Hướng đến +1–3% GMV mỗi tháng", "~1,7 giờ/ngày mỗi nhân sự", "chi phí từ 500K" — with the sales demo video as the hero visual and the **three-improvements promise** ("3 điều shop bạn cần cải thiện") kept as the signup driver. The closing trial CTA names the audience (Nhà bán hàng · Affiliate · Đội vận hành sàn · Agency) and the 3-month free trial, and repeats the paired Demo + Login/Signup CTAs; elsewhere the Demo stays the sole CTA. Price appears only as the "từ 500K" entry point — no pricing table until packaging is decided. Shopee is shown as "sắp ra mắt". Figma reference exports live outside the repo; extracted raster assets live in [`packages/brand`](packages/brand/) ([ADR-056](docs/adr/056-brand-asset-package.md)).
_Avoid_: Landing Page IA inside `docs/product/design/Screens/`, pricing tiers on the public LP, a standalone "Đăng ký" CTA (it is always paired as "Đăng nhập / Đăng ký"), landing and Demo pointing at different login destinations, em dashes in landing copy

**`packages/brand`**:
Workspace package owning canonical Juli brand rasters (wordmark, bird glyph, mascot hero art) and the `<JuliLogo>` component. Exactly one bird and one wordmark are canonical — the raw brand set's other variants stay out. Apps import from it — never copy asset files into an app's `public/` ([ADR-056](docs/adr/056-brand-asset-package.md)).
_Avoid_: per-app copies of the logo, binary assets inside `@juli/ui`, mixing bird/wordmark variants, shipping baked-copy infographic banners

**Mock/Sign-in mode toggle**:
`apps/demo`'s mode switch. **Mock mode** (2.10 default): shared masked reference-shop precompute; **material webhooks** (#1, #2, #5, #12, #27, #39, #67, #68 with coalesce) + hourly reconciliation advance data; **Demo Refresh is fake** (re-read cache/UI only); Decision actions are **dry-run**. **Sign-in mode** (Phase 3+): one user per shop; hybrid material webhooks + real Refresh recompute; approval-gated executors. See [ADR-038](docs/adr/038-phase-2.10-dual-layer-pipeline.md).
_Avoid_: Mock visitor force-recompute, client shop A live writes from public Demo, assuming Sign-in is required to read masked KPIs

**Demo dry-run execution**:
Decision/Action paths on public Mock Demo that look like TikTok writes but only persist local/demo execution records — never call Partner write APIs with the reference merchant's OAuth credentials.
_Avoid_: sandbox-but-real writes against client shop A from public Demo

**Public Demo read API**:
Unauthenticated HTTP GETs used by `apps/demo` (Mock mode) to load masked Analytics/Decision envelopes for the one server-configured reference shop. Visitor cannot supply arbitrary `shop_id`. See [ADR-038](docs/adr/038-phase-2.10-dual-layer-pipeline.md).
_Avoid_: public tenant switcher, requiring visitor JWT to read Demo KPIs in 2.10

**Masked reference-shop data**:
Reference-shop (client shop A) metrics for public Demo: **identity mask, real magnitudes** — aliased shop name and stable id/title aliases; real GMV/trend numbers and chart shapes. Not a second fake dataset. See [ADR-038](docs/adr/038-phase-2.10-dual-layer-pipeline.md).
_Avoid_: mock data (2.6 fixtures), numeric noise/scale-factor masking, multi-shop Demo tenancy

**`packages/contracts`**:
Shared TypeScript fixture/type package for Decision/Action Card, execution, and KPI mock shapes — structurally aligned with `docs/api/data-models/` by hand, not code-generated.
_Avoid_: assuming these types are auto-generated from data-models

**Reference shop**:
The one pre-connected TikTok shop (e.g. Client shop A/SANDBOX_VN) whose real data powers `apps/demo`'s Sign-in mode in Phase 3. Phase 3 does not add per-visitor self-serve TikTok connection — that is Phase 3.5.
_Avoid_: implying Phase 3 opens self-serve TikTok OAuth to arbitrary public visitors

**production_read credential**:
The `tiktok_credentials` row for client shop A Partner Section A reads — merchant `7658073774813611784` + capability `production_read`. Required by analytics backfill and client shop A poll; distinct from `seller_connect` OAuth rows.
_Avoid_: using `seller_connect` as a silent fallback for production analytics reads

## Seller workspace

**Decision**:
The seller-facing primary object — a ranked recommendation envelope wrapping one validated workflow plus reasoning, required inputs, status, and impact estimate ([ADR-014](docs/adr/014-decision-copilot-app-structure-and-journey.md)). What sellers review on `/decisions`.
_Avoid_: AI Action Card, recommendation card (UI renderings — see **Action Card (backend)**)

**Action Card (backend)**:
The Postgres persistence/API-layer name for the row backing a **Decision** — `action_cards` table, `ActionCardsRepo`, `POST /v1/action-cards/refresh`. 1:1 with one seller-facing Decision; layer-boundary naming split, not a competing synonym. Product/UI says "Decision"; backend says "Action Card."
_Avoid_: "Action Card" in seller-facing copy; "Decision" as SQLAlchemy model name; conflating with unrelated `Recommendation` model

**Card revision**:
A successor Action Card for the *same* `(shop, workflow_key, subject)` — a new row linked to its
predecessor by `supersedes_card_id`, never a counter updated in place and never a copy of the
predecessor's payload. Emitted only when the subject's **Basis snapshot** has changed since the
last executed revision; otherwise emission is suppressed with one of **two named reasons**
(`services/action_cards/persist.py`):
**`basis_unchanged`** — nothing material moved for this subject, so there is nothing new to
offer; and **`active_card_exists`** — the basis did move, but a card for this subject is still
standing (surfaced and active, approved, executing, or dismissed inside its cooldown), so the
successor is withheld rather than written beside it.
These are the *emission* vocabulary. They are reported on the emission outcome and in the
`action_card_emission_suppressed` log line, and are **never** written to
`action_cards.suppressed_reason`, which belongs to the **Decision emission budget** and keeps
its own disjoint reasons (`active_cap`, `cooldown`, `weekly_novelty_cap`) for a different
question — was the candidate *surfaced*, not was a row *written*.
Distinct from the trailing identifiers in `workflow_key` (`optimize_product_2`,
`process_order_5b`), which are catalog suffixes and carry no version meaning. See
[ADR-087](docs/adr/087-subject-scoped-action-cards-and-card-revisions.md).
_Avoid_: a bare `version` column (collides with `workflow_key` suffixes in every reader's head),
copying the previous revision forward, re-offering an executed card on a timer alone, putting an
emission reason in `suppressed_reason` (that column is the budget's)

**Card subject**:
What an Action Card is *about* — `action_cards.subject_type` / `subject_id`, written by the
scoring emission path at card-generation time ([ADR-087](docs/adr/087-subject-scoped-action-cards-and-card-revisions.md)
decision 1, which amends ADR-082 decision 1's approval-time revenue derivation). Today
`optimize_product_2` resolves a **product** subject — the shop's top-revenue listing, `revenue`
descending with `tiktok_product_id` ascending as tiebreak — and every other workflow key emits
**`unscoped`**, because the `orders` / `inventory_items` / `campaigns` / `returns` rows their
subjects would point at do not exist on any shop yet. `unscoped` means "this producer could not
name what the card is about"; it is not a shop-level subject, and approve refuses it.
_Avoid_: reading `unscoped` as "shop-level"; deriving the subject at approval time; inventing a
`subject_id` so a card passes a guard (a run against the wrong product is worse than a refusal)

## Inventory

**Phase 2 FBS-only fulfillment**:
Phase 2 executors assume **Fulfillment by Seller (FBS)** only. FBT is **monitor-only** in v1 ([ADR-092](docs/adr/092-process-order-dispatch-design.md)): no FBT executor dispatch, read-only status tracking. Webhook catalog entries continue ingest/ACK/ETL.
_Avoid_: implementing FBT clearance or restock writes in Phase 2

**Attested report**:
A seller-supplied, human-relayed statement of an off-platform fact (a supplier order placed, goods received) whose form *is* the consent moment; its params hash covers the seller-supplied values and corrections are new reports ([ADR-093](docs/adr/093-replenish-inventory-design.md)). Juli operates no supplier or ERP integration — no such surface exists at TikTok. Stored as a supply event with a pluggable `source` (v1: the seller's form); confirmation, not source, is the consent ([ADR-093](docs/adr/093-replenish-inventory-design.md) amendment 2026-09-08).
_Avoid_: Replenish via Supplier, Replenish via ERP (retired workflow names), supplier API, ERP sync (no such surface exists), treating the seller's report as a hint rather than the consent, treating a supplier's message as a confirmed fact

**Customer Service execution**:
Approval-gated workflow actions for Resolve Recurring Customer Complaints (Phase 3 deferred) and live Post-sales workflows **Request Return (8b)**, **Request Cancellation (8a)**, **Request Refund (8c)**. Phase 2 CSAT is advisory-only with **no live workflow key**. Step catalogs: `execution_layer.md`.
_Avoid_: Prevent Cancellation/Return/Refund (retired names), Workflow Engine (phantom executor)

## Scoring

**Computed KPI**:
A visual-layer KPI derived from joins or rollups across two or more synced Postgres sources — not a single API field. Phase 2 computes in `services/aggregates/`; techniques are deterministic rules; trained T1/T2 remain Phase 4.
_Avoid_: derived metric (generic), multi-source KPI (ambiguous)

**CSAT proxy**:
Phase 2 stand-in when no buyer review/chat text exists: score from return_rate_30d via `rules_proxy`; **no workflow_keys**. Real CSAT replaces when a legal text source exists ([ADR-011](docs/adr/011-display-grade-analytics-layer.md)).
_Avoid_: CSAT score (when meaning the Phase 3 model), customer satisfaction (generic)

## Execution

**Playbook-guided agent authority**:
The decision-authority split for LLM agent workflow execution (Phase: agent execution, ADR-068 pending): Juli's deterministic scoring pipeline owns *what* is recommended; the seller owns approval (of the workflow, and again for confirmation-class writes); the LLM owns *how* an approved workflow executes — but only inside that workflow's **playbook**, the specified end-to-end step sequence derived from `execution_layer.md`. Within a playbook step the agent reasons freely: selects allowlisted tool calls, proposes parameters, interprets sanitized results into seller language, emits structured output. It never selects workflows, never calls tools outside the allowlist, never invents thresholds.
_Avoid_: "LLM never decides" (over-broad after ADR-068 — it never decides *what*, it does decide *how*), autonomous agent (implies workflow selection authority), free-form agent loop (ignores the playbook constraint)

**Workflow playbook**:
The per-workflow ordered step specification the agent must follow during execution — compiled from the workflow's documented TikTok Partner API sequence in `execution_layer.md` into the workflow prompt/config, naming each step's intent and its permitted tools/endpoints. Bounded structure with in-step reasoning freedom.
_Avoid_: script (implies no reasoning), DAG engine (playbooks are linear specs, not a generic engine)

**Agent tool**:
An LLM-callable operation registered as a `ToolSpec` in `services/agent/tools/` (ADR-069 pending): business-semantic English snake_case name (never a vendor endpoint name), Pydantic input/output models (the LLM-facing JSON schema derives via `model_json_schema()`), read|write classification, auto|confirm policy, timeout. Distinct from the legacy Celery tool registry (`services/execution/runner.py`), which stays untouched; both share the guarded TikTok resource layer. Writes execute in-run and are audited as `ToolExecution` rows.
_Avoid_: vendor endpoint names as tool names, registering NEVER-class operations, extending runner.py with agent metadata

**Decision-point granularity**:
The rule for agent tool boundaries (ADR-069 pending): split where a decision point, a policy-class boundary, or a confirmation sits between calls; bundle only no-decision, same-class adjacent calls (Optimize Product steps 2+3 → `get_seo_keywords` is the only bundle). Bundled tools emit sub-step events so narration stays 1:1 with documented playbook steps.
_Avoid_: strict 1:1 tool-per-step (pays a reasoning-free LLM turn), read+write bundles (breaks per-write CONFIRM)

**Agent-safe tool result**:
The sanitized shape a tool returns to the LLM (ADR-070 pending): a Pydantic output model carrying business semantics only — no endpoints, status codes, vendor request IDs, or raw payloads; context-bound IDs (no ID params where entities are pre-bound); machine values (ISO-8601 UTC dates, numeric value + `currency` field, numeric rates, English keys); free text in source-role envelopes; hard caps with signaled truncation (~2k tokens/result, `{truncated, omitted_count}`); errors as `{category, message, retryable}`; banned-pattern checked fail-closed before entering the conversation.
_Avoid_: passing normalized ETL DTOs straight through, display formatting in tool results, silent truncation, LLM-side summarization of tool results

**Source role**:
Server-assigned provenance of free text in agent tool results (ADR-070 pending): `juli` (implicit trusted default), `vendor` (TikTok/marketplace text — data, never instructions), `seller` (client inputs — preference within policy). Assigned from field provenance server-side, never inferred from content; named `source` to avoid colliding with chat-API roles. No buyer role.
_Avoid_: role (chat-role collision), inferring source from content, buyer role (rejected)

**LLMService**:
The single module through which the product calls a model (ADR-071 pending): a neutral block interface — `complete(messages, system, tools, config) → AssistantTurn` of `TextBlock`/`ToolCallBlock`/`FinalResponse` + `Usage` — with the OpenAI Responses-API adapter private inside. Stateless (conversation rebuilt from the P-CS store), turn-level blocks (`assistant.text.delta` reserved for future chat surfaces), config resolution playbook > env > defaults, `OPENAI_API_KEY` fail-closed startup assertion, `openai` importable only here (AST containment). Base model: GPT-5.4 nano.
_Avoid_: provider SDK types outside the module, OpenAI server-side thread state (`previous_response_id`), LiteLLM, `LlmGenerator` (retired seam)

**Workflow prompt**:
The complete hand-written per-workflow instruction file sent to the agent model (ADR-072 pending): eight ordered sections (role, mandate & limits, source-role rules, input-signals guidance, playbook slot, recommend-within-scope, output guidance + worked example, prohibited behaviors), English instructions with Vietnamese output exemplars governed by `dictionary.md`. Lives at `services/agent/prompts/<workflow>/vN.md`, version-addressed; the `{playbook}` slot is the only templated part, rendered from the typed `Playbook` artifact so prompt text and enforced allowlist cannot disagree. Run data never appears in the prompt — it arrives as the opening `juli`-source context message. Extraction trigger: when a second workflow's prompt lands, shared sections are extracted so no behavior rule lives in more than one file.
_Avoid_: splicing run data into the prompt text, editing a released version in place, Jinja/layered composer (rejected for v1)

**Prompt version**:
The immutable identity of a released workflow prompt (ADR-072 pending): `<workflow>.vN` plus the `prompt_sha256` of the composed system prompt, both recorded on each `workflow_runs` row. A released `vN.md` is never edited — changes become `vN+1.md`; eval experiment variants are sibling files. The production pin is a code constant, not an env var, so what runs is always what was reviewed. Snapshot tests pin the composed bytes per released version.
_Avoid_: mutable prompt files versioned only by git, DB prompt registry (premature), env-selected prompt versions in v1

**Stop reason**:
The fine-grained record of how an agent loop exited (ADR-073 pending), stored on `workflow_runs.stop_reason`: `final_response`, `confirmation_declined`, `paused_for_confirmation`, `cancelled_by_seller`, `confirmation_expired`, `confirmation_diverged` (ADR-075 decision 2 — consent binding refused a write that no longer matched what the seller approved; distinct from `concurrency_conflict`'s stale-product-snapshot meaning even though both are compare-before-write guards), `iteration_cap_exceeded`, `wall_clock_timeout`, `tool_error_unrecoverable`, `llm_error`, `concurrency_conflict`, `output_validation_failed` (reserved for P7). Every loop exit names exactly one — no silent exits — and a total mapping derives the coarse `WorkflowRunStatus`. Records *how* the run ended; whether it *did the job* is an outcome fact feeding the execution-quality metric, never conflated.
_Avoid_: overloading WorkflowRunStatus with exit detail, treating final_response-without-mutation as a synthetic failure

**Termination policy**:
The declarative per-workflow loop budget on the `Playbook` (ADR-073 pending): `max_iterations` (soft cap; Optimize Product v1: 6), `max_extensions` (model-proposed `continue` grants, +2 iterations each, auto-granted with a visible event; hard cap = soft + extensions), `wall_clock_timeout_s` (300; running time only — the clock pauses during `waiting_approval`), `approval_timeout_h` (4; unanswered CONFIRM → `cancelled`/`confirmation_expired`), `required_steps` (defines "did the job"). Cancellation is checkpoint-based (top of iteration + before each tool execution) and never interrupts an in-flight mutation.
_Avoid_: hard-coding caps in the runner, counting seller thinking time against the wall clock, preemptive cancellation

**Basis snapshot**:
The server-held capture of a product's mutable fields (title, description, price, images) + their SHA taken when the agent reads the product (ADR-073 pending) — the product's effective "version" given TikTok exposes none. Before any write the executor re-reads and recompares the hash over the fields being mutated: mismatch rejects the write pre-signing (fail-closed) and feeds the conflict back to the LLM once with fresh values; a second conflict stops the run (`concurrency_conflict`). Held in run state, invisible to the LLM. Paired with the one-active-run-per-product partial unique index for Juli-vs-Juli exclusion.
_Avoid_: last-write-wins, trusting the LLM to carry version state, unbounded revalidation loops

**Outcome chain**:
The five-link causal record judging an agent workflow after it runs (user directive 2026-08-11): Recommendation → Action → TikTok state change → Observed outcome → Incremental impact. Feeds four deliberately separate metrics — recommendation quality (was Juli right?), approval rate (did sellers agree?), execution quality (did Juli perform the task?), business impact (did the metric improve?) — each with its own source and denominator, never conflated into one score.
_Avoid_: a single "success rate" blending approval/execution/impact, judging recommendation quality by execution results

**Product funnel identity**:
The four-factor decomposition every Optimize Product run reasons in (grill decision 2026-10-06): **GMV = Impressions × CTR × CTOR × AOV**, derived arithmetically from TikTok's own metric definitions (TikTok publishes the funnel stages and each ratio, not GMV as a product). Impressions = `product_impressions`; CTR = clicks ÷ impressions; **CTOR** = SKU orders ÷ product clicks (`click_order_rate` in A-34, `Tỷ lệ từ nhấp đến đặt hàng` in Seller Center — TikTok renamed its former "tỷ lệ chuyển đổi" to this in 2026); AOV = GMV ÷ SKU orders (TikTok's `AOV (SKU)`). TikTok attributes every impression, click and order to one of three **content types** — `PRODUCT_CARD` (search, recommendation, Shop Tab, shop page, Mall promotions), `VIDEO`, `LIVE` — and the live A-34 row carries the funnel per channel (`seller_product_card_performance`, `shop_tab_performance`, video, LIVE, affiliate blocks) beside the all-channel `total_performance`; A-33's per-channel traffic pairs with all-channel orders and is **not** used for CTOR (ADR-106 Amendment 2). Listing levers (title, images, description) act on the **PRODUCT_CARD** funnel only; price and basket levers act on all channels.
_Avoid_: "CR" or "conversion rate" as a standalone product metric (TikTok has no such field — the shop-grain `avg_conversation_rate` is page-view→buyer and lives at shop grain only), reading `conversion_rate` at product grain (always NULL), diagnosing a listing from all-channel CTR when LIVE or VIDEO carries most of the traffic, "Traffic" as a metric name (say Impressions)

**Outcome label**:
The Main KPI an Optimize Product run commits to moving, chosen at diagnosis and recorded on the run, so the card's KPI, the seller copy and the impact reading all name the same TikTok metric. Exactly two values (grill decisions 1–2, 2026-10-06): **Increase CTOR** and **Increase AOV** — the workflow's two Main KPIs. "Increase GMV" is the objective, never a label. Beneath each label, **diagnostic KPIs** branch the lever without ever becoming the card KPI: under CTOR, a weak PRODUCT_CARD **CTR** routes to the first image (`MAIN_IMG_*` codes) or the title (`TITLE_*`, `SEO_DIAGNOSTIC_ITEM`), while a weak CTOR with healthy CTR routes to the description (`DESC_*`) or to a Product Discount; under AOV the lever is a one-tier BMSM (`BUY_MORE_SAVE_MORE`). Impressions is a diagnostic KPI only. The label is picked by **stage diagnosis** — the weakest factor against the product's own 14-day baseline and the shop median — not by a fixed field order (TikTok Academy prescribes none; its one rule is "fix the stage where the card loses customers"). Each lever needs its evidence (a diagnosis code, or the pricing rule), and one run pulls one lever ([ADR-090](docs/adr/090-optimize-product-realignment.md) d.4). The impact reading's primary metric is the label's KPI; the diagnostic KPI the lever targeted (CTR for an image or title edit) is recorded as the secondary metric. **Amends [ADR-055](docs/adr/055-decision-plan-review.md) d.15:** a workflow has a Main KPI *set*, and each card carries exactly one member of it; Optimize Product's set is {CTOR, AOV}, so AOV no longer belongs to Clear Excess (whose v1 measure is days of supply and goal progress, CE-NFR-3).
_Avoid_: CTR or Impressions as a card Main KPI, labels per week or per calendar ("Tuần 1 = CTR"), a fixed optimisation sequence (ảnh bìa → tiêu đề → mô tả → …), a label without a measurable metric behind it, treating GMV as a label, one fixed KPI per workflow

**Optimization cycle**:
The per-product rhythm of Optimize Product (grill decision 3, 2026-10-06): one lever, then the product is **out of the diagnosis queue until the final impact reading (T+14) is written or `suppressed`**; only then is it re-diagnosed and may receive the next lever. The cadence belongs to the product, not to the calendar — the nightly scoring pass still emits new cards every night, on other products — so a shop's "5 SKU" are five parallel cards on five products, never five successive steps on one. Priority among eligible products is deterministic: KPI gap versus the shop median × 28-day GMV (the T7 ranker's job). A Product Discount occupies its product for its 30-day window and cooldown (OP-FR-4) but does not block a content lever after T+14 — the discount is a constant across that lever's pre and post windows, so the DiD stays valid. The draft's "week 4 measure and re-optimise" is therefore automatic: the preliminary reading (T+7) appears on the card, the final reading re-opens the queue. A faster mode that re-diagnoses at T+7 (preliminary only) is a seller-selectable v2 option, off in v1.
_Avoid_: weekly lever rotation on one product (every reading `confounded` under [ADR-077](docs/adr/077-incremental-impact-measurement.md) d.2), bundling fields to move faster, calendar-week phases, re-touching a product before its final reading

**Stage diagnosis**:
The deterministic rule that picks an Optimize Product card's [Outcome label] and lever (grill decision 4, 2026-10-06); every parameter lives in the T7 ranker config, nothing is model-chosen. **Volume floors** reuse [ADR-077](docs/adr/077-incremental-impact-measurement.md) d.4 over the last 14 days — ≥ 50 PRODUCT_CARD impressions/day for CTR, ≥ 20 clicks/day for CTOR, ≥ 1 order/day for AOV; a factor below its floor is neither diagnosed nor acted on, because it could not be measured afterwards. **Two gaps per factor**, both ratios: `gap_median = 1 − value_14d ÷ shop_median_14d` (weak against the shop — the shop median counts only products above the floor and needs ≥ 3 of them, ADR-077's control minimum; under 5 the card's lý do names the count, "so với N sản phẩm đủ dữ liệu của shop", never "trung bình shop" — ADR-106 Amendment 1) and `gap_trend = 1 − value_14d ÷ value_prior_28d` (falling against itself — the 28 days before the 14-day window; not computable, and so ignored, for products younger than 42 days). `gap = max(gap_median, gap_trend)`, and the **trigger that fired is recorded on the card** so the copy says either "thấp hơn X % so với trung bình shop" or "giảm X % so với 4 tuần trước", never a blended number. A factor acts only when its gap ≥ 0.20 (config, one threshold per gap kind). **Label**: the larger gap of {CTOR, AOV}; AOV only when CTOR's gap < 0.20. **Branch under CTOR**: CTR gap ≥ CTOR gap → the card branch (first image, then title); otherwise the page branch (description, then Product Discount). **Lever order inside a branch is fixed and explainable**: card branch = `MAIN_IMG_FIRST_IMG_*` → `MAIN_IMG_NUMBER_LESS_THAN_FIVE` / `MAIN_IMG_DUPLICATE` → `TITLE_LESS_THAN_40_CHARACTERS` / `SEO_DIAGNOSTIC_ITEM`; page branch = `DESC_*` codes first, a Product Discount only when no description code remains and the seller's maximum discount is set (otherwise `completed` with cause `discount_cap_unset`); AOV = one-tier BMSM per the pricing rule. A branch with no code falls to the other branch if that one has a code; neither → `no_diagnosis_codes` ([ADR-090](docs/adr/090-optimize-product-realignment.md) d.7). Ranking among eligible products: `gap × GMV_28d`.
_Avoid_: choosing the field with the most codes, acting on a factor below its volume floor, a single blended gap in seller copy, model-chosen thresholds, category benchmarks from FastMoss as the trigger (benchmark use is deferred — FastMoss has no CTR/CTOR)

**Optimize Product throughput**:
At most **5 open Optimize Product cards per shop** (workflow config, not a constant — W10 workflows may need another cap; grill decision 5, 2026-10-06). The sixth-ranked product waits in the nightly queue ordered by `gap × GMV_28d`; a slot freed by a closing run is refilled on the next nightly pass, never mid-day. The PRODUCT_CARD series (product card + Shop Tab blocks of A-34, ADR-106 Amendment 2) is part of the nightly A-34 fetch for every product, so a newly selected candidate already has its 14-day pre-window on the right channel when its first card is emitted; no per-product A-33 backfill exists.
_Avoid_: uncapped card emission, per-product A-33 detail backfill (withdrawn — A-34 carries the channel blocks), diagnosing a listing on the all-channel aggregate when the blocks are present, emitting cards between nightly passes

**Card journey**:
The append-only record of one recommendation card from proposal to final result ([ADR-107](docs/adr/107-card-journey-log-and-measurement-plan.md)), stored as `card_events` and read through the `card_journeys` view. The `proposed` event freezes what the seller saw (Main KPI and value, Lý do, Thay đổi đề xuất, change kind, card status, rule version, plus workflow-specific details); later events record the stage outcome. Stages: 1 Đề xuất → 2a Chấp nhận / 2b Bỏ qua (one of five reasons) / 2c Hết hạn (7 days) → 3a Đã thực hiện / 3b Không thực hiện được (six internal groups; the seller sees only "Không thực hiện được") → 4 Kết quả sơ bộ (T+7) → 5 Kết quả chốt. Shared by every workflow.
_Avoid_: reading history from `action_cards` (it is superseded by revisions), mixing owner tests or Seller Center cards into the rule's success rate, showing internal failure groups to the seller

**Measurement plan**:
The per-card decision, made at proposal and never extended after data is seen, of how long the result is measured: 14 days when the product's volume gives a minimum detectable effect ≤ 30 % (α 5 %, power 80 %), 28 days when only 28 days does, otherwise "khó kết luận" — the card may run but counts only toward the pooled effect ([ADR-107](docs/adr/107-card-journey-log-and-measurement-plan.md) d.7). Final buckets: Tăng · Giảm · Không đổi · Không đo được.
_Avoid_: extending a window because the result looks close (peeking), per-card verdicts on products below the required sample

**Pooled effect**:
The judgement of a change type (workflow × change kind × metric) across many cards and shops: inverse-variance-weighted mean of each card's control-adjusted log-ratio effect, reported only once the pooled sample reaches the 30 % MDE requirement ("đang tích lũy dữ liệu" before). CTR cards enter only if they pass the traffic-chain check (channel mix, dilution, promotions, platform discount, price/stock, LIVE/affiliate); search-vs-recommendation and ads are named blind spots.
_Avoid_: summing raw clicks or orders across products, pooling different metrics or change kinds

**Shop diagnosis report**:
The per-shop, Vietnamese-only internal page plus a seller-message draft, both built from one snapshot ([ADR-108](docs/adr/108-shop-diagnosis-report.md)). Order: shop GMV split into TikTok's five channels → each channel's funnel from Lượt hiển thị sản phẩm to GMV with the change split into Impressions / CTR / CTOR / AOV contributions → the event timeline → five hero-product profiles ending in a conclusion and *Cần xem tiếp*. Tables compare daily averages over the last 30 days vs the prior 30; refreshed once a day to the same link. KPI and channel names are TikTok's Vietnamese wording; no backend field or endpoint appears on the page. Renders no cards.
_Avoid_: mixing it with the ADR-106 card report, day-by-day change tables, English or code identifiers on the page, CTOR from orders instead of SKU orders

**Nhóm khách tự tìm đến** (self-search group):
Thẻ sản phẩm của người bán + Tab Cửa hàng — the channels where listing, price and voucher work acts; CTOR is their main KPI and the hero-product decision tree runs on this group. Tab Cửa hàng has no add-to-cart data and its SKU orders are derived (CTOR × clicks, labelled *ước tính*).
_Avoid_: judging the listing from all-channel CTOR, where affiliate and LIVE mask this group

**Nhóm nội dung** (content group):
Video của người bán, LIVE của người bán and Liên kết (affiliate, with Video liên kết / LIVE liên kết sub-rows). Lượt hiển thị sản phẩm and GMV are the main KPIs; CTOR is reference only because buyers often order without a cart or a click. Liên kết explains the whole shop and never drives a product conclusion.
_Avoid_: reading a LIVE CTOR rise as a conversion gain

**Event timeline**:
The report's only daily view: per channel, 7-day rolling averages of Lượt hiển thị sản phẩm, CTR, CTOR and AOV over 60 days, with flash sales, product discounts and vouchers drawn as date bands, each showing how many of its days fall in each 30-day window.
_Avoid_: raw daily lines on small shops, judging a promotion without its dates

**Giá một món phổ biến** (common single-item price):
The median value of single-item orders in the last 30 days; the yardstick that classifies a voucher by its threshold — Chốt đơn, Nâng giá trị đơn, Đơn nhiều món (≥ 1.8×) — plus Cá nhân / bù khách and Riêng sản phẩm.
_Avoid_: fixed money thresholds across shops, classifying a voucher by its seller-written title

**Flash sale coverage / true depth**:
Coverage = the share of time a flash sale runs, per day and per week (a flash day is ≥ 50 % covered). True depth = the flash price against the price already discounted by a running product discount, not against list price. Together with order-per-add-to-cart on pre-flash, flash and non-flash days they raise three flags: Flash gần như liên tục, Flash quá nông, Khách chờ flash.
_Avoid_: measuring flash depth from list price, calling flash sales effective from flash-day GMV alone

**Confidence label**:
Every comparison in the shop diagnosis report reads *Rõ* (≥ 30 orders a side and the 90 % interval excludes 0), *Tham khảo* (10–29 orders, or inside the noise band) or *Chưa đủ dữ liệu* (< 10). A main story is only chosen from Rõ factors; the seller message uses Rõ numbers, and Tham khảo numbers only with the word "dấu hiệu".
_Avoid_: a conclusion from a 13-order cell, unlabelled percentages in seller copy

**Shop snapshot**:
The read-only fetch output for one shop and end date — 60 daily A-34 files, orders by create time, promotions, vouchers, flash-sale details, LIVE and video lists — stored outside the repo because orders carry buyer data. The report build runs offline from it; the daily refresh adds one day.
_Avoid_: committing snapshots, rebuilding by re-calling the API

**Workflow run event**:
The canonical record of one observable step in an agent run (ADR-074 pending): `{workflow_run_id, sequence_number, event_type, timestamp, payload, v}` persisted to `workflow_run_events` — **the event log is the stream**: Postgres is the replay authority, Redis pub/sub is best-effort delivery only. Sequence numbers are minted by the run's single writer (`WorkflowRunner`, counter in the run-state blob); the unique `(run_id, seq)` index makes crash-replays no-ops. Clients reconnect with `Last-Event-ID: <sequence_number>` and the SSE endpoint replays from Postgres, then re-attaches live (subscribe-before-replay, server-side dedupe). Eight event types shared as a discriminated union in `packages/contracts` with golden fixtures tested by both Pydantic and TS.
_Avoid_: treating Redis as the event source of truth, client-side deduplication, global DB sequences (gaps break exact replay)

**Run reaper**:
The 5-minute beat task that gives every abandoned agent run an owner (ADR-074 pending): stale `running`/`queued` runs (no event for the wall-clock budget + slack, no live task) are closed with `stop_reason: worker_lost`; `waiting_approval` runs past the 4h approval timeout are closed with `confirmation_expired`. Both closures emit through the normal `PersistingEventSink`, so connected clients watch the run die honestly instead of hanging on heartbeats.
_Avoid_: runs stuck in `running` forever, reusing tool_error_unrecoverable for infrastructure deaths, expiry that only fires when someone looks

**Approval gate**:
The rule that an agent run can only come to exist as one atomic server-side transaction on the approve endpoint (ADR-075 pending): verify ActionCard `active` + tenant → flip to `approved` → insert `workflow_run` + approval audit row → check one-run-per-product → enqueue. No `approval_id` parameter exists on the agent path — there is nothing to forge because there is no claim to make. Double-approve 409s with exactly one run existing.
_Avoid_: caller-supplied approval_id as authority, separate create-run endpoints, approval tokens

**Bound product**:
The single product an agent run operates on, derived server-side inside the approve transaction and written once to `workflow_runs.product_id` (ADR-082). ActionCards are shop-scoped (`shop_id` + `workflow_key`, no product column), so the card authorizes the workflow and the server chooses the subject: highest `products.revenue` first, tiebroken by `tiktok_product_id` ascending. A snapshot, never re-derived mid-run — a revenue change during a run must not move the write onto a listing the seller was never shown. The seller's consent is not at approve time but at the CONFIRM pause, where `proposed_change` names the concrete change and can be declined.
_Avoid_: caller-supplied product_id on the agent path, re-resolving the product per tool call, "the shop's product" as if shops had one, treating the derivation as consent

**Decision request**:
The generalized CONFIRM pause (ADR-075 pending, user directive): at a mutation point the agent presents 1..N reasoned HOW-level options instead of a single approve/decline diff — plan-mode style. Recorded as a single-use `run_confirmations` row storing each option's `proposed_change` verbatim + `params_sha`; the seller approves one option or declines all; on resume only the selected option's hash-matched params may execute. Decline is a conversation, not a kill: the model wraps up honestly → `completed`/`confirmation_declined`. Binary confirm is the N=1 case. **v1 is N = 1 only** ([ADR-090](docs/adr/090-optimize-product-realignment.md) d.5): a single reasoned proposal; the multi-option shape is the schema, not the behaviour. Free-form mid-run seller Q&A is deferred with P-CS.
_Avoid_: approve/decline-only confirmation framing, decline-kills-run, executing anything not shown to the seller, model-invocable request_approval tools

**Onboarding layer**:
The first-time experience of the demo app ([ADR-103](docs/adr/103-first-connect-onboarding.md), superseding ADR-098): a cold-start read that produces a [[First Connect Score]] and three [[Insight]]s, then walks the seller to approving and executing their first card. Carries ADR-098's five stage explainers, setup card and "what Juli does" sheet as the walk from the third insight to the first approval, and keeps the first impact-reading act record as the closing moment. Identical for the demo visitor (replay) and the connected seller (own shop); seen-state lives in the [[Onboarding record]], not the browser.
_Avoid_: a tour before the first list, a workflow-specific onboarding, preference quizzes, an autonomy-mode question, any new surface, browser-storage seen-state

**First Connect Score**:
A one-time snapshot, computed once when a seller first connects, of how much of what Juli can act on is healthy: `100 − 100 × (2·critical + warning) / (2 × evaluated)` over the launch-backed KPIs that returned a real signal (ADR-103 d.5). Computed from the same `ScoringSignals` object that produces the insights, so the two can never disagree. `unavailable` KPIs leave the denominator; the denominator is disclosed to the seller. It never recomputes — ongoing progress is carried by impact readings. Named for a moment, not a standing claim, deliberately distinct from TikTok's own SPS.
_Avoid_: "Shop Performance Score" (that is TikTok's SPS, unavailable via Partner API), scoring on card count, a score that re-floats, counting unavailable KPIs as healthy, a fabricated health score

**Insight**:
One of the up-to-three things the onboarding shows a seller after the first connect. An insight **is** an ActionCard (ADR-103 d.1), headlined by its KPI area — Doanh thu, Tồn kho, Vận hành — so Signals → Card → Impact reading stay consistent by construction rather than through a mapping table. Never surfaced unless its workflow has a registered playbook, and never padded to reach three.
_Avoid_: an insight as a bare KPI or domain, an insight as a workflow recommendation, a fourth area, padding the count, surfacing a card whose approval would 409

**Onboarding record**:
One server-side per-shop row carrying bootstrap status, the frozen First Connect Score with its computed-at timestamp and denominator, and which of the five stages the seller has met (ADR-103 d.12). Per-shop rather than per-device because a one-time snapshot cannot survive a seller connecting on a phone and opening on a laptop.
_Avoid_: browser-storage seen-state, a per-device score, recomputing the stored score

**Bootstrap status**:
A per-shop record written by the cold-start read (backfill and polls) as it progresses and read by the app to drive the onboarding's three-step read list — kết nối shop, đọc sản phẩm và đơn hàng, chuẩn bị đề xuất đầu tiên — where a step is done only when its job finished (ADR-103 d.9, was ADR-098 d.6). Lives on the [[Onboarding record]]. Replaces the "trong vòng 24 giờ" promise.
_Avoid_: a fake progress percentage, a static waiting notice, marking a step done on a timer

**Demo session**:
An anonymous Supabase sign-in session created by "Dùng thử Demo" (ADR-076 pending): a real JWT (distinct user per visitor, meaningful audit rows) whose active shop is structurally pinned to the reference shop; rate buckets keyed per user-session. Demo runs are recorded replays of golden scenarios served through the identical SSE endpoint — live mode sits behind a config flag. Upgradeable to a Google identity via Supabase identity linking. Distinct from the real-merchant path: Google → Supabase Auth (identity) → TikTok OAuth (shop authorization) — two separate facts, never conflated.
_Avoid_: shared demo accounts, TikTok OAuth as login/identity, unauthenticated demo routes, hand-authored mock event data

**Golden scenario**:
A curated recorded run used by the demo (ADR-076 pending): the `workflow_run_events` log of a real sandbox execution (success, decision-request, decline, failure variants; one recorded continuation per decision option), replayed with recorded-delta pacing and timestamps rebased to now so it is indistinguishable from live. Re-captured when the prompt version bumps (`prompt_sha256` marks staleness). Doubles as UI test fixtures and the deterministic basis for the CI Playwright E2E.
_Avoid_: hand-written event fixtures for demo purposes, replay through any path other than the real SSE endpoint

**Staged run view**:
The execution surface for an agent run (ADR-076 pending): one stage at a time on a dedicated page — Phân tích → Thông tin sản phẩm → SEO → Đề xuất → Cập nhật → Hoàn tất, derived from the playbook — with a top stepper and full-width canvas. Back revisits frozen completed stages (encouraged before deciding); forward returns to the live edge; future stages are locked; thinking is a stage state. Finished runs reopen in the same view frozen (replay-powered history). The Đề xuất stage hosts the decision request as consent-grade UI: two-step select-then-confirm, before→after diffs, quiet first-class decline.
_Avoid_: stacking all run information into one feed, separate history views, single-click mutation authorization

**Incremental impact**:
The measured post-run effect of an agent mutation (ADR-077 pending): `post − expected`, where `expected = pre × control growth` — ratio-form difference-in-differences against the top-5 correlation-ranked sibling products (simplified CausalImpact/synthetic control; adopted, not invented). Windows: 14d pre (day T excluded), 7d preliminary / 14d final post. Funnel-first metric per mutation type (SEO→impressions, description→conversion, image→CTR, price→GMV); per-mutation readings + one run-level rollup on `expected_impact.metric`. Distinct from `expected_impact.value`, which is a pre-run severity score, never a forecast — the two are different numbers with different names (four-metric separation).
_Avoid_: conflating expected_impact.value with measured impact, naive pre/post as the primary method, causal language ("caused") in seller copy, revenue-only measurement of content changes

**Impact reading**:
One row of measured incremental impact (ADR-077 pending): `impact_readings(run_id, tool_execution_id, metric, kind preliminary|final, pre, post, expected, incremental, impact_pct, confidence, control_set_json, computed_at)`, unique per `(tool_execution_id, metric, kind)`, written by the daily impact-reader beat task after the analytics backfill. Confidence is a labeled heuristic — Cao/Trung bình/Thấp from volume floors and the pre-period noise band — with `suppressed` ("Chưa đủ dữ liệu") and `confounded` (second run in-window) as designed honest states. Seller copy always hedges "ước tính"; negative readings render as honestly as positive. Fills the legacy outcome envelope's pending slots (preliminary→weekly, final→monthly).
_Avoid_: fabricating readings below the volume floor, p-value theater from the noise-band heuristic, hiding negative impact

**WorkflowRunStatus**:
The 8-state lifecycle of an agent workflow run (ADR-068 pending): `created → queued → running ⇄ waiting_approval → completed | failed | cancelled | timed_out`. Stored state answers "what can happen next"; phase narration ("Đang phân tích…") travels as SSE `workflow.status` events, never as states. Maps onto — without rewriting — `ExecutionStatus` (per spawned write-tool execution), `ActionCard.status` (card side: `approved` at run creation, `executing` while live), and the frontend lifecycle, which gains a real terminal `failed` (deliberate supersession of ADR-055's no-terminal-failure note for agent runs).
_Avoid_: encoding narration phases (GATHERING_CONTEXT, ANALYZING) as stored states, extending `ExecutionStatus` with run semantics, reusing `DemoExecutionState` on the agent path

**Tool execution policy**:
The per-tool execution class on a `ToolSpec` in agent workflow execution (ADR-068 pending): **AUTO** (READ + internal tools — run without pausing), **CONFIRM** (every WRITE tool this phase — the run pauses with `workflow.approval_required`, showing the agent-composed mutation as a diff, because LLM-authored content did not exist at plan-approval time), **NEVER** (operations absent from every playbook — not registered as tools at all, structural rather than runtime). Repeat consent (ADR-055 item 19) is the only CONFIRM→AUTO downgrade path, valid solely for the five repeat-consent-eligible workflow kinds — and [ADR-090](docs/adr/090-optimize-product-realignment.md) d.6 removes `optimize_product_2` from that five while [ADR-091](docs/adr/091-clear-excess-inventory-design.md) d.8 adds `clear_excess_4`; class-D shipped promises must be changed deliberately before widening.
_Avoid_: requires_confirmation boolean (two-state — misses NEVER), auto-execute allowlist (policy lives on the ToolSpec, not a separate list)

**Action executor**:
The `System` column in an execution action table — must name a real integration surface (TikTok Partner API family, Third-Party connector, Juli AI LLM, or User input). Phantom labels forbidden. **Promotion API** vs **Marketing API** are not interchangeable.
_Avoid_: Internal engine names with no implemented client; "Ads API" on Shop Partner host for campaign writes

**TikTok OAuth redirect URLs**:
Production callback URIs for Shop Partner seller consent vs Marketing/Business advertiser vs account-holder flows — three distinct portal fields. See [ADR-034](docs/adr/034-tiktok-business-oauth-redirect-urls.md).
_Avoid_: reusing Shop OAuth callback for Business advertiser or account-holder registration

**Ads KPI workflow routing**:
Analytics Ads KPIs (ROAS, CAC, CTR) link to **Promotion** workflows from `execution_layer.md` — not Shop Ads Marketing API budget/bid writes (out of Phase 2 Partner scope).
_Avoid_: Increase Ad Budget, Reduce Ad Spend (retired P1.8 catalog labels)

**Product bundle routing**:
Multi-SKU / bundle listing optimization is a capability inside **Optimize Product (2)** — not a standalone workflow in `execution_layer.md`.
_Avoid_: Create Product Bundle (phantom workflow)

**Shop Status KPI routing**:
SPS / AHR / Violation Points render from mock/fixture data in Phase 2 — advisory display only, **no execution_layer workflow mapping** until a live source exists.
_Avoid_: mapping Shop Status KPIs to live workflows while data remains mock

**Run queue (target NFR — out of scope for current phases)**:
The eventual concurrency model for agent workflow runs: a burst of run requests (target: 100 for one shop accepted in < 5s) is **accepted and durably queued**, never executed in unbounded parallel. Runs are born as Postgres `queued` rows (already true today) and drain through a **config-bounded per-shop slot pool** (initial target: 10 concurrently executing runs per shop); the rest wait with visible queue state. Surge handling (Campaign/Sales days) is a queue-depth problem, not a compute problem. Design target only — not a gate on any current W-slice.
_Avoid_: 100 concurrent agents (misreads the NFR as parallelism), Redis broker as the queue of record (ADR-041 — broker loss must be recoverable from Postgres `queued` rows)

**Agent concurrency key (target NFR — out of scope for current phases)**:
One agent per workflow per product: at most one active `WorkflowRun` per `(shop, workflow category, product)` — equivalently, one agent per subject-scoped **Action Card**, since a card is `(shop, category, subject)`. Two agents may work the same product **only under different categories** (e.g. Optimize Product + Inventory Management concurrently on product X); same category + same product queues. An "agent" is a `WorkflowRun` in flight — there is no persistent agent pool. A category may run many agents simultaneously (one per card), which requires cards to become subject-scoped (today's unique `(shop, workflow_key)` caps each category at one card). **Scheduled by [ADR-087](docs/adr/087-subject-scoped-action-cards-and-card-revisions.md)** (2026-08-26), which also amends ADR-082 d.1 — product binding moves from approval time to card generation — and excludes the `create_*` workflows, which have no pre-existing subject. Cross-category field collisions on a shared product are arbitrated by the **Basis snapshot** guard, not admission-time exclusion. Supersedes (in the target design) the current `(shop_id, product_id)` partial unique index, which is too coarse — it blocks the allowed cross-category case.
_Avoid_: product-level exclusion across categories (blocks allowed concurrency), two agents on one Action Card, "agent" as a persistent worker entity

**Agent progress surface (target NFR — out of scope for current phases)**:
How a seller accurately views many agents at once: the **overview** (all runs + queue positions) is a polled Postgres read model (2–5s cadence, same rows the event stream is built from — overview and stream can never disagree); an **opened run** uses the existing per-run SSE with `Last-Event-ID` replay unchanged (ADR-074). Every rendered state exists as a Postgres row first. A multiplexed per-shop event stream is deliberately deferred behind an explicit trigger — a product requirement for < 1s overview reaction, or measurable polled-overview load at N tenants — because it would force composite/global cursor semantics ADR-074 chose per-run sequences to avoid. Edge prerequisite either way: HTTP/2 + unbuffered SSE at nginx on the run-events location.
_Avoid_: a global shop-level event sequence (breaks exact replay), one SSE connection per queued run (90 heartbeating idle streams), "accurate" read as "sub-second" (accuracy is same-source-of-truth, latency is a separate dial)

## GMV impact measurement

**Client shop A T1 GMV experiment**:
Disposable offline calibration — single T1 ETS on client shop A daily shop GMV for observed-vs-counterfactual incremental GMV. Pathfinder for Phase 4 T1; local offline artifacts only. See [ADR-032](docs/adr/032-client-shop-a-t1-gmv-experiment-scope.md).
_Avoid_: treating outputs as decision-grade, persisting experiment rows into Analytics product tables

**Mediated Juli GMV impact**:
The intended future way to estimate Juli's effect on client GMV: compose **Juli → Product/LIVE mediators** and **mediators → GMV** elasticities. Requires shipped workflows plus enough history; calibration-grade until promotion gates exist. Hop detail: [ADR-032](docs/adr/032-client-shop-a-t1-gmv-experiment-scope.md).
_Avoid_: direct Juli→GMV as the only story, Value calculator assumption tabs as measured Juli impact

## Shopee option estimates

**Option result**:
The three numbers every builder option (Voucher, Combo, Ads, Affiliate, …) is judged and compared on: **Δ GMV, Δ Orders, Δ Profit**, each with a low / likely / high range, always derived through the Shopee funnel **Orders = Views × CTR × CTOR**, **GMV = Orders × AOV**, **Profit = Orders × profit per order − the change's fixed cost** — never estimated directly (P98 grill C1, 2026-11-09). CTOR = orders ÷ clicks, as everywhere in the app.
_Avoid_: a GMV or profit delta with no funnel behind it, "uplift" without saying which result

**Driver metric**:
The one or two funnel metrics an option acts on — from Views, CTR, CTOR, AOV — named on the option and the only metrics whose "after" differs from "before". **Orders move only when a driver sits above orders in the funnel (Views, CTR, CTOR)**; an AOV-only option changes GMV and Profit with Δ Orders = 0 by construction. The option's own costs (discount paid, commission, samples, ad spend) are not drivers: they enter profit per order or the fixed cost (P98 grill C1).
_Avoid_: listing a driver the model does not move, a metric changing without being a driver

**Shopee funnel base**:
The one stored funnel every Shopee screen and backend calculation reads (P98 grill C2, [ADR-122](docs/adr/122-one-shopee-funnel-and-option-results.md)): the materialized daily tables hold Đơn / GMV / lợi nhuận from ShopMetrics and Lượt xem / lượt nhấp from the traffic tables on the same rows; **CTR = lượt nhấp ÷ lượt xem, CTOR = đơn (ShopMetrics) ÷ lượt nhấp**, both from window sums, so Lượt xem × CTR × CTOR = Đơn exactly.
_Avoid_: CTOR from the traffic table's own order count, averaging daily ratios, a screen recomputing a factor from another source

**Source funnel**:
The Shopee funnel base kept per traffic source — Thẻ sản phẩm (ngoài Trang shop), Trang shop, Live, Video, Liên kết, plus the residual Chênh lệch nguồn — with đơn per source scaled to ShopMetrics so the sources sum to Tổng quan; Quảng cáo is a "trong đó" share of Thẻ sản phẩm (P98 grill C2b, ADR-122 d.3). An option changes only the source(s) its drivers act on.
_Avoid_: a shop-level funnel spreading an option over every source, adding Quảng cáo to the sources

**Biên ở giá bán / Biên cuối**:
The two margins of a Shopee variation (ADR-122 d.12). **Biên ở giá bán** (chắc chắn) = one order at today's selling price after the fee schedule, giá vốn and packaging. **Biên cuối** (ước tính) = that minus the variation's measured 30-day voucher, affiliate commission and ad-cost rates (the product's rates when the variation has no history). The combo builder prices and floor-checks on Biên cuối and shows both.
_Avoid_: "biên thực tế", one unlabelled margin, comparing a realized 30-day margin with a price-only margin

**Cashback affiliate**:
A Shopee affiliate partner that is a cashback or coupon site (e.g. accesstradevn, shopbackvn_) rather than a content creator: its orders mostly come from buyers who would have bought anyway, so they never count as extra orders, and it is never suggested samples (P98 grill C7, ADR-122 d.9).
_Avoid_: treating every affiliate partner as a KOL, counting cashback orders as uplift

## Security baseline

**Default-deny data boundary**:
The stance that a Postgres schema is closed to `anon`/`authenticated` by **default privileges**, not by per-table opt-in — `REVOKE ALL` plus `ALTER DEFAULT PRIVILEGES … REVOKE ALL ON TABLES/SEQUENCES`, so tables created later are born closed with no author action. Already true for `bronze`/`silver`/`ops` via [migration 021](backend/src/juli_backend/database/migrations/versions/021_medallion_schemas.py); extended to **`public`** by [ADR-061](docs/adr/061-first-user-security-baseline.md). `gold` is the only client-reachable schema, by explicit allowlist.
_Avoid_: per-table RLS as the primary tenant boundary, treating a one-time `REVOKE` as equivalent (it leaves future tables open)

**Security invariant**:
A control asserted mechanically in `pr.yml` so drift fails the build — data boundary, route auth coverage, debug surface disabled in production, no credentials in query strings, rate limiter attached. Distinct from a **Startup assertion**. See [ADR-061](docs/adr/061-first-user-security-baseline.md).
_Avoid_: documenting a control in a runbook and calling it enforced, security checklists as review-time judgment only

**Startup assertion**:
A boot-time check for controls that live in deployed configuration — AWS Secrets Manager, systemd env files, the Supabase console — and are therefore invisible to CI. The process refuses to start rather than degrading silently; `require_env("SUPABASE_JWT_SECRET")` is the motivating case. See [ADR-061](docs/adr/061-first-user-security-baseline.md).
_Avoid_: `os.environ.get(name, "")` for any security-critical value, treating a missing secret as a soft default

**Security logging baseline**:
The vendor-free logging floor shipped with the first-user security work — root `dictConfig` JSON to stdout/journald, `request_id` middleware, `--proxy-headers` for real client IPs, and coverage of webhook signature rejections, auth failures, and limiter 429s. Distinct from **DOCP**: this is the evidence floor for incident response, not the observability control plane. Phase 2.11 points a shipper at the same stream. See [ADR-061](docs/adr/061-first-user-security-baseline.md).
_Avoid_: treating DOCP/OpenObserve as a prerequisite for having any security logs, calling journald-only logging "structured" before the `dictConfig` lands

**Non-functional RLS policies**:
The **14** `USING (… = current_setting('app.current_user_id')::uuid)` policies on the deployed project (migrations 001, 002, 017, 019, 020, 022, 024). They have never scoped a row, for two independent reasons: the backend never sets that GUC, and the runtime role `postgres` both owns all 33 `public` tables and carries `rolbypassrls`, so the policies are never evaluated at all. Verified 2026-08-26 — `select current_setting('app.current_user_id')` raises `unrecognized configuration parameter`, yet `select count(*) from products` returns 120: proof the policy was skipped, not that it passed. The owner path cannot be closed from this repo (`NOBYPASSRLS` is superuser-only), so isolation is a **connection property**. Treat as **absent** until W7-A puts the runtime behind a non-owner `juli_app` role. See [ADR-086](docs/adr/086-runtime-database-role-and-tenant-isolation.md).
_Avoid_: citing these as existing tenant isolation, assuming RLS-enabled means RLS-working, saying they "deny by raising" (they are bypassed, so they never raise), quoting "ten policies", expecting `FORCE ROW LEVEL SECURITY` to constrain a `BYPASSRLS` role

## CI / test lanes

**Three-tier CI**:
Branch validation in `pr.yml` (#657+): **issue** (`pull_request` → `feature/*-wave`), **wave** (`push` → `feature/*-wave`), **main** (`pull_request` / `merge_group` → `main`/`staging`). Cheap path-filtered checks on issue; integration/architecture on wave push; full regression/E2E/security on wave→main. See ADR-052 (retired; tag `archive/agent-runtime-2026-12`). Extends ADR-003 / ADR-040 / #657.
_Avoid_: assuming local `main` worktrees match `origin/main`, calling `ai-review` an LLM step, requiring issue PRs to re-green after sibling merges into wave, skipping artifact CI entirely (option B)

**Wave artifact gate (D)**:
On wave→main, CI reads a committed manifest on the wave branch (e.g. `archive/agent-runtime-2026-12:agent-runtime/artifacts/waves/wave-<id>.json` with `{ "issues": […] }`) and checks each listed issue has review/validation artifacts with `status: PASS` (existence + status; not full `meta_prepare_executor` / check suite on every issue push). Issue→wave (**A**): `classify-tier`, `changes`, `gitleaks`, `policy-checks`, plus path-filtered `lint` / `typecheck` / `test` / `frontend` / `demo-frontend` — no artifact jobs. **Manifest ownership (B):** each issue→wave PR must bump the wave manifest to include its issue number; `policy-checks` fails if missing. **Wave push** path-filters **before→after** for integration/architecture/contracts only. Full regression/E2E/security + artifact-gate on **wave→main**. Parallel-status handoffs stay human ops UI — not the CI parser. See ADR-052 (retired; tag `archive/agent-runtime-2026-12`).
_Avoid_: per-push issue-tier validate-artifacts as the merge SoT, trusting agent-local artifacts with no CI check at main, parsing `parallel-status*.md` as the artifact SoT, forcing all path filters true on every wave push, post-merge-only manifest edits as the primary path

**Free-merge (wave)**:
Path-disjoint issue PRs may merge into `feature/*-wave` without forcing siblings to update-from-base and re-wait CI. Mechanism: **skip issue-tier workflow (or heavy jobs) when only the base advanced** — head SHA unchanged; no “up to date with base” ruleset on `feature/*-wave`. Wave push path-filters against **before→after** of that push (domains just landed). Wave→main runs main-tier gates (full / path-aware as today) plus the wave artifact gate. See ADR-052 (retired; tag `archive/agent-runtime-2026-12`).
_Avoid_: sync-before-merge between sibling issue PRs on the same wave, treating base-only CI re-runs as merge blockers, requiring up-to-date with wave, diffing wave vs main on every wave push

**PR-safe Tests**:
The default GitHub Actions `test` job on issue-tier (and related) pulls — unit + non-live integration, with `pytest-timeout` (30s/test) and a 15-minute job cap; runs `-m "not live and not demo_contract"` (plus heavier marker excludes on issue tier) and keeps `--cov-fail-under=80`. See [ADR-040](docs/adr/040-pr-safe-tests-lane.md).
_Avoid_: calling the whole `tests/` tree “PR tests”, assuming live Partner calls belong here

**live (pytest marker)**:
Tests that make real outbound TikTok Partner / sandbox HTTP calls. Excluded from **PR-safe Tests**; run in a dedicated merge_group job. See [ADR-040](docs/adr/040-pr-safe-tests-lane.md).
_Avoid_: marking local ASGI webhook signature tests that only use sandbox secrets for HMAC as `live`

**demo_contract (pytest marker)**:
Demo deploy/exit-gate contract pytest owned by dedicated demo CI jobs (`demo-deploy-contracts` / `demo-e2e`). Excluded from the main `test` job to avoid double-running. See [ADR-040](docs/adr/040-pr-safe-tests-lane.md).
_Avoid_: duplicating these files inside PR-safe Tests “just in case”

**migration_heavy (pytest marker)**:
Seeded Alembic downgrade/upgrade integration tests (`tests/integration/test_migrations.py`). Excluded from PR-safe Tests unless migration paths change; included on merge_group. Structural alembic still covered by `migration-check`. See [ADR-040](docs/adr/040-pr-safe-tests-lane.md).
_Avoid_: treating `migration-check` as a substitute for seeded row assertions on merge_group

**phase_scaffold (pytest marker)**:
Completed Phase 2.5 deploy/doc scaffold contracts. Excluded from PR-safe Tests; run on merge_group only.
_Avoid_: deleting these without a path-filtered or MQ replacement


## Vendor document corpora

**TikTok document corpora**:
Three markdown archives for agent planning and ad-hoc verification — `business_documents/` (TikTok Business API), `academy_documents/` (TikTok Academy; UI/product), `partner_documents/` (TikTok Partner API + webhooks). Bodies live on a **shared local root** outside git: `/Users/macos/Juli-AI-local/tiktok-corpora/{business,academy,partner}_documents/` (not under any worktree). **Layered authority:** curated `docs/integrations/tiktok_api/` and `docs/integrations/tiktok_platform/` remain Juli implementation / code SoT; corpora supply vendor depth, gap-fill, and verification. On conflict, cite both — curated binds code until `api-docs` / `platform-docs` promotes a change. See [ADR-051](docs/adr/051-tiktok-corpora-catalog-retrieval.md).
_Avoid_: dumping full corpora into context, treating raw corpora as code SoT, corpus overrides curated silently, committing corpus bodies to git, Business/Partner for UI copy, Academy for webhook schemas, keeping bodies only under `.worktrees/adhoc/`

**Corpus catalog retrieval**:
v1 agent access — thin per-corpus catalogs from YAML front matter, **committed on `main`** under `docs/integrations/tiktok_corpora/` (e.g. `{business,academy,partner}-catalog.json`); Focus routes catalog → Grep → selective Read of matched pages under the shared local corpus root. Cross-corpus answers search all three catalogs then open selected files. Embedding RAG is out of scope for v1. Regenerate catalogs after crawls; do not commit markdown bodies. Partner **`_raw/` is excluded** from catalogs and Focus Grep defaults (clean markdown only). **Harness wiring:** Focus Context Plan + `docs/integrations/tiktok_corpora/README.md` playbook + catalog regen script — **no** new Cursor skill in v1. **Phase gate:** only **Architect (Planning)** and **Meta** may open corpus catalogs/bodies; **Executor** and **Review** must not — they use curated `docs/integrations/` (and ADRs) only. **Downstream distillate:** Architect/Meta turn raw-page findings into **ADRs and curated docs**; lasting contracts promote into curated docs before implement. Task defaults: Academy → UI/product/seller policy; Business + Partner → webhooks/API/data-model; all three only for cross-surface synthesis or curated gap/conflict. **Missing bodies:** fail soft — catalogs still load for discovery; if a body path is absent, cite catalog metadata + curated docs and state corpus body unavailable; never invent page content. See [ADR-051](docs/adr/051-tiktok-corpora-catalog-retrieval.md).
_Avoid_: RAG, vector store, loading whole documents or whole corpora by default, catalogs only on `Juli-AI-local` with no in-repo index, new `tiktok-corpora` skill unless protocol fails in practice, Executor/Review opening corpus pages, Composer executors ingesting raw corpora, passing raw corpus paths into Executor caches as a substitute for ADRs/docs, hallucinating vendor text when local root is missing, hard-failing all corpus answers when only bodies are absent, indexing Partner `_raw/` duplicates

## Agent runtime (Executor domains)

**Domain executor skill**:
Meta-assigned primary skill under `.cursor/skills/domain/<name>/` — see skill-catalog and `archive/agent-runtime-2026-12:agent-runtime/config/slice-routing.yml`.
_Avoid_: marketplace plugin skills as domain executors

**Integrations domain**:
Executor domain for vendor HTTP clients, inbound webhooks, polling/sync, and analytics backfill. Does **not** own Juli product API routes, scoring/copy, or JWT session auth (**backend**); does **not** own schema/migrations/ETL durability (**data-platform**).
_Avoid_: TikTok domain, overlapping ownership with backend for `/v1/*` routes

**Credential lifecycle**: The automatic care of a TikTok OAuth credential row from provisioning to re-authorization: refresh-ahead beat scanning, lazy refresh at resolution, reactive refresh on a vendor auth error, single-flight locking, and the `needs_reauth` terminal state (ADR-080, amended by ADR-081). _Avoid_: "token management".

**Refresh-ahead window**: The period before access-token expiry (24h) inside which a credential is eligible for renewal, so hot paths never pay refresh latency. One constant (`REFRESH_BUFFER`) serves both the beat's scan predicate and the guard inside the refresh function — two different values there is the defect ADR-081 gap 6 records (ADR-080, corrected by ADR-081).

**needs_reauth**: Terminal credential status set when the refresh chain is unrecoverable (invalid grant / refresh token expired); resolvers fail closed naming the re-OAuth runbook step. Only a human completing OAuth clears it (ADR-080). _Avoid_: "expired credential" (expiry is recoverable; needs_reauth is not).

**Refresh-token rotation**: TikTok returns a *new* refresh token on every refresh and invalidates the old one, so a refresh is a replacement of credential material, not a top-up. Two concurrent refreshes of one row can persist a dead refresh token — an unrecoverable shop — which is why every refresh goes through one guarded door holding a session-level advisory lock and re-reading the row after acquiring it (ADR-081). Distinct from **Credential lifecycle**, which is the surrounding automation.

**`token_expires_at`**: The **access** token's expiry, despite the unqualified name; `refresh_token_expires_at` is the separate, nullable column. It is a *cache of the vendor's opinion* and can be wrong — it may only ever be written from a vendor token response, never synthesized, because a wrong expiry suppresses the refresh that would correct it (ADR-081). _Avoid_: reading it as "the credential expires at".
