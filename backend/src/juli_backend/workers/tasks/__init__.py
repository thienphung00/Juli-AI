"""Celery worker tasks.

Every module defining a task on the beat schedule must be imported here.
celery_app.autodiscover_tasks imports this package, not each module in it, so a
task file that is never imported registers nowhere — beat then dispatches to a
name no worker claims and the schedule silently does nothing.
test_beat_schedule_tasks_are_registered pins this.

Issue #1207: the same trap catches API-dispatched tasks, which that beat test
does not cover. `agent_workflow` was missing here, so `run_agent_workflow` and
`resume_agent_workflow` were never registered and the worker answered
`Received unregistered task ... KeyError` when the API enqueued one.
`test_routed_tasks_are_registered` now pins every task in `task_routes` too.

Issue #2020: `material_analytics_precompute` (enqueued by the webhook material
dispatch) and `shop_quick_scan` were missing here and registered only through
other modules' helper imports. When `mock_analytics_reconcile` was deleted, the
precompute task lost its accidental import and production answered
`KeyError: 'juli_backend.material_analytics_precompute'` on every material
webhook. `test_every_task_module_is_imported_by_the_package` now pins the whole
class: every module here that defines a `@celery_app.task` must be listed below.

Fast track P53 (D62): `product_history` was missing here, so the P23 beat
`product-history-fanout` and the webhook / approval tasks in that module never
registered on a freshly started worker. The beat test passed only because
another test module imported `product_history` first; it now builds the
registry in a fresh interpreter.

Every name below is declared in `__all__` rather than suppressed with
`# noqa: F401` — the imports are for their side effect (Celery task
registration), but the names themselves are this package's public surface,
so declaring them exported is accurate, not a workaround, and ruff's F401
does not fire against a name listed in `__all__`.
"""

from juli_backend.workers.tasks import (
    action_card_refresh,
    agent_workflow,
    bottleneck_signals_backfill,
    businesses_backfill,
    card_change_verification,
    card_events_backfill,
    connector_freshness_alert,
    content_analysis,
    content_runs,
    credential_refresh_beat,
    decisions_backfill,
    impact_reader,
    ingest_rederive,
    material_analytics_precompute,
    ops_audit_retention,
    ops_openai_alert,
    privacy_account_purge,
    processed_events_retention,
    product_history,
    reaper,
    rescore_shop_cards,
    sale_calendar_check,
    sample_shop_reload,
    shop_chain,
    shop_diagnosis,
    shop_ingestion,
    shop_quick_scan,
    shopee_api_pull,
    shopee_credential_refresh,
    shopee_daily_cards,
    shopee_grant_expiry_notice,
    shopee_kpi_daily,
    shopee_layer4_rebuild,
    shopee_reco_refresh,
    stock_alert,
    tiktok_ads_daily,
    tiktok_card_lifecycle,
    tiktok_order_ref_rekey,
    tool_execution,
)

__all__ = [
    "action_card_refresh",
    "agent_workflow",
    "bottleneck_signals_backfill",
    "businesses_backfill",
    "card_change_verification",
    "card_events_backfill",
    "connector_freshness_alert",
    "content_analysis",
    "content_runs",
    "credential_refresh_beat",
    "decisions_backfill",
    "impact_reader",
    "ingest_rederive",
    "material_analytics_precompute",
    "ops_audit_retention",
    "ops_openai_alert",
    "privacy_account_purge",
    "processed_events_retention",
    "product_history",
    "reaper",
    "rescore_shop_cards",
    "sale_calendar_check",
    "sample_shop_reload",
    "shop_chain",
    "shop_diagnosis",
    "shop_ingestion",
    "shop_quick_scan",
    "shopee_api_pull",
    "shopee_credential_refresh",
    "shopee_daily_cards",
    "shopee_grant_expiry_notice",
    "shopee_kpi_daily",
    "shopee_layer4_rebuild",
    "shopee_reco_refresh",
    "stock_alert",
    "tiktok_ads_daily",
    "tiktok_card_lifecycle",
    "tiktok_order_ref_rekey",
    "tool_execution",
]
