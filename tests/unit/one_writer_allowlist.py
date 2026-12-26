"""The one-writer gate's allowlist: tables that still have more than one real writer module.

Read by ``tests/unit/test_one_writer.py`` (GAP-w5-one-writer-test-missing; spec
G-1217-etl-two-platform@v10 ETL-R5, D684 rule 5: one writer module per table). A row names the
table, its real writer files (under ``backend/src/juli_backend/``), why it is allowed and the
ledger item that burns it down. The list is exact and only shrinks: a new writer file on any
table fails the gate, and a row whose writers changed or dropped to one fails as stale.

Counted on the tree by ``scripts/arch/extract.py`` (``checks.tables_with_multiple_real_writers``,
real writers only: the sample-shop reset, the sample-shop seed and build-only factories are
other kinds; migrations, models and tests are not scanned). Each burn-down item is one
architecture.toml component (the table's module) and closes when its rows are gone.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Allow:
    """A table with more than one real writer file, allowed until its item burns it down."""

    table: str
    writers: tuple[str, ...]
    reason: str
    item: str


@dataclass(frozen=True)
class Documented:
    """A write the extractor cannot see (a generic ``model`` parameter) that stays beside the
    table's one writer on purpose. Checked by name: the file must define the function and name
    the model."""

    table: str
    file: str
    function: str
    model: str
    op: str
    reason: str
    item: str


_COMPONENT = "more than one writer module (W5 baseline, w5-r5 t1); burn down to one writer"
_SCOPED = "w5-r5 t1 moves it to its one writer in this batch (D708)"

ALLOWED: tuple[Allow, ...] = (
    Allow(
        "action_cards",
        (
            "services/action_cards/emission_budget.py",
            "services/action_cards/optimize_product_cards.py",
            "services/action_cards/persist.py",
            "services/agent/card_reactivation.py",
            "services/content_cards/emission.py",
            "services/decision_reasons/reasons.py",
            "services/reviewer/create_product_card.py",
            "services/reviewer/create_promotion_card.py",
            "services/shopee_recommendations/result_store.py",
            "services/shopee_recommendations/stale.py",
            "services/shopee_recommendations/store.py",
            "services/tiktok_cards/store.py",
        ),
        _COMPONENT,
        "GAP-one-writer-core",
    ),
    Allow(
        "agent_card_drafts",
        (
            "services/juli_agent_api/cards.py",
            "services/juli_agent_api/runner.py",
        ),
        _COMPONENT,
        "GAP-one-writer-chat",
    ),
    Allow(
        "agent_messages",
        (
            "services/juli_agent_api/chat.py",
            "services/juli_agent_api/events.py",
            "services/juli_agent_api/runner.py",
        ),
        _COMPONENT,
        "GAP-one-writer-chat",
    ),
    Allow(
        "content_analyses",
        (
            "services/content_analysis/pipeline.py",
            "services/content_analysis/uploads.py",
            "workers/tasks/content_analysis.py",
        ),
        _COMPONENT,
        "GAP-one-writer-cards",
    ),
    Allow(
        "ingest_dataset_status",
        (
            "services/ingest/gateway.py",
            "services/ingest/status.py",
        ),
        _COMPONENT,
        "GAP-one-writer-data",
    ),
    Allow(
        "ingest_dedup_epochs",
        (
            "services/etl/order_status_repair.py",
            "services/etl/persistence/ingest/repo.py",
        ),
        _COMPONENT,
        "GAP-one-writer-data",
    ),
    Allow(
        "ingest_raw_payloads",
        (
            "services/ingest/gateway.py",
            "services/ingest/tiktok_canonical.py",
        ),
        _SCOPED,
        "CL-T5-single-writers",
    ),
    Allow(
        "ops.analytics_backfill_partitions",
        (
            "repositories/backfill.py",
            "services/cdp_batch/partition_checkpoints.py",
        ),
        _COMPONENT,
        "GAP-one-writer-core",
    ),
    Allow(
        "order_lines",
        (
            "services/ingest/combo_parent.py",
            "services/ingest/income.py",
            "services/ingest/writers.py",
        ),
        _COMPONENT,
        "GAP-one-writer-shopee",
    ),
    Allow(
        "production_write_audit",
        (
            "services/execution/production_write_resolver.py",
            "services/run_changes/recorder.py",
        ),
        _COMPONENT,
        "GAP-one-writer-core",
    ),
    Allow(
        "run_confirmations",
        (
            "services/agent/runner/conversation_store.py",
            "services/agent_runs/confirmations.py",
        ),
        _COMPONENT,
        "GAP-one-writer-core",
    ),
    Allow(
        "run_measurement_finals",
        (
            "services/content_cards/measurement.py",
            "services/lever_flows/measurement.py",
        ),
        _COMPONENT,
        "GAP-one-writer-shopee",
    ),
    Allow(
        "run_revert_questions",
        (
            "services/run_changes/guardrail.py",
            "services/run_changes/questions.py",
            "services/run_changes/revert.py",
        ),
        _COMPONENT,
        "GAP-one-writer-shopee",
    ),
    Allow(
        "run_write_values",
        (
            "services/execution/production_write.py",
            "services/run_changes/recorder.py",
        ),
        _COMPONENT,
        "GAP-one-writer-shopee",
    ),
    Allow(
        "shop_ingestion_state",
        (
            "repositories/ingestion_state.py",
            "services/privacy/payload_cleanup.py",
        ),
        _COMPONENT,
        "GAP-one-writer-data",
    ),
    Allow(
        "shop_keyword_seeds",
        (
            "services/shop_keywords/roles.py",
            "services/shop_keywords/seeds.py",
        ),
        _COMPONENT,
        "GAP-one-writer-shopee",
    ),
    Allow(
        "shop_proposal_approvals",
        (
            "services/shop_proposals/cycle.py",
            "services/shopee_recommendations/plans.py",
        ),
        _SCOPED,
        "CL-T5-single-writers",
    ),
    Allow(
        "shop_proposals",
        (
            "services/planned_changes/importer.py",
            "services/shop_proposals/cycle.py",
            "services/shop_proposals/measurement.py",
            "services/shopee_recommendations/codes.py",
            "services/shopee_recommendations/executed_plans.py",
            "services/shopee_recommendations/plans.py",
            "services/shopee_recommendations/service.py",
            "services/shopee_recommendations/store.py",
        ),
        _SCOPED,
        "CL-T5-single-writers",
    ),
    Allow(
        "shop_reco_change_sets",
        (
            "services/shopee_recommendations/change_sets.py",
            "services/shopee_recommendations/measure.py",
            "services/shopee_recommendations/running.py",
        ),
        _COMPONENT,
        "GAP-one-writer-shopee",
    ),
    Allow(
        "shop_reco_plan_cards",
        (
            "services/shopee_recommendations/executed_plans.py",
            "services/shopee_recommendations/plans.py",
            "services/shopee_recommendations/service.py",
        ),
        _COMPONENT,
        "GAP-one-writer-shopee",
    ),
    Allow(
        "shop_reco_plans",
        (
            "services/shopee_recommendations/executed_plans.py",
            "services/shopee_recommendations/measure.py",
            "services/shopee_recommendations/plans.py",
            "services/shopee_recommendations/service.py",
        ),
        _COMPONENT,
        "GAP-one-writer-shopee",
    ),
    Allow(
        "shop_rules",
        (
            "domains/stock_alert/services/settings.py",
            "services/planned_changes/import_job.py",
            "services/reviewer/draft_quota.py",
            "services/shop_rules/diag_tunables.py",
            "services/shop_rules/openai_cap.py",
            "services/shop_rules/rules.py",
        ),
        _SCOPED,
        "CL-T5-single-writers",
    ),
    Allow(
        "shopee_connector_state",
        (
            "services/ingest/read_lease.py",
            "services/shopee_recommendations/connector_state.py",
        ),
        _COMPONENT,
        "GAP-one-writer-connector",
    ),
    Allow(
        "shopee_fill_jobs",
        (
            "services/shopee_recommendations/fill_queue.py",
            "services/shopee_recommendations/revert_fill.py",
        ),
        _COMPONENT,
        "GAP-one-writer-connector",
    ),
    Allow(
        "shops",
        (
            "core/security/tiktok_oauth.py",
            "repositories/identity.py",
            "services/ingest/shops.py",
            "services/ops/disconnect.py",
            "services/ops/invites.py",
        ),
        _COMPONENT,
        "GAP-one-writer-core",
    ),
    Allow(
        "silver.orders",
        (
            "repositories/commerce.py",
            "services/etl/order_status_repair.py",
        ),
        _COMPONENT,
        "GAP-one-writer-core",
    ),
    Allow(
        "tool_executions",
        (
            "repositories/workflow.py",
            "services/agent/runner/ledger.py",
        ),
        _COMPONENT,
        "GAP-one-writer-core",
    ),
    Allow(
        "users",
        (
            "repositories/identity.py",
            "services/ops/contract_shops.py",
        ),
        _COMPONENT,
        "GAP-one-writer-core",
    ),
    Allow(
        "workflow_run_events",
        (
            "jobs/tasks/reaper.py",
            "services/agent/events/persisting_sink.py",
            "services/agent/golden_scenarios/replay.py",
            "services/lever_flows/flows.py",
            "workers/tasks/agent_workflow.py",
        ),
        _COMPONENT,
        "GAP-one-writer-core",
    ),
    Allow(
        "workflow_runs",
        (
            "api/routes/agent_runs.py",
            "jobs/tasks/reaper.py",
            "services/agent/approval.py",
            "services/agent/composition.py",
            "services/agent/runner/conversation_store.py",
            "services/agent/write_approval.py",
            "services/agent_runs/confirmations.py",
            "services/content_cards/run_state.py",
            "services/lever_flows/flows.py",
            "services/ops/disconnect.py",
            "services/run_changes/revert.py",
            "services/tiktok_cards/jobs.py",
            "workers/tasks/agent_workflow.py",
        ),
        _COMPONENT,
        "GAP-one-writer-core",
    ),
)

#: D708 ask 3: the privacy purge reduces stored payloads in place (an UPDATE, not a delete).
DOCUMENTED: tuple[Documented, ...] = (
    Documented(
        table="ingest_raw_payloads",
        file="services/privacy/payload_cleanup.py",
        function="_clean_payloads",
        model="IngestRawPayload",
        op="update",
        reason=(
            "privacy purge: reduces each stored payload to its endpoint allowlist in place "
            "(D708 ask 3); the gateway stays the one writer of new rows"
        ),
        item="CL-T5-single-writers",
    ),
)

#: Tables whose one writer another track builds: never more than one real writer meanwhile.
PENDING_WRITER: dict[str, str] = {
    "shop_channel_metrics_daily": "GAP-channel-split-daily-writer",
    "product_channel_metrics_daily": "GAP-channel-split-daily-writer",
}
