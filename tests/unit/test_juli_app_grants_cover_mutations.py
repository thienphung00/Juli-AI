"""Every table the application mutates must grant `juli_app` the verb it uses (#1897).

WHY THIS FILE EXISTS. `run_confirmations` granted `juli_app` only INSERT and
SELECT while `services/agent_runs/confirmations.py` UPDATEs it on every seller
decision. The whole human-in-the-loop write path was dead in production for
three days and no test saw it, because every unit test of that service ran on
SELECT-exempt ground: SQLite, or Postgres as the table owner, for which
Postgres never checks table privileges at all. A grant gap is invisible from
the owner connection by construction, so only a test that runs as the deployed
role can see one. This module is that test, generalised past the one table.

DERIVATION STRATEGY, AND WHY IT IS A REGISTRY *PLUS* A CROSS-CHECK.

A fully static derivation is not sound here. The application's dominant write
idiom is not `update(Model)` -- it is ORM attribute assignment on a row loaded
through a repository method, then `flush()`. Recovering "which table is this
object" in every such case is type inference over the whole package, and a
scanner that silently infers nothing would make this guard vacuous while
staying green. So:

* `GRANT_REQUIRED` is the explicit registry: one entry per (table, privilege)
  the application needs, each pinned to a VERBATIM source line that proves it.
* `test_every_registry_entry_still_names_a_live_call_site` re-reads those
  lines out of the tree. Delete or reword a mutation and the entry fails until
  someone re-justifies or removes it, so the registry cannot rot into fiction.
* `scan_for_mutations` is a real AST scan for the mechanically visible forms
  (`update(M)` / `delete(M)`, attribute assignment on a statically typed row,
  `ShopScopedRepo.upsert`'s natural-key path). Everything it finds must already
  be in the registry, so a NEW mutation of a recognisable shape fails this
  module until its grant is added.
* `test_the_scan_is_not_vacuous` pins the scan against the incident itself, so
  a scanner that regressed to finding nothing cannot pass silently.

The residue is honest: a mutation whose row is typed only through a repository
method the scan cannot resolve is caught by the registry, not by the scan.
`alert_configs` is exactly that shape today. The scan narrows the hole; it does
not close it.

TABLES DELIBERATELY ABSENT. Append-only tables stay ungranted, at least until a
call site proves otherwise: `action_card_approvals`, `alert_history`,
`decision_emission_novelty_ledger`, `impact_readings`, `production_write_audit`,
`recommendations`, `workflow_outcome_records`, `workflow_run_events`,
`workflow_webhook_signals`, `webhook_raw_events`, and the four bronze raw
payload tables. `analytics_kpi_envelopes` is absent for a different reason --
see `KNOWN_TRANSIENT`. DELETE is registered where the code issues one:
`order_price_details`, `order_finance_transactions` and `shop_rules` (W51 N4), and since D481
`source_metrics_daily`, `shop_metrics_daily`, `product_metrics_daily`, `order_lines`,
`order_settlements` and `affiliate_lines` (migration 156), since ETL-B18 `metric_windows` and
`metric_baselines` (migration 162), since ETL-G4 the five agent tables (migration 170), and
since ETL-B4 `bottleneck_signals` (migration 172). Every
DELETE call site
(`delete(...)`, `sa.delete(...)`, `session.delete(...)`) must resolve to its tables
(`scan_delete_sites`) or sit in `DELETE_ALLOWLIST` with a reason, and every registered verb on
an RLS table needs a policy for it (`test_every_required_verb_has_a_matching_policy`).
Writes made as `juli_ops` (the Ops path) live in `OPS_ROLE_REQUIRED`, checked
against that role's grants.

`users` WAS on that list until #1973 and is the one table to have left it. The
verified-email backfill is the first code in this application that writes to an
existing `users` row; migration 065 grants the UPDATE **column-scoped**
(`email`, `display_name`, and `updated_at`, which SQLAlchemy adds to every
UPDATE unasked), so `id` and `phone` remain unwritable by `juli_app`. Had that
grant been missed, the backfill would have raised
`InsufficientPrivilegeError` inside the authentication path -- #1897's incident
again, on every returning seller. This module is what caught it, and
`test_the_users_update_grant_is_column_scoped` is what keeps the grant from
quietly widening to the whole table later.

A COLUMN GRANT IS INVISIBLE TO `role_table_grants`. `_grants` therefore unions
`role_column_grants` in; reading only the table view would have reported the
privilege missing when it is held -- a gate that fails for something untrue,
which is the same defect class in the opposite direction.
"""

from __future__ import annotations

import ast
import functools
from dataclasses import dataclass
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine

from juli_backend.repositories.identity import PRIVACY_COLUMNS
from tests.support.postgres import RUNTIME_ROLE, owner_sync_engine, requires_postgres

REPO_ROOT = Path(__file__).resolve().parents[2]
OPS_ROLE = "juli_ops"
PACKAGE_ROOT = REPO_ROOT / "backend/src/juli_backend"

#: the scans parse the whole package (~15-35 s on a loaded 2-vCPU runner); pytest.ini's 30 s
#: default would kill the first test that builds the shared cache
pytestmark = pytest.mark.timeout(180)


@dataclass(frozen=True)
class MutationSite:
    """One (table, privilege) the application needs, and the line that proves it."""

    schema: str
    table: str
    privilege: str
    path: str
    source_line: str
    why: str

    @property
    def qualified(self) -> tuple[str, str, str]:
        return (self.schema, self.table, self.privilege)


# ---------------------------------------------------------------------------
# The registry. Every entry is a measured call site, not a guess.
# ---------------------------------------------------------------------------

GRANT_REQUIRED: tuple[MutationSite, ...] = (
    # -- the six the #1897 audit found missing -----------------------------
    MutationSite(
        "public",
        "run_confirmations",
        "UPDATE",
        "backend/src/juli_backend/services/agent_runs/confirmations.py",
        "update(RunConfirmation)",
        "every seller approve/decline flips status out of 'pending'",
    ),
    MutationSite(
        "public",
        "shops",
        "UPDATE",
        "backend/src/juli_backend/repositories/identity.py",
        "shop.is_active = False",
        "ShopsRepo.pause_automation deactivates a shop after deauthorization (#354)",
    ),
    # -- #1973: the first mutation of `users` the application has ever had ----
    MutationSite(
        "public",
        "users",
        "UPDATE",
        "backend/src/juli_backend/repositories/identity.py",
        "user.email = email",
        "UsersRepo fills a returning seller's empty email/display_name from the "
        "verified JWT claim (#1973); granted COLUMN-SCOPED by migration 065 -- "
        "`GRANT UPDATE (email, display_name, updated_at)`, so id and phone stay "
        "unwritable",
    ),
    MutationSite(
        "public",
        "graph_edges",
        "UPDATE",
        "backend/src/juli_backend/repositories/graph.py",
        "existing.metadata_json = metadata_json",
        "GraphRepo.upsert_edge refreshes an existing edge's measurements",
    ),
    # -- already granted; registered so the guard covers the whole surface --
    MutationSite(
        "public",
        "workflow_runs",
        "UPDATE",
        "backend/src/juli_backend/services/agent/runner/conversation_store.py",
        "run.status = status.value",
        "every run status/rollup persist (granted by 043)",
    ),
    MutationSite(
        "public",
        "action_cards",
        "UPDATE",
        "backend/src/juli_backend/services/agent/approval.py",
        'card.status = "approved"',
        "the approval lifecycle flip (granted by 043)",
    ),
    MutationSite(
        "public",
        "tool_executions",
        "UPDATE",
        "backend/src/juli_backend/repositories/workflow.py",
        "record.status = status",
        "ToolExecutionsRepo.update_status (granted by 043)",
    ),
    MutationSite(
        "public",
        "tiktok_credentials",
        "UPDATE",
        "backend/src/juli_backend/repositories/tiktok_credentials.py",
        "credential.access_token = encrypt_token(access_token)",
        "token refresh rewrites the stored credential (granted by 043)",
    ),
    MutationSite(
        "public",
        "tiktok_business_grants",
        "UPDATE",
        "backend/src/juli_backend/repositories/tiktok_business.py",
        "grant.status = NEEDS_REAUTH",
        "the daily TikTok ads job marks a grant whose token TikTok rejects (owner Q153; "
        "column grant UPDATE (status, last_error) by 158)",
    ),
    MutationSite(
        "public",
        "shopee_credentials",
        "UPDATE",
        "backend/src/juli_backend/repositories/shopee_credentials.py",
        "grant.refresh_token = encrypt_token(refresh_token)",
        "SAPI-C1: refresh / reconnect / revoke / terms_pending update the grant in place "
        "(granted by 159)",
    ),
    MutationSite(
        "public",
        "tiktok_sync_state",
        "UPDATE",
        "backend/src/juli_backend/repositories/tiktok_credentials.py",
        "row.last_update_time = last_update_time",
        "every incremental-sync cursor advance after the first (granted by 055)",
    ),
    MutationSite(
        "public",
        "production_write_authorizations",
        "UPDATE",
        "backend/src/juli_backend/repositories/production_write.py",
        "authorization.consumed_at = utc_now_naive()",
        "single-use authorizations are consumed and revoked in place (granted by 048)",
    ),
    MutationSite(
        "public",
        "products",
        "UPDATE",
        "backend/src/juli_backend/repositories/commerce.py",
        "update(Product)",
        "ProductsRepo bulk price/status write (granted by 043)",
    ),
    MutationSite(
        "silver",
        "orders",
        "UPDATE",
        "backend/src/juli_backend/repositories/commerce.py",
        "existing.status = value",
        "OrdersRepo upserts by natural key and rewrites the stored status (granted by 043)",
    ),
    MutationSite(
        "ops",
        "analytics_backfill_partitions",
        "UPDATE",
        "backend/src/juli_backend/repositories/backfill.py",
        "row.status = COMPLETE",
        "partition checkpoints advance in place (granted by 043)",
    ),
    MutationSite(
        "gold",
        "kpi_envelopes",
        "UPDATE",
        "backend/src/juli_backend/repositories/analytics.py",
        "envelope.envelope_version = envelope_version",
        "GoldKpiEnvelopesRepo.upsert rewrites the shop's single envelope (granted by 043)",
    ),
    # -- ShopScopedRepo.upsert's natural-key path: `setattr` then `flush` ---
    MutationSite(
        "public",
        "order_items",
        "UPDATE",
        "backend/src/juli_backend/repositories/commerce.py",
        '_lookup_attrs = ("tiktok_order_id", "tiktok_sku_id")',
        "upsert re-applies a re-synced line item (granted by 043)",
    ),
    MutationSite(
        "silver",
        "returns",
        "UPDATE",
        "backend/src/juli_backend/repositories/commerce.py",
        '_lookup_attrs = ("tiktok_return_id",)',
        "upsert re-applies a re-synced return (granted by 043)",
    ),
    MutationSite(
        "public",
        "inventory_items",
        "UPDATE",
        "backend/src/juli_backend/repositories/commerce.py",
        '_lookup_attrs = ("tiktok_sku_id",)',
        "upsert re-applies a re-synced SKU (granted by 043)",
    ),
    MutationSite(
        "public",
        "settlements",
        "UPDATE",
        "backend/src/juli_backend/repositories/commerce.py",
        '_lookup_attrs = ("tiktok_settlement_id",)',
        "upsert re-applies a re-synced settlement (granted by 043)",
    ),
    MutationSite(
        "public",
        "creators",
        "UPDATE",
        "backend/src/juli_backend/repositories/analytics.py",
        '_lookup_attrs = ("tiktok_creator_id",)',
        "upsert re-applies a re-synced creator (granted by 043)",
    ),
    MutationSite(
        "public",
        "livestreams",
        "UPDATE",
        "backend/src/juli_backend/repositories/analytics.py",
        '_lookup_attrs = ("tiktok_livestream_id",)',
        "upsert re-applies a re-synced livestream (granted by 043)",
    ),
    MutationSite(
        "public",
        "analytics_performance_intervals",
        "UPDATE",
        "backend/src/juli_backend/repositories/analytics.py",
        '_lookup_attrs = ("snapshot_key",)',
        "upsert re-applies a re-synced interval snapshot (granted by 043)",
    ),
    MutationSite(
        "public",
        "shop_ingestion_state",
        "UPDATE",
        "backend/src/juli_backend/repositories/ingestion_state.py",
        "state.history_earliest_date = earliest_date",
        "bootstrap phase transitions and history/analytics cursors (granted by 074)",
    ),
    # -- fast track P14-C (migration 081) ------------------------------------
    MutationSite(
        "public",
        "order_cost_fetches",
        "UPDATE",
        "backend/src/juli_backend/services/order_costs/store.py",
        "row.price_attempts = (row.price_attempts or 0) + 1",
        "the per-order fetch state records each read and failed attempt in place "
        "(granted by 081); order_price_details / order_finance_transactions are "
        "replaced by delete + insert and hold no UPDATE",
    ),
    MutationSite(
        "public",
        "content_analyses",
        "UPDATE",
        "backend/src/juli_backend/services/content_analysis/uploads.py",
        "row.received_bytes = storage.append_chunk(conf, row.storage_key, offset, data)",
        "fast track P15: upload progress, then the pipeline's status / result (granted by 082)",
    ),
    # -- ADR-118 (migration 109): the manual cycle ---------------------------
    MutationSite(
        "public",
        "shop_proposals",
        "UPDATE",
        "backend/src/juli_backend/services/shop_proposals/cycle.py",
        "proposal.status = to",
        "a proposal's status moves forward (sent, decided, executed, superseded)",
    ),
    MutationSite(
        "public",
        "shop_proposal_executions",
        "UPDATE",
        "backend/src/juli_backend/services/shop_proposals/cycle.py",
        "execution.verified_at = verified_at",
        "the export read-back verifies an execution once (column grant on verified_*)",
    ),
    # -- ADR-119 (migration 111): the shop's keyword seeds -------------------
    MutationSite(
        "public",
        "shop_keyword_seeds",
        "UPDATE",
        "backend/src/juli_backend/services/shop_keywords/seeds.py",
        "seed.pattern = candidate.pattern",
        "re-generating from the titles refreshes a stored combination's pattern and items",
    ),
    MutationSite(
        "public",
        "shop_keyword_seeds",
        "UPDATE",
        "backend/src/juli_backend/services/shop_keywords/seeds.py",
        "seed.enabled = enabled",
        "the operator keeps or drops one combination",
    ),
    # -- ETL-I2 (migration 163, Q232): a shop's competitor pins and removals --------
    MutationSite(
        "public",
        "shop_competitor_pins",
        "UPDATE",
        "backend/src/juli_backend/features/market/repositories/competitor_pins.py",
        "stmt = stmt.on_conflict_do_update(",
        "Ops sets the same competitor again: pin <-> remove flips in place (granted by 163)",
    ),
    # -- SCA-B1 (migration 165): the Seller Centre advisor tables, one writer file ---
    MutationSite(
        "public",
        "sc_keyword_snapshots",
        "UPDATE",
        "backend/src/juli_backend/repositories/sc_advisor.py",
        "where=ScKeywordSnapshot.collected_at <= stmt.excluded.collected_at,",
        "a same-week Top Từ Khóa re-read updates the keyword row (granted by 165)",
    ),
    MutationSite(
        "public",
        "sc_keyword_snapshots",
        "DELETE",
        "backend/src/juli_backend/repositories/sc_advisor.py",
        "delete(ScKeywordSnapshot).where(ScKeywordSnapshot.id.in_(week.scalar_subquery()))",
        "a same-week Top Từ Khóa re-read replaces the week's keywords per category (165)",
    ),
    MutationSite(
        "public",
        "sc_competitor_matches",
        "DELETE",
        "backend/src/juli_backend/repositories/sc_advisor.py",
        "delete(ScCompetitorMatch).where(ScCompetitorMatch.id.in_(week.scalar_subquery()))",
        "a same-week Cạnh Tranh re-read replaces the product's matches (granted by 165)",
    ),
    # -- P100 (migration 128): the Juli Connector heartbeat and its command queue ----
    MutationSite(
        "public",
        "shopee_connector_state",
        "UPDATE",
        "backend/src/juli_backend/services/shopee_recommendations/connector_state.py",
        "row.updated_at = now",
        "every Connector fill poll refreshes the shop's heartbeat and Seller Centre flag",
    ),
    # -- R7 (migration 135): one state row per computer (ingest token) -------------------------
    MutationSite(
        "public",
        "shopee_connector_token_state",
        "UPDATE",
        "backend/src/juli_backend/services/shopee_recommendations/connector_state.py",
        "target.heartbeat_at = now",
        "each computer's poll refreshes its own heartbeat, version and Seller Centre flag",
    ),
    MutationSite(
        "public",
        "shopee_fill_jobs",
        "UPDATE",
        "backend/src/juli_backend/services/shopee_recommendations/fill_queue.py",
        "update(ShopeeFillJob)",
        "a Connector poll leases the open fill jobs to its token",
    ),
    MutationSite(
        "public",
        "shopee_connector_commands",
        "UPDATE",
        "backend/src/juli_backend/services/shopee_recommendations/connector_state.py",
        "cmd.status, cmd.sent_at = COMMAND_SENT, now",
        "the poll hands a pending Đối chiếu ngay command to the Connector, the ack closes it",
    ),
    # -- P100 Part S (migration 129): the per-variation "Theo dõi" switch -------------------
    MutationSite(
        "public",
        "shopee_sku_tracking",
        "UPDATE",
        "backend/src/juli_backend/domains/stock_alert/services/settings.py",
        "row.tracked = tracked",
        "a member switches a variation's stock alert off or on again",
    ),
    MutationSite(
        "public",
        "shopee_sku_tracking",
        "UPDATE",
        "backend/src/juli_backend/domains/stock_alert/services/settings.py",
        "row.tracked = state",
        "the daily job turns a default-off variation on once it becomes eligible",
    ),
    # -- P90 / P91 (migrations 115-120): tenant-direct tables the Shopee recommendations write ----
    MutationSite(
        "public",
        "order_lines",
        "UPDATE",
        "backend/src/juli_backend/services/ingest/writers.py",
        "update(ShopeeOrderLine)",
        "the affiliate report marks an order line's affiliate flag, KOL and commission; a later "
        "order export refreshes it by upsert",
    ),
    MutationSite(
        "public",
        "affiliate_lines",
        "UPDATE",
        "backend/src/juli_backend/services/ingest/writers.py",
        "stmt.on_conflict_do_update(",
        "a later conversion report moves a stored affiliate line's status, refund and commission "
        "(migration 122, P96)",
    ),
    MutationSite(
        "public",
        "order_settlements",
        "UPDATE",
        "backend/src/juli_backend/services/ingest/income.py",
        "stmt.on_conflict_do_update(",
        "a later income export of the same order replaces the row when it ranks the same or "
        "higher (migration 119)",
    ),
    MutationSite(
        "public",
        "shopee_sim_prior_runs",
        "UPDATE",
        "backend/src/juli_backend/services/shopee_recommendations/store.py",
        ".values(status=SIM_STATUS_SUPERSEDED)",
        "importing a new simulation run supersedes the shop's older active one",
    ),
    MutationSite(
        "public",
        "shopee_reco_calibrations",
        "UPDATE",
        "backend/src/juli_backend/services/shopee_recommendations/store.py",
        "row.computed_at = now",
        "learning refreshes the shop's calibration per change kind and metric",
    ),
    MutationSite(
        "public",
        "shop_proposal_code_counters",
        "UPDATE",
        "backend/src/juli_backend/services/shopee_recommendations/codes.py",
        ".values(last_seq=c.last_seq + 1, updated_at=now)",
        "the next card code of a shop is allocated by bumping its counter",
    ),
    MutationSite(
        "public",
        "decision_cards",
        "UPDATE",
        "backend/src/juli_backend/domains/decisions/writer.py",
        "row.closed_at = (",
        "ETL-R5: the one card writer keeps a card's typed lifecycle markers in step with its "
        "meta (migration 169 grants SELECT, INSERT, UPDATE)",
    ),
    MutationSite(
        "public",
        "decision_plans",
        "UPDATE",
        "backend/src/juli_backend/domains/decisions/writer.py",
        "row.product_windows = dict(plan.product_windows or {})",
        "ETL-R5: the plans service's every plan write is mirrored onto the plan's row "
        "(migration 169 grants SELECT, INSERT, UPDATE)",
    ),
    MutationSite(
        "public",
        "decision_plan_cards",
        "UPDATE",
        "backend/src/juli_backend/domains/decisions/writer.py",
        "card.card_id = c.proposal_id",
        "ETL-R5: the plans service's every plan write is mirrored onto the plan's card rows "
        "(migration 169 grants SELECT, INSERT, UPDATE)",
    ),
    MutationSite(
        "public",
        "shop_reco_plan_counters",
        "UPDATE",
        "backend/src/juli_backend/services/shopee_recommendations/plan_codes.py",
        ".values(last_seq=c.last_seq + 1, updated_at=now)",
        "the next plan code of a shop is allocated by bumping its counter",
    ),
    MutationSite(
        "public",
        "shop_reco_plans",
        "UPDATE",
        "backend/src/juli_backend/services/shopee_recommendations/plans.py",
        "plan.status = PLAN_EXECUTED",
        "a plan becomes executed when its last card is",
    ),
    MutationSite(
        "public",
        "shop_reco_plan_cards",
        "UPDATE",
        "backend/src/juli_backend/services/shopee_recommendations/plans.py",
        "row.removed_at = now",
        "removing a card from the draft plan stamps it (the chosen version and what-if inputs "
        "change in place too)",
    ),
    MutationSite(
        "public",
        "shop_reco_plan_groups",
        "UPDATE",
        "backend/src/juli_backend/services/shopee_recommendations/plan_groups.py",
        "g.status = GROUP_CANCELLED",
        "a group left without a member is cancelled (no DELETE: the row keeps its history)",
    ),
    MutationSite(
        "public",
        "shop_reco_plan_group_members",
        "UPDATE",
        "backend/src/juli_backend/services/shopee_recommendations/plan_groups.py",
        "m.removed_at = now",
        "taking a version out of a group stamps it (a removed member keeps its row)",
    ),
    MutationSite(
        "public",
        "shop_reco_change_sets",
        "UPDATE",
        "backend/src/juli_backend/services/shopee_recommendations/measure.py",
        "cs.status = change_sets.SET_DONE",
        "the measurement closes a change set once its window has been read",
    ),
    MutationSite(
        "public",
        "planned_change_imports",
        "UPDATE",
        "backend/src/juli_backend/services/planned_changes/importer.py",
        "record.summary = {",
        "an applied import file records its per-row outcome after the rows are processed",
    ),
    MutationSite(
        "public",
        "planned_change_refs",
        "UPDATE",
        "backend/src/juli_backend/services/planned_changes/importer.py",
        "ref_row.state = row.state()",
        "a re-imported row updates the state of its external ref",
    ),
    # -- W50c (DEBT P14): grants that predate a registry entry, each matched to its call site.
    #    None of these models lives in models/models.py, which was all the scan read until
    #    W51 N4 widened it; the verbatim line below is the evidence. Tables granted with no
    #    call site are listed in
    #    tests/integration/test_migrations.py::KNOWN_UNJUSTIFIED for an owner revoke.
    MutationSite(
        "public",
        "agent_card_drafts",
        "UPDATE",
        "backend/src/juli_backend/services/juli_agent_api/cards.py",
        "draft.status = DRAFT_SENT",
        "sending or dismissing a chat card draft records the decision on it (granted by 137)",
    ),
    MutationSite(
        "public",
        "agent_conversations",
        "UPDATE",
        "backend/src/juli_backend/services/juli_agent_api/chat.py",
        "conv.updated_at = now",
        "a new question in an existing conversation moves its updated_at (granted by 137)",
    ),
    MutationSite(
        "public",
        "agent_messages",
        "UPDATE",
        "backend/src/juli_backend/services/juli_agent_api/chat.py",
        "update(AgentMessage)",
        "a stale running answer is retired; the runner writes the answer's ending in place "
        "(granted by 137)",
    ),
    MutationSite(
        "public",
        "card_groups",
        "UPDATE",
        "backend/src/juli_backend/services/action_cards/card_groups.py",
        "group.status = GROUP_MEASURED",
        "the measurement stores a group's verdict (granted by 089)",
    ),
    MutationSite(
        "public",
        "card_group_members",
        "UPDATE",
        "backend/src/juli_backend/services/action_cards/card_groups.py",
        "member.released_at = _naive(now)",
        "a control-arm member is released once its hold ends (granted by 089)",
    ),
    MutationSite(
        "public",
        "data_use_consents",
        "UPDATE",
        "backend/src/juli_backend/repositories/consent.py",
        "grant.revoked_at = revoked_at",
        "revoking a consent stamps the open grant (COLUMN grant on revoked_at, migration 103)",
    ),
    MutationSite(
        "public",
        "ingest_dataset_status",
        "UPDATE",
        "backend/src/juli_backend/services/ingest/gateway.py",
        'stmt.on_conflict_do_update(index_elements=["shop_id", "platform", "dataset"], set_=set_)',
        "every ingest post moves the dataset's last_* status (granted by 088)",
    ),
    MutationSite(
        "public",
        "ingest_raw_payloads",
        "UPDATE",
        "backend/src/juli_backend/services/ingest/gateway.py",
        "update(IngestRawPayload)",
        "a duplicate settling post moves captured_at forward on its own shop's raw payload "
        "(COLUMN grant on captured_at + shop-scoped UPDATE policy, migration 152)",
    ),
    MutationSite(
        "public",
        "ingest_pairing_codes",
        "UPDATE",
        "backend/src/juli_backend/services/ingest/pairing.py",
        "update(IngestPairingCode)",
        "redeeming a pairing code marks it used (granted by 088)",
    ),
    MutationSite(
        "public",
        "ingest_tokens",
        "UPDATE",
        "backend/src/juli_backend/services/ingest/pairing.py",
        "update(IngestToken)",
        "token rotation, revocation, supersession and last use (granted by 088)",
    ),
    MutationSite(
        "public",
        "lever_calibrations",
        "UPDATE",
        "backend/src/juli_backend/services/lever_flows/measurement.py",
        "row.coefficient = after",
        "each measured reading moves the shop's lever coefficient (granted by 080)",
    ),
    MutationSite(
        "public",
        "run_lever_flows",
        "UPDATE",
        "backend/src/juli_backend/services/lever_flows/flows.py",
        "flow.updated_at = _now()",
        "the lever flow driver advances a run's flow in place (granted by 080)",
    ),
    MutationSite(
        "public",
        "run_lever_photos",
        "UPDATE",
        "backend/src/juli_backend/services/lever_flows/photos.py",
        "update(RunLeverPhoto)",
        "the uploaded after-photo records its TikTok uri (granted by 080)",
    ),
    MutationSite(
        "public",
        "run_revert_questions",
        "UPDATE",
        "backend/src/juli_backend/services/run_changes/questions.py",
        "question.status = QUESTION_DISMISSED",
        "the seller dismisses a revert question (granted by 078)",
    ),
    MutationSite(
        "public",
        "shop_rules",
        "UPDATE",
        "backend/src/juli_backend/services/shop_rules/rules.py",
        "row.value = normalised",
        "setting a rule that already has a value replaces it (granted by 078)",
    ),
    MutationSite(
        "public",
        "shop_diagnosis_reports",
        "UPDATE",
        "backend/src/juli_backend/repositories/shop_diagnosis.py",
        "row.report = report",
        "a rebuilt report replaces the one of the same shop, end date and ranking (granted by 076)",
    ),
    MutationSite(
        "public",
        "shop_metric_rankings",
        "UPDATE",
        "backend/src/juli_backend/repositories/shop_diagnosis.py",
        "row.ranking = ranking",
        "a rebuilt ranking replaces the one of the same key (granted by 077)",
    ),
    MutationSite(
        "public",
        "shop_daily_streams",
        "UPDATE",
        "backend/src/juli_backend/services/shop_diagnosis_daily/compact.py",
        'await _upsert(session, ShopDailyStream, ("shop_id", "stream", "day"), stream_rows)',
        "report days are upserted on (shop, stream, day) (granted by 085)",
    ),
    MutationSite(
        "public",
        "shop_daily_products",
        "UPDATE",
        "backend/src/juli_backend/services/shop_diagnosis_daily/compact.py",
        'session, ShopDailyProduct, ("shop_id", "stream", "product_id", "day"), product_rows',
        "report days are upserted on (shop, stream, product, day) (granted by 085)",
    ),
    MutationSite(
        "public",
        "promotion_activities",
        "UPDATE",
        "backend/src/juli_backend/services/product_history/promotions.py",
        "row.refreshed_at = now",
        "upsert_activity refreshes a stored promotion activity (granted by 087)",
    ),
    MutationSite(
        "public",
        "promotion_activity_products",
        "UPDATE",
        "backend/src/juli_backend/services/product_history/promotions.py",
        'row.activity_price = entry["price"]',
        "a re-read activity refreshes or removes its product rows (granted by 087)",
    ),
    MutationSite(
        "public",
        "platform_daily_metrics",
        "UPDATE",
        "backend/src/juli_backend/services/ingest/gateway.py",
        "PlatformDailyMetric,\n        _KEY_COLUMNS,\n        values,\n        merge_extra=True,",
        "the ranked ingest upsert (on_conflict_do_update; extra merged on every stream, D560 + "
        "t6a S1 ruling 2026-12-30) (granted by 088)",
    ),
    MutationSite(
        "public",
        "platform_period_metrics",
        "UPDATE",
        "backend/src/juli_backend/services/ingest/gateway.py",
        "            PlatformPeriodMetric,\n            _PERIOD_KEY_COLUMNS,",
        "the ranked ingest upsert of period rows (granted by 108)",
    ),
    MutationSite(
        "public",
        "platform_items",
        "UPDATE",
        "backend/src/juli_backend/services/ingest/gateway.py",
        "stmt = insert(PlatformItem).values(values[start : start + UPSERT_CHUNK])",
        "_upsert_items refreshes names / SKU / status and widens the seen range (granted by 108)",
    ),
    MutationSite(
        "public",
        "platform_product_flags",
        "UPDATE",
        "backend/src/juli_backend/services/ingest/gateway.py",
        "await _upsert(session, PlatformProductFlag, _FLAG_KEY_COLUMNS, flags, merge_extra=True)",
        "the ranked ingest upsert of product flags (granted by 108)",
    ),
    MutationSite(
        "public",
        "platform_promotions",
        "UPDATE",
        "backend/src/juli_backend/services/ingest/gateway.py",
        "session, PlatformPromotion, _PROMOTION_KEY_COLUMNS, promotions, merge_extra=True",
        "the ranked ingest upsert of promotions, extra merged key by key (granted by 108)",
    ),
    MutationSite(
        "public",
        "platform_item_snapshots",
        "UPDATE",
        "backend/src/juli_backend/services/ingest/writers.py",
        "update(PlatformItemSnapshot)",
        "an unchanged re-read confirms the stored snapshot (COLUMN grant on last_confirmed_at, "
        "migration 142)",
    ),
    MutationSite(
        "public",
        "shop_metrics_daily",
        "UPDATE",
        "backend/src/juli_backend/services/shopee_analytics/materialize.py",
        'session, ShopeeShopMetricsDaily, [rows.shop], ("shop_id", "day", "order_type")',
        "rebuild_days upserts the stored shop day (granted by 123, renamed by 134)",
    ),
    MutationSite(
        "public",
        "product_metrics_daily",
        "UPDATE",
        "backend/src/juli_backend/services/shopee_analytics/materialize.py",
        '("shop_id", "day", "order_type", "item_id"),',
        "rebuild_days upserts the stored product days (granted by 123, renamed by 134)",
    ),
    MutationSite(
        "public",
        "source_metrics_daily",
        "UPDATE",
        "backend/src/juli_backend/services/shopee_analytics/materialize.py",
        'session, t, items, ("shop_id", "day", "item_id", "source"), t.item_id.is_not(None)',
        "rebuild_days upserts the stored source rows (granted by 123, renamed by 134)",
    ),
    MutationSite(
        "public",
        "source_metrics_daily",
        "DELETE",
        "backend/src/juli_backend/services/shopee_analytics/materialize.py",
        "delete(t).where(",
        "W3.1: a TikTok day without A-34 blocks drops the source rows an earlier build stored "
        "(granted by 156)",
    ),
    # -- GAP-channel-split-daily-writer (v10 §6.7): the channel tables' one writer ------------
    MutationSite(
        "public",
        "shop_channel_metrics_daily",
        "DELETE",
        "backend/src/juli_backend/services/shopee_analytics/materialize.py",
        "delete(ShopChannelMetricsDaily).where(shop_ch.shop_id == shop_id, shop_ch.day == day)",
        "a rebuilt day replaces its channel cells (an empty or unknown cell is removed); "
        "granted, with its FOR DELETE policy, by 140",
    ),
    MutationSite(
        "public",
        "product_channel_metrics_daily",
        "DELETE",
        "backend/src/juli_backend/services/shopee_analytics/materialize.py",
        "delete(ProductChannelMetricsDaily).where(",
        "a rebuilt day replaces its product channel cells; granted, with its FOR DELETE "
        "policy, by 140",
    ),
    MutationSite(
        "public",
        "shop_metrics_daily",
        "DELETE",
        "backend/src/juli_backend/services/shopee_analytics/materialize.py",
        "await session.execute(delete(model).where(model.shop_id == shop_id, model.day.in_(days)))",
        "D481: _clear_days, a failed rule-change rebuild removes the stale days (granted by 156)",
    ),
    MutationSite(
        "public",
        "product_metrics_daily",
        "DELETE",
        "backend/src/juli_backend/services/shopee_analytics/materialize.py",
        "await session.execute(delete(model).where(model.shop_id == shop_id, model.day.in_(days)))",
        "D481: _clear_days, a failed rule-change rebuild removes the stale days (granted by 156)",
    ),
    MutationSite(
        "public",
        "metric_windows",
        "DELETE",
        "backend/src/juli_backend/repositories/metric_windows.py",
        "delete(MetricWindow).where(",
        "ETL-B18: replace_windows / clear_shop rewrite a shop's windows (granted by 162)",
    ),
    MutationSite(
        "public",
        "metric_baselines",
        "DELETE",
        "backend/src/juli_backend/repositories/metric_windows.py",
        "delete(MetricBaseline).where(",
        "ETL-B18: replace_baselines / clear_shop rewrite a shop's baselines (granted by 162)",
    ),
    MutationSite(
        "public",
        "basket_mix_daily",
        "DELETE",
        "backend/src/juli_backend/domains/agent_tables/repository.py",
        "delete(BasketMixDaily).where(",
        "ETL-G4: clear_shop rewrites a shop's agent tables (granted by 170)",
    ),
    MutationSite(
        "public",
        "order_value_bands_daily",
        "DELETE",
        "backend/src/juli_backend/domains/agent_tables/repository.py",
        "delete(OrderValueBandDaily).where(",
        "ETL-G4: clear_shop rewrites a shop's agent tables (granted by 170)",
    ),
    MutationSite(
        "public",
        "product_pairs_daily",
        "DELETE",
        "backend/src/juli_backend/domains/agent_tables/repository.py",
        "delete(ProductPairDaily).where(",
        "ETL-G4: clear_shop rewrites a shop's agent tables (granted by 170)",
    ),
    MutationSite(
        "public",
        "sales_by_hour_daily",
        "DELETE",
        "backend/src/juli_backend/domains/agent_tables/repository.py",
        "delete(SalesByHourDaily).where(",
        "ETL-G4: clear_shop rewrites a shop's agent tables (granted by 170)",
    ),
    MutationSite(
        "public",
        "pack_prices_daily",
        "DELETE",
        "backend/src/juli_backend/domains/agent_tables/repository.py",
        "delete(PackPriceDaily).where(",
        "ETL-G4: clear_shop rewrites a shop's agent tables (granted by 170)",
    ),
    MutationSite(
        "public",
        "bottleneck_signals",
        "DELETE",
        "backend/src/juli_backend/repositories/bottleneck_signals.py",
        "delete(BottleneckSignal).where(",
        "ETL-B4: replace rewrites one shop, window and end day of the result (granted by 172)",
    ),
    MutationSite(
        "public",
        "order_lines",
        "DELETE",
        "backend/src/juli_backend/services/ingest/tiktok_order_ref_rekey.py",
        "delete(model).where(model.id.in_(drop))",
        "D481: _rekey_table drops a raw-keyed twin of a hashed row (granted by 156)",
    ),
    MutationSite(
        "public",
        "order_settlements",
        "DELETE",
        "backend/src/juli_backend/services/ingest/tiktok_order_ref_rekey.py",
        "delete(model).where(model.id.in_(drop))",
        "D481: _rekey_table drops a raw-keyed twin of a hashed row (granted by 156)",
    ),
    MutationSite(
        "public",
        "affiliate_lines",
        "DELETE",
        "backend/src/juli_backend/services/ingest/tiktok_order_ref_rekey.py",
        "delete(model).where(model.id.in_(drop))",
        "D481: _rekey_table drops a raw-keyed twin of a hashed row (granted by 156)",
    ),
    # -- W51 N4: DELETEs the widened scan found (models outside models/models.py) --
    MutationSite(
        "public",
        "order_price_details",
        "DELETE",
        "backend/src/juli_backend/services/order_costs/store.py",
        "delete(OrderPriceDetail)",
        "replace_price_rows swaps an order's price rows for the fresh parse (granted by 081)",
    ),
    MutationSite(
        "public",
        "order_finance_transactions",
        "DELETE",
        "backend/src/juli_backend/services/order_costs/store.py",
        "delete(OrderFinanceTransaction)",
        "replace_finance_rows swaps an order's finance rows for the fresh parse (granted by 081)",
    ),
    MutationSite(
        "public",
        "shop_rules",
        "DELETE",
        "backend/src/juli_backend/services/shop_rules/rules.py",
        "delete(ShopRule)",
        "release_internal_rule gives a reviewer draft attempt back when no model call was made "
        "(draft_quota.release; rules.py is the one writer, w5-r5 t1) (granted by 078)",
    ),
    MutationSite(
        "public",
        "sku_metrics_daily",
        "UPDATE",
        "backend/src/juli_backend/services/ingest/writers.py",
        "_upsert_silver(session, SkuMetricsDaily, _SKU_KEY, values, merge_extra=True)",
        "R0 silver ranked ingest upsert (on_conflict_do_update) (granted by 154)",
    ),
    MutationSite(
        "public",
        "ads_keyword_metrics_daily",
        "UPDATE",
        "backend/src/juli_backend/services/ingest/writers.py",
        "_upsert_silver(session, AdsKeywordMetricsDaily, _KEYWORD_DAY_KEY, values)",
        "R0 silver ranked ingest upsert (on_conflict_do_update) (granted by 154)",
    ),
    MutationSite(
        "public",
        "ads_keyword_settings",
        "UPDATE",
        "backend/src/juli_backend/services/ingest/writers.py",
        "_upsert_silver(session, AdsKeywordSetting, _KEYWORD_SETTING_KEY, values)",
        "R0 silver ranked ingest upsert (on_conflict_do_update) (granted by 154)",
    ),
)

#: Scan hits that are provably NOT database writes. Each is pinned to its
#: source line for the same anti-rot reason as `GRANT_REQUIRED`, and each needs
#: a reason a reader can check, not an assertion that it is fine.
KNOWN_TRANSIENT: tuple[MutationSite, ...] = (
    MutationSite(
        "public",
        "analytics_kpi_envelopes",
        "UPDATE",
        "backend/src/juli_backend/repositories/analytics.py",
        "envelope.computed_at = computed_at",
        "post-#606 the legacy envelope is a VIEW OBJECT built by "
        "_gold_to_legacy_envelope and never added to a session; the durable "
        "write goes to gold.kpi_envelopes, which is registered above",
    ),
)

#: Writes that only an operator command makes, on the migration OWNER connection
#: (``DATABASE_DIRECT_URL``), never as ``juli_app``. They need no grant -- the
#: append-only tables stay ungranted by design (see the module docstring) -- so they
#: are tolerated here and kept out of ``tables_requiring``.
OWNER_CONNECTION_ONLY: tuple[MutationSite, ...] = (
    MutationSite(
        "public",
        "webhook_raw_events",
        "UPDATE",
        "backend/src/juli_backend/services/privacy/payload_cleanup.py",
        "row.raw_body = body",
        "D16 operator clean-up (payload_cleanup, owner connection): reduces archived "
        "deliveries to the webhook allowlist and scrubs event ids; juli_app keeps "
        "INSERT + SELECT only",
    ),
)

#: Writes made under ``SET LOCAL ROLE juli_ops`` (``services/ops/access.ops_role``), the
#: Ops path. ``juli_app`` holds no grant on these tables by design (RLS on, the only
#: policy ``TO juli_ops``), so they stay out of ``tables_requiring``; instead
#: `test_every_ops_mutation_holds_its_juli_ops_grant` checks ``juli_ops`` holds each verb
#: and ``juli_app`` does not. Found when the scan was widened past ``models/models.py``
#: (W51 N4); every enclosing function runs inside ``ops_role``.
OPS_ROLE_REQUIRED: tuple[MutationSite, ...] = (
    # SCA-B1 (migration 165): a shared competitor listing is rewritten on a detail-hash change
    MutationSite(
        "public",
        "sc_competitor_products",
        "UPDATE",
        "backend/src/juli_backend/repositories/sc_advisor.py",
        "where=ScCompetitorProduct.detail_hash != stmt.excluded.detail_hash,",
        "Cạnh Tranh shows a competitor listing with a new title or image (D565, granted by 165)",
    ),
    MutationSite(
        "public",
        "market_product_groups",
        "DELETE",
        "backend/src/juli_backend/features/market/services/market_gold.py",
        "delete(MarketProductGroup).where(",
        "ETL-I3 (migration 166): a rebuilt day drops its stale group_keys inside ops_role",
    ),
    MutationSite(
        "public",
        "market_keyword_demand",
        "DELETE",
        "backend/src/juli_backend/features/market/services/market_gold.py",
        "delete(MarketKeywordDemand).where(",
        "ETL-I3 (migration 166): a rebuilt day drops its stale keywords inside ops_role",
    ),
    MutationSite(
        "public",
        "market_category_bands",
        "DELETE",
        "backend/src/juli_backend/features/market/services/market_gold.py",
        "delete(MarketCategoryBand).where(",
        "ETL-I3 (migration 166): a rebuilt day drops its stale category_leafs inside ops_role",
    ),
    MutationSite(
        "public",
        "business_invites",
        "UPDATE",
        "backend/src/juli_backend/services/businesses/service.py",
        "update(BusinessInvite)",
        "a new business invite revokes the address's open one",
    ),
    MutationSite(
        "public",
        "business_members",
        "UPDATE",
        "backend/src/juli_backend/services/businesses/service.py",
        "target.removed_at = moment",
        "removing a member stamps the row; ownership transfer flips roles",
    ),
    MutationSite(
        "public",
        "kpi_contracts",
        "UPDATE",
        "backend/src/juli_backend/services/shopee_kpi/contracts.py",
        "current.status = CONTRACT_SUPERSEDED",
        "a new contract version supersedes the current one",
    ),
    MutationSite(
        "public",
        "market_keyword_metrics",
        "UPDATE",
        "backend/src/juli_backend/features/market/services/keywords/metrics.py",
        "target.volume = row.volume",
        "a re-collected keyword refreshes its stored metrics",
    ),
    MutationSite(
        "public",
        "ops_audit_log",
        "UPDATE",
        "backend/src/juli_backend/services/ops/audit.py",
        "previous.merged_count = (previous.merged_count or 1) + 1",
        "a repeated config edit merges into the previous audit row",
    ),
    MutationSite(
        "public",
        "ops_audit_log",
        "DELETE",
        "backend/src/juli_backend/services/ops/audit.py",
        "delete(OpsAuditLog).where(expired)",
        "purge_expired applies the D27.4 retention",
    ),
    MutationSite(
        "public",
        "ops_reviewer_accounts",
        "UPDATE",
        "backend/src/juli_backend/services/reviewer/accounts.py",
        "update(OpsReviewerAccount)",
        "sign-in claim, renew, retire and revoke of a reviewer account",
    ),
    MutationSite(
        "public",
        "ops_shop_invites",
        "UPDATE",
        "backend/src/juli_backend/services/ops/invites.py",
        "update(OpsShopInvite)",
        "a new shop invite revokes the address's open one",
    ),
    MutationSite(
        "public",
        "ops_shop_settings",
        "UPDATE",
        "backend/src/juli_backend/services/ops/settings.py",
        "row.stage = stage",
        "Ops edits a shop's settings",
    ),
    MutationSite(
        "public",
        "ops_sim_scenarios",
        "UPDATE",
        "backend/src/juli_backend/services/ops/scenarios.py",
        "update(OpsSimScenario)",
        "editing a scenario, and clearing the old target",
    ),
    MutationSite(
        "public",
        "ops_sim_scenarios",
        "DELETE",
        "backend/src/juli_backend/services/ops/scenarios.py",
        "await session.delete(row)",
        "delete_scenario removes one scenario inside ops_role (found by the D481 DELETE scan)",
    ),
    MutationSite(
        "public",
        "ops_staff",
        "UPDATE",
        "backend/src/juli_backend/services/ops/staff.py",
        "row.role = role",
        "Ops staff role/active edits and first sign-in binding",
    ),
    MutationSite(
        "public",
        "ops_system_settings",
        "UPDATE",
        "backend/src/juli_backend/services/ops/system_cap.py",
        "row.updated_by = actor_email",
        "Ops rewrites a system setting",
    ),
    MutationSite(
        "public",
        "trial_signups",
        "UPDATE",
        "backend/src/juli_backend/services/trial_signups.py",
        "row.handled_by = actor.email",
        "Ops marks a trial signup handled",
    ),
)

_TOLERATED = {
    site.qualified
    for site in (*GRANT_REQUIRED, *KNOWN_TRANSIENT, *OWNER_CONNECTION_ONLY, *OPS_ROLE_REQUIRED)
}


@dataclass(frozen=True)
class DeleteParam:
    """A ``delete(<param>)`` whose model arrives as a function parameter (D481).

    ``source`` names a module-level tuple literal in the same file; every caller passes one of
    the model classes written in it. The scan reads that literal, so the documented table set
    cannot drift from the code."""

    path: str
    function: str
    param: str
    source: str
    why: str


DELETE_PARAMS: tuple[DeleteParam, ...] = (
    DeleteParam(
        "backend/src/juli_backend/services/ingest/tiktok_order_ref_rekey.py",
        "_rekey_table",
        "model",
        "TABLES",
        "rekey_orders and rekey_shop call it once per (model, extra) in TABLES",
    ),
    DeleteParam(
        "backend/src/juli_backend/domains/agent_tables/repository.py",
        "_replace",
        "model",
        "WRITTEN",
        "ETL-G4: replace_days calls it once per agent table, each the model of a WRITTEN row",
    ),
)


@dataclass(frozen=True)
class DeleteAllowed:
    """A DELETE call site the scan cannot resolve that never runs as ``juli_app``."""

    path: str
    source_line: str
    why: str


#: Only for sites that never run as ``juli_app`` (ops role, owner DSN, SECURITY DEFINER). A
#: ``juli_app`` site must resolve to a table instead, so its grant and policy are checked.
DELETE_ALLOWLIST: tuple[DeleteAllowed, ...] = (
    DeleteAllowed(
        "backend/src/juli_backend/services/sample_shop/reset.py",
        "return sa.delete(t).where(t.c.shop_id == shop_id)",
        "owner DSN: wipe runs from scripts/sample_shop on DATABASE_DIRECT_URL (or SQLite); the "
        "nightly reload calls the SECURITY DEFINER sample_shop_replace_generated (150) instead",
    ),
    DeleteAllowed(
        "backend/src/juli_backend/services/sample_shop/reset.py",
        "return sa.delete(child).where(target.in_(keys))",
        "owner DSN: the FK-child half of the same wipe plan, same connection as above",
    ),
)


def tables_requiring(privilege: str, *, schema: str = "public") -> frozenset[str]:
    """The tables `GRANT_REQUIRED` justifies for `privilege` in `schema`.

    THE ONE AUTHORITY, and the reason it is a function rather than a constant.
    `tests/integration/test_migrations.py` reads this instead of keeping a list
    of its own, so the two guards cannot drift apart: this module asserts that
    every table the code mutates HOLDS the privilege, and that one asserts that
    no table HOLDS a privilege the code does not need. Over one list those are
    the two halves of an equality; over two hand-copied lists they are two
    opinions, and the stale one wins silently -- which is precisely what
    happened, since `test_juli_app_public_tables_have_select_insert` pinned
    `public.shops` at SELECT+INSERT and would have gone on pinning the broken
    state that made every confirmation decision impossible (#1897).
    """
    return frozenset(
        site.table
        for site in GRANT_REQUIRED
        if site.schema == schema and site.privilege == privilege
    )


#: Method-call receivers whose result is one mapped row, used to type a name
#: bound from a `select(Model)` statement variable.
_ROW_HELPERS = frozenset(
    {
        "_one_or_none",
        "_all",
        "_add",
        "execute",
        "first",
        "one",
        "one_or_none",
        "scalar",
        "scalar_one",
        "scalar_one_or_none",
        "scalars",
    }
)


# ---------------------------------------------------------------------------
# The scan.
# ---------------------------------------------------------------------------


@functools.cache
def model_tables() -> dict[str, tuple[str, str]]:
    """`{ORM class name: (schema, table)}` for every mapped class in the package.

    Discovered, not listed: any module under `PACKAGE_ROOT` (migrations aside)
    that defines a class with a constant `__tablename__` counts. Reading only
    `models/models.py` hid every model in `models/agent_chat.py`,
    `models/platform_data.py`, `models/shopee_metrics.py`, the ingest ledgers
    and the rest, so their mutations never reached the cross-check (W51 N4).
    A class name mapped to two different tables would make the name-based scan
    attribute mutations to the wrong table, so that fails here instead.
    """
    mapping: dict[str, tuple[str, str]] = {}
    origin: dict[str, Path] = {}
    for path in _source_files():
        for name, qualified in _module_tables(_parsed_sources()[path][0]):
            if name in mapping and mapping[name] != qualified:
                raise AssertionError(
                    f"two mapped classes named {name}: {origin[name]} -> {mapping[name]} and "
                    f"{path} -> {qualified}; the scan resolves models by name, so rename one"
                )
            mapping[name] = qualified
            origin[name] = path
    return mapping


def _module_tables(tree: ast.Module) -> list[tuple[str, tuple[str, str]]]:
    """`(class name, (schema, table))` for each top-level mapped class in one module."""
    out: list[tuple[str, tuple[str, str]]] = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        table, schema = None, "public"
        for stmt in node.body:
            if isinstance(stmt, ast.Assign):
                names = {t.id for t in stmt.targets if isinstance(t, ast.Name)}
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                names = {stmt.target.id}
            else:
                continue
            if stmt.value is None:
                continue
            if "__tablename__" in names and isinstance(stmt.value, ast.Constant):
                table = str(stmt.value.value)
            if "__table_args__" in names:
                for key, value in zip(*_dict_items(stmt.value), strict=True):
                    if key == "schema":
                        schema = value
        if table is not None:
            out.append((node.name, (schema, table)))
    return out


def _dict_items(node: ast.expr) -> tuple[list[str], list[str]]:
    """Constant string keys and values of any dict literal inside `node`."""
    keys: list[str] = []
    values: list[str] = []
    for sub in ast.walk(node):
        if not isinstance(sub, ast.Dict):
            continue
        for key, value in zip(sub.keys, sub.values, strict=True):
            if (
                isinstance(key, ast.Constant)
                and isinstance(key.value, str)
                and isinstance(value, ast.Constant)
                and isinstance(value.value, str)
            ):
                keys.append(key.value)
                values.append(value.value)
    return keys, values


def _annotated_model(node: ast.expr | None, models: frozenset[str]) -> str | None:
    """The one model class named anywhere in an annotation, if there is exactly one."""
    if node is None:
        return None
    named = {sub.id for sub in ast.walk(node) if isinstance(sub, ast.Name) and sub.id in models}
    return named.pop() if len(named) == 1 else None


class ReturnTypes:
    """Which model, if any, a call returns -- by owning class, then by name.

    `by_class` is exact: `self.get(...)` inside `ToolExecutionsRepo` is that
    class's own `get`. `by_name` is the fallback for a call on some other
    receiver, and it DROPS any name two classes define with two different row
    types. `get` is the case that matters: `UsersRepo.get -> User` and
    `ToolExecutionsRepo.get -> ToolExecution` make the bare name useless, and
    guessing one of them attributed `order.status = SHIPPED` to
    `tool_executions`. A wrong table here is worse than a missing one.
    """

    def __init__(self, trees: list[ast.Module], models: frozenset[str]) -> None:
        self.by_class: dict[tuple[str, str], str] = {}
        seen: dict[str, str | None] = {}
        for tree in trees:
            for owner, fn in _functions_with_owner(tree):
                model = _annotated_model(fn.returns, models)
                if model is None:
                    continue
                if owner is not None:
                    self.by_class[(owner, fn.name)] = model
                seen[fn.name] = None if seen.get(fn.name, model) != model else model
        self.by_name = {name: model for name, model in seen.items() if model is not None}

    def resolve(self, call: ast.Call, owner: str | None) -> str | None:
        func = call.func
        if (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id == "self"
            and owner is not None
        ):
            return self.by_class.get((owner, func.attr))
        if isinstance(func, ast.Attribute):
            return self.by_name.get(func.attr)
        if isinstance(func, ast.Name):
            return self.by_name.get(func.id)
        return None


def _functions_with_owner(
    tree: ast.Module,
) -> list[tuple[str | None, ast.FunctionDef | ast.AsyncFunctionDef]]:
    """Every function in the module, paired with the class that defines it."""
    out: list[tuple[str | None, ast.FunctionDef | ast.AsyncFunctionDef]] = []

    def walk(node: ast.AST, owner: str | None) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                walk(child, child.name)
            elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                out.append((owner, child))
                walk(child, owner)
            else:
                walk(child, owner)

    walk(tree, None)
    return out


@functools.cache
def _parsed_sources() -> dict[Path, tuple[ast.Module, list[str]]]:
    """Every package source file parsed once per run, shared by the UPDATE and DELETE scans."""
    out: dict[Path, tuple[ast.Module, list[str]]] = {}
    for path in _source_files():
        source = path.read_text(encoding="utf-8")
        out[path] = (ast.parse(source), source.splitlines())
    return out


@functools.cache
def _return_types() -> ReturnTypes:
    trees = [tree for tree, _ in _parsed_sources().values()]
    return ReturnTypes(trees, frozenset(model_tables()))


def _source_files() -> list[Path]:
    return sorted(p for p in PACKAGE_ROOT.rglob("*.py") if "migrations" not in p.parts)


@functools.cache
def scan_for_mutations() -> dict[tuple[str, str, str], list[str]]:
    """`{(schema, table, verb): ["path:line  source"]}` for the visible mutations."""
    models = model_tables()
    names = frozenset(models)
    trees = {path: tree for path, (tree, _) in _parsed_sources().items()}
    returns = _return_types()

    found: dict[tuple[str, str, str], list[str]] = {}

    for path, tree in trees.items():
        lines = _parsed_sources()[path][1]
        rel = path.relative_to(REPO_ROOT)

        def record(model: str, verb: str, lineno: int, rel=rel, lines=lines) -> None:
            schema, table = models[model]
            found.setdefault((schema, table, verb), []).append(
                f"{rel}:{lineno}  {lines[lineno - 1].strip()}"
            )

        _scan_module(tree, names, returns, record)
    return found


def _scan_module(
    tree: ast.Module,
    names: frozenset[str],
    returns: ReturnTypes,
    record,
) -> None:
    # 1. `update(Model)` / `delete(Model)` -- the unambiguous form.
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in {"update", "delete"}
            and node.args
            and isinstance(node.args[0], ast.Name)
            and node.args[0].id in names
        ):
            record(node.args[0].id, node.func.id.upper(), node.lineno)

    # 2. `ShopScopedRepo.upsert`'s natural-key path: `setattr(existing, ...)`
    #    then `flush()`, inside `_base._apply_if_newer`. A repository declaring
    #    `_lookup_attrs` therefore UPDATEs its `_model`'s table.
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        model, has_lookup, lookup_line = None, False, node.lineno
        for stmt in node.body:
            if not isinstance(stmt, ast.Assign):
                continue
            targets = {t.id for t in stmt.targets if isinstance(t, ast.Name)}
            if "_model" in targets and isinstance(stmt.value, ast.Name):
                model = stmt.value.id
            if "_lookup_attrs" in targets and isinstance(stmt.value, ast.Tuple):
                has_lookup = bool(stmt.value.elts)
                lookup_line = stmt.lineno
        if model in names and has_lookup:
            record(model, "UPDATE", lookup_line)

    # 3. Attribute assignment on a row whose model is statically knowable.
    for owner, fn in _functions_with_owner(tree):
        for lineno, model in _mutated_rows(fn, owner, names, returns):
            record(model, "UPDATE", lineno)


def _mutated_rows(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    owner: str | None,
    names: frozenset[str],
    returns: ReturnTypes,
) -> list[tuple[int, str]]:
    row_types: dict[str, str] = {}
    stmt_types: dict[str, str] = {}
    constructed: set[str] = set()
    loaded: set[str] = set()

    for arg in (*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs):
        model = _annotated_model(arg.annotation, names)
        if model is not None:
            row_types[arg.arg] = model

    for node in ast.walk(fn):
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            model = _annotated_model(node.annotation, names)
            if model is not None:
                row_types[node.target.id] = model
        if not isinstance(node, ast.Assign):
            continue
        targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
        if not targets:
            continue
        model, kind = _value_model(node.value, owner, names, returns, stmt_types)
        if model is None:
            continue
        for target in targets:
            if kind == "stmt":
                stmt_types[target] = model
            else:
                row_types[target] = model
                (constructed if kind == "new" else loaded).add(target)

    # A constructed row that has already been flushed is persisted, so every
    # later assignment to it is an UPDATE, not part of its INSERT. This is how
    # `demo_execution_records` walks queued -> running -> done.
    #
    # A name bound to a LOADED row anywhere in the function is never treated as
    # merely constructed, whatever the branches do afterwards. That is the
    # `row = await repo.get(...)` / `if row is None: row = Model(...)` upsert
    # shape, and reading it as a plain insert hid the real UPDATE on
    # `ops.analytics_backfill_partitions` and `gold.kpi_envelopes`.
    flushes = [
        node.lineno
        for node in ast.walk(fn)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"flush", "commit"}
    ]
    first_flush = min(flushes) if flushes else None

    mutations: list[tuple[int, str]] = []
    for node in ast.walk(fn):
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = list(node.targets)
        elif isinstance(node, ast.AugAssign):
            targets = [node.target]
        for target in targets:
            if not (isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name)):
                continue
            name = target.value.id
            if name not in row_types:
                continue
            purely_new = name in constructed and name not in loaded
            if purely_new and (first_flush is None or node.lineno <= first_flush):
                continue
            mutations.append((node.lineno, row_types[name]))
    return mutations


def _value_model(
    value: ast.expr,
    owner: str | None,
    names: frozenset[str],
    returns: ReturnTypes,
    stmt_types: dict[str, str],
) -> tuple[str | None, str]:
    """Classify an assigned expression as a new row, a loaded row, or a statement."""
    expr = value.value if isinstance(value, ast.Await) else value
    if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id in names:
        return expr.func.id, "new"

    calls = [sub for sub in ast.walk(value) if isinstance(sub, ast.Call)]
    executed = any(
        isinstance(call.func, ast.Attribute) and call.func.attr in _ROW_HELPERS for call in calls
    )

    # `x = await session.get(Model, ...)`
    for call in calls:
        if (
            isinstance(call.func, ast.Attribute)
            and call.func.attr == "get"
            and call.args
            and isinstance(call.args[0], ast.Name)
            and call.args[0].id in names
        ):
            return call.args[0].id, "row"

    # `stmt = select(Model)...`, possibly executed in the same expression.
    for call in calls:
        if (
            isinstance(call.func, ast.Name)
            and call.func.id == "select"
            and call.args
            and isinstance(call.args[0], ast.Name)
            and call.args[0].id in names
        ):
            return call.args[0].id, "row" if executed else "stmt"

    # `row = await self._one_or_none(stmt)` where `stmt` came from `select(Model)`.
    for call in calls:
        if not (isinstance(call.func, ast.Attribute) and call.func.attr in _ROW_HELPERS):
            continue
        for arg in call.args:
            if isinstance(arg, ast.Name) and arg.id in stmt_types:
                return stmt_types[arg.id], "row"

    # `row = await repo.get_partition(...)` -- resolved by return annotation.
    for call in calls:
        model = returns.resolve(call, owner)
        if model is not None:
            return model, "row"
    return None, "none"


# ---------------------------------------------------------------------------
# The DELETE scan (D481). Every `delete(...)`, `sa.delete(...)` and `session.delete(...)` is a
# site; each resolves to its tables or is allowlisted with a reason. `_clear_days` and
# `_rekey_table` deleted through a loop variable / a parameter, which the literal-model scan
# above never saw, so juli_app shipped without DELETE on six tables.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DeleteSite:
    path: str
    lineno: int
    source: str
    #: ``(schema, table)`` pairs the site can delete from; ``None`` when unresolved
    tables: frozenset[tuple[str, str]] | None

    @property
    def where(self) -> str:
        return f"{self.path}:{self.lineno}  {self.source}"


def _sqlalchemy_names(tree: ast.Module) -> tuple[bool, set[str]]:
    """(``delete`` imported from sqlalchemy, the local names bound to the sqlalchemy module)."""
    bare, modules = False, set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("sqlalchemy"):
            bare |= any(a.name == "delete" and a.asname is None for a in node.names)
        if isinstance(node, ast.Import):
            modules |= {a.asname or a.name for a in node.names if a.name == "sqlalchemy"}
    return bare, modules


def _delete_kind(call: ast.Call, bare: bool, modules: set[str]) -> str | None:
    func = call.func
    if isinstance(func, ast.Name) and func.id == "delete" and bare:
        return "statement"
    if not (isinstance(func, ast.Attribute) and func.attr == "delete"):
        return None
    receiver = func.value
    if isinstance(receiver, ast.Name) and receiver.id in modules:
        return "statement"
    tail = receiver.attr if isinstance(receiver, ast.Attribute) else getattr(receiver, "id", "")
    return "session" if "session" in tail else None


def _literal_models(node: ast.expr, names: frozenset[str], index: int | None) -> set[str] | None:
    """Model names in a tuple/list literal (element ``index`` of each inner tuple if given)."""
    if not isinstance(node, ast.Tuple | ast.List):
        return None
    out: set[str] = set()
    for elt in node.elts:
        if index is not None:
            if not isinstance(elt, ast.Tuple | ast.List) or len(elt.elts) <= index:
                return None
            elt = elt.elts[index]
        if not (isinstance(elt, ast.Name) and elt.id in names):
            return None
        out.add(elt.id)
    return out


def _module_literal(tree: ast.Module, name: str) -> ast.expr | None:
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == name for t in stmt.targets
        ):
            return stmt.value
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            if stmt.target.id == name and stmt.value is not None:
                return stmt.value
    return None


def _resolve_statement_target(
    arg: ast.expr,
    fn: ast.FunctionDef | ast.AsyncFunctionDef | None,
    tree: ast.Module,
    names: frozenset[str],
    rel: str,
) -> set[str] | None:
    """``delete(X)``: a literal model, a local alias, a loop variable, or a documented param."""
    if not isinstance(arg, ast.Name):
        return None
    if arg.id in names:
        return {arg.id}
    if fn is None:
        return None
    for node in ast.walk(fn):
        # `t = ShopeeSourceMetricsDaily`
        if (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == arg.id for t in node.targets)
            and isinstance(node.value, ast.Name)
            and node.value.id in names
        ):
            return {node.value.id}
        # `for model in (A, B, C)` / `for model, extra in TABLES`
        if isinstance(node, ast.For | ast.AsyncFor):
            index: int | None = None
            if isinstance(node.target, ast.Name) and node.target.id == arg.id:
                index = None
            elif isinstance(node.target, ast.Tuple) and any(
                isinstance(e, ast.Name) and e.id == arg.id for e in node.target.elts
            ):
                index = next(
                    i
                    for i, e in enumerate(node.target.elts)
                    if isinstance(e, ast.Name) and e.id == arg.id
                )
            else:
                continue
            source = node.iter
            if isinstance(source, ast.Name):
                source = _module_literal(tree, source.id) or source
            found = _literal_models(source, names, index)
            if found:
                return found
    params = {a.arg for a in (*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs)}
    if arg.id in params:
        for doc in DELETE_PARAMS:
            if (doc.path, doc.function, doc.param) == (rel, fn.name, arg.id):
                literal = _module_literal(tree, doc.source)
                return _literal_models(literal, names, 0) if literal is not None else None
    return None


def _resolve_session_target(
    arg: ast.expr,
    fn: ast.FunctionDef | ast.AsyncFunctionDef | None,
    owner: str | None,
    names: frozenset[str],
    returns: ReturnTypes,
    tree: ast.Module,
) -> set[str] | None:
    """``session.delete(row)``: the row's model, typed the way the UPDATE scan types rows; a
    helper defined in the same module (``row = await _row(...)``) is read from its own return
    annotation first, since a name like ``_row`` means different rows in different modules."""
    if not isinstance(arg, ast.Name) or fn is None:
        return None
    local = {
        stmt.name: model
        for stmt in tree.body
        if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef)
        and (model := _annotated_model(stmt.returns, names))
    }
    for a in (*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs):
        if a.arg == arg.id and (model := _annotated_model(a.annotation, names)):
            return {model}
    stmt_types: dict[str, str] = {}
    for node in ast.walk(fn):
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            model = _annotated_model(node.annotation, names)
            if model is not None and node.target.id == arg.id:
                return {model}
        if not isinstance(node, ast.Assign):
            continue
        targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
        value = node.value.value if isinstance(node.value, ast.Await) else node.value
        if (
            arg.id in targets
            and isinstance(value, ast.Call)
            and isinstance(value.func, ast.Name)
            and value.func.id in local
        ):
            return {local[value.func.id]}
        model, kind = _value_model(node.value, owner, names, returns, stmt_types)
        if model is None:
            continue
        for target in targets:
            if kind == "stmt":
                stmt_types[target] = model
            elif target == arg.id:
                return {model}
    return None


@functools.cache
def scan_delete_sites() -> tuple[DeleteSite, ...]:
    """Every DELETE call site in the package, with the tables it resolves to (read once per run)."""
    models = model_tables()
    names = frozenset(models)
    trees = {path: tree for path, (tree, _) in _parsed_sources().items()}
    returns = _return_types()
    sites: list[DeleteSite] = []
    for path, tree in trees.items():
        bare, modules = _sqlalchemy_names(tree)
        lines = _parsed_sources()[path][1]
        rel = str(path.relative_to(REPO_ROOT))
        enclosing: dict[int, tuple[str | None, ast.FunctionDef | ast.AsyncFunctionDef]] = {}
        # outer functions come first, so an inner function's calls are overwritten by it
        for owner, fn in _functions_with_owner(tree):
            for node in ast.walk(fn):
                if isinstance(node, ast.Call):
                    enclosing[id(node)] = (owner, fn)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            kind = _delete_kind(node, bare, modules)
            if kind is None:
                continue
            owner, fn = enclosing.get(id(node), (None, None))
            if kind == "statement":
                found = _resolve_statement_target(node.args[0], fn, tree, names, rel)
            else:
                found = _resolve_session_target(node.args[0], fn, owner, names, returns, tree)
            sites.append(
                DeleteSite(
                    rel,
                    node.lineno,
                    lines[node.lineno - 1].strip(),
                    frozenset(models[m] for m in found) if found else None,
                )
            )
    return tuple(sorted(sites, key=lambda s: (s.path, s.lineno)))


def _allowlisted(site: DeleteSite) -> bool:
    return any(a.path == site.path and a.source_line in site.source for a in DELETE_ALLOWLIST)


def _grants(engine: Engine, role: str = RUNTIME_ROLE) -> set[tuple[str, str, str]]:
    """Every (schema, table, privilege) `role` (default `juli_app`) holds, table- OR column-level.

    `role_table_grants` alone was the whole picture until #1973. Migration 065
    grants `UPDATE (email, display_name, updated_at) ON public.users` -- a
    COLUMN-level grant, which is how the backfill gets the privilege it needs
    without giving `juli_app` the run of the identity table -- and a
    column-level grant does not appear in `role_table_grants` at all. Reading
    only that view would have reported the privilege missing when it is held,
    which is a gate that fails for something that is not true.

    `role_column_grants` is unioned in at table granularity, so a table here
    means "holds this privilege on at least one column". That is deliberately
    weaker than the table-level reading, and
    `test_the_users_update_grant_is_column_scoped` below is what pins WHICH
    columns -- the two questions are separate and this one is only "can the
    code path write at all".
    """
    table_sql = text(
        "SELECT table_schema, table_name, privilege_type "
        "FROM information_schema.role_table_grants WHERE grantee = :role"
    )
    column_sql = text(
        "SELECT DISTINCT table_schema, table_name, privilege_type "
        "FROM information_schema.role_column_grants WHERE grantee = :role"
    )
    with engine.connect() as conn:
        held = {tuple(row) for row in conn.execute(table_sql, {"role": role})}
        held |= {tuple(row) for row in conn.execute(column_sql, {"role": role})}
    return held


def _column_grants(engine: Engine, table: str, privilege: str) -> set[str]:
    sql = text(
        "SELECT column_name FROM information_schema.role_column_grants "
        "WHERE grantee = :role AND table_schema = 'public' "
        "AND table_name = :table AND privilege_type = :privilege"
    )
    with engine.connect() as conn:
        return {
            row[0]
            for row in conn.execute(
                sql, {"role": RUNTIME_ROLE, "table": table, "privilege": privilege}
            )
        }


# ---------------------------------------------------------------------------
# Tests.
# ---------------------------------------------------------------------------


@requires_postgres
def test_every_mutated_table_grants_the_privilege_it_needs():
    """The acceptance criterion, and the class of defect #1897 belongs to.

    Names every table that is short a privilege, rather than failing on the
    first one: a role cutover tends to miss a set, not a single table.
    """
    with owner_sync_engine() as engine:
        held = _grants(engine)

    missing = [site for site in GRANT_REQUIRED if site.qualified not in held]

    assert not missing, "juli_app is missing a privilege its own code path needs:\n" + "\n".join(
        f"  {s.schema}.{s.table} needs {s.privilege} -- {s.why} ({s.path}: {s.source_line!r})"
        for s in missing
    )


@requires_postgres
def test_every_ops_mutation_holds_its_juli_ops_grant():
    """The Ops path's writes hold their verb on `juli_ops`, and `juli_app` has none of them."""
    with owner_sync_engine() as engine:
        ops_held = _grants(engine, OPS_ROLE)
        app_held = _grants(engine)

    missing = [site for site in OPS_ROLE_REQUIRED if site.qualified not in ops_held]
    leaked = sorted(site.qualified for site in OPS_ROLE_REQUIRED if site.qualified in app_held)

    assert not missing, "juli_ops is missing a privilege its own code path needs:\n" + "\n".join(
        f"  {s.schema}.{s.table} needs {s.privilege} -- {s.why} ({s.path}: {s.source_line!r})"
        for s in missing
    )
    assert leaked == [], f"juli_app holds an Ops-only write privilege: {leaked}"


@requires_postgres
def test_the_users_update_grant_is_column_scoped():
    """The identity table's UPDATE is three columns, not the table (#1973).

    Two halves, and both matter. `juli_app` must NOT hold a table-level UPDATE
    on `users` -- that would let any code path overwrite `id` (the value a
    verified JWT is matched on) or `phone` (the column #1972 just emptied of
    fabricated numbers). And the column grant must be exactly the set the
    backfill needs: `email` and `display_name`, which
    `_record_first_known_identity` assigns, plus `updated_at`, which SQLAlchemy
    adds to every UPDATE because `User.updated_at` carries `onupdate`. Postgres
    checks an UPDATE's whole column list, so a grant missing `updated_at`
    denies the statement outright -- measured as `InsufficientPrivilegeError:
    permission denied for table users` before it was added.

    Fast track P16 (`083_ops_console`, D25.6) adds one more column on purpose:
    `staff_access_consent_at`, which `repositories/identity.py` stamps on the
    caller's own row when the seller accepts the staff-access sentence at
    connect. Fast track P50-B (`094_user_privacy_and_consent`, D68) adds the
    seller's own privacy columns -- the three switches, the accepted terms date
    and its two stamps, and the deletion date -- written only through
    `UsersRepo.update_privacy`. `id` and `phone` stay unwritable.
    """
    with owner_sync_engine() as engine:
        table_level = {
            (schema, table, privilege) for schema, table, privilege in _grants_table_level(engine)
        }
        columns = _column_grants(engine, "users", "UPDATE")

    assert ("public", "users", "UPDATE") not in table_level, (
        "juli_app holds a TABLE-level UPDATE on public.users; migration 065 "
        "grants it per column on purpose, so `id` and `phone` stay unwritable"
    )
    assert columns == {
        "email",
        "display_name",
        "updated_at",
        "staff_access_consent_at",
        *PRIVACY_COLUMNS,
    }, (
        f"the column-scoped UPDATE on public.users is {sorted(columns)}; it must "
        "be exactly the backfill's two columns, the `updated_at` SQLAlchemy "
        "writes unasked, P16's staff-access consent stamp and P50-B's privacy columns"
    )


def _grants_table_level(engine: Engine) -> set[tuple[str, str, str]]:
    sql = text(
        "SELECT table_schema, table_name, privilege_type "
        "FROM information_schema.role_table_grants WHERE grantee = :role"
    )
    with engine.connect() as conn:
        return {tuple(row) for row in conn.execute(sql, {"role": RUNTIME_ROLE})}


def test_the_code_scan_finds_no_mutation_outside_the_registry():
    """A new mutation of a recognisable shape fails here until it is registered.

    This is the anti-rot direction that matters. The registry alone would have
    been just as blind to #1897 as the suite already was; the scan is what
    makes a NEW `run_confirmations` impossible to add quietly.
    """
    unregistered = {
        key: sites for key, sites in scan_for_mutations().items() if key not in _TOLERATED
    }

    assert not unregistered, (
        "the code mutates a table this module does not know about -- add it to "
        "GRANT_REQUIRED (with the migration that grants it) or to "
        "KNOWN_TRANSIENT (with the reason it is not a database write):\n"
        + "\n".join(
            f"  {schema}.{table} {verb}\n    " + "\n    ".join(sites)
            for (schema, table, verb), sites in sorted(unregistered.items())
        )
    )


def test_the_scan_is_not_vacuous():
    """Pin the scan against the incident itself.

    A scan that inferred nothing would satisfy the test above forever. This one
    fails the moment the scan stops seeing the very mutation that started this.
    """
    found = scan_for_mutations()

    assert ("public", "run_confirmations", "UPDATE") in found, (
        "the mutation scan no longer finds confirmations.py's UPDATE -- it has "
        "stopped inferring anything and every guard above is now vacuous"
    )
    assert len(found) >= 20, (
        f"the mutation scan resolved only {len(found)} tables; it measured 23 when "
        "written, so it has lost its type inference and is no longer a real net"
    )
    # W51 N4: models outside models/models.py are seen. `AgentMessage` lives in
    # models/agent_chat.py and `OrderPriceDetail` in models/order_costs.py.
    assert model_tables()["AgentMessage"] == ("public", "agent_messages")
    assert ("public", "agent_messages", "UPDATE") in found, (
        "the scan no longer sees chat.py's update(AgentMessage) -- it has gone back to "
        "reading models/models.py only"
    )
    assert any(
        "services/order_costs/store.py" in site
        for site in found[("public", "order_price_details", "DELETE")]
    )


def test_every_registry_entry_still_names_a_live_call_site():
    """Each entry's evidence line must still exist, verbatim, where it claims to.

    This is what keeps the hand-written half honest: a registry nobody can
    falsify is documentation, not a test.
    """
    stale: list[str] = []
    for site in (*GRANT_REQUIRED, *KNOWN_TRANSIENT, *OWNER_CONNECTION_ONLY, *OPS_ROLE_REQUIRED):
        path = REPO_ROOT / site.path
        if not path.is_file():
            stale.append(f"  {site.schema}.{site.table}: missing file {site.path}")
            continue
        body = path.read_text(encoding="utf-8")
        if site.source_line not in body:
            stale.append(
                f"  {site.schema}.{site.table}: {site.source_line!r} no longer in {site.path}"
            )

    assert not stale, (
        "a registry entry no longer points at real code; re-justify it against "
        "the current call site or delete it and revoke the grant:\n" + "\n".join(stale)
    )


def test_append_only_tables_are_not_quietly_granted_update():
    """Least privilege, asserted rather than assumed.

    Audit trails and event logs were reviewed and found insert-only. If one
    later gains an UPDATE grant, that is either a mistake or a code change
    nobody registered here -- both worth failing on.
    """
    # `users` left this set in #1973. It was append-only for as long as the
    # application only ever INSERTed a first-sighting row; the verified-email
    # backfill is the first code that writes to an existing one. Its grant is
    # column-scoped (`email`, `display_name` only, migration 065), so the
    # least-privilege claim this test defends still holds for `id` and `phone`
    # -- but the table is genuinely no longer append-only and saying otherwise
    # here would be the fiction this module exists to prevent.
    append_only = {
        "action_card_approvals",
        "alert_history",
        "decision_emission_novelty_ledger",
        "impact_readings",
        "production_write_audit",
        "recommendations",
        "workflow_outcome_records",
        "workflow_run_events",
        "workflow_webhook_signals",
    }
    registered = {site.table for site in GRANT_REQUIRED}

    assert not (append_only & registered), (
        "a table documented as append-only is registered as mutated; the "
        "docstring and the registry disagree"
    )


def test_every_delete_site_resolves_to_a_table_or_is_allowlisted():
    """D481: a DELETE whose table the scan cannot name is a grant nobody checked.

    `_clear_days` (a loop over three models) and `_rekey_table` (a model parameter) deleted
    from six tables juli_app held no DELETE on; the literal-model scan never saw them."""
    unresolved = [
        site.where for site in scan_delete_sites() if site.tables is None and not _allowlisted(site)
    ]

    assert unresolved == [], (
        "a DELETE call site resolves to no table -- use a literal model, a loop over a literal "
        "tuple, document the parameter in DELETE_PARAMS, or (never-juli_app paths only) add it "
        "to DELETE_ALLOWLIST with the reason:\n  " + "\n  ".join(unresolved)
    )


def test_every_resolved_delete_is_registered():
    """Each table a DELETE site resolves to is registered, so its grant and policy are checked."""
    unregistered = sorted(
        f"{schema}.{table} DELETE  <- {site.where}"
        for site in scan_delete_sites()
        for schema, table in site.tables or ()
        if (schema, table, "DELETE") not in _TOLERATED
    )

    assert unregistered == [], (
        "the code deletes from a table this module does not know about -- add a GRANT_REQUIRED "
        "DELETE entry (and the migration granting DELETE plus a FOR DELETE policy), or an "
        "OPS_ROLE_REQUIRED one for an ops_role path:\n  " + "\n  ".join(unregistered)
    )


def test_the_delete_scan_sees_loop_alias_and_parameter_sites():
    """Pin the scan against the D481 incident: the shapes it must resolve, and what to."""
    by_path: dict[str, set[tuple[str, str]]] = {}
    for site in scan_delete_sites():
        by_path.setdefault(site.path, set()).update(site.tables or ())

    materialize = by_path["backend/src/juli_backend/services/shopee_analytics/materialize.py"]
    rekey = by_path["backend/src/juli_backend/services/ingest/tiktok_order_ref_rekey.py"]
    rules = by_path["backend/src/juli_backend/services/shop_rules/rules.py"]
    assert {
        ("public", "shop_metrics_daily"),
        ("public", "product_metrics_daily"),
        ("public", "source_metrics_daily"),
    } <= materialize
    assert rekey == {
        ("public", "order_lines"),
        ("public", "order_settlements"),
        ("public", "affiliate_lines"),
    }
    assert ("public", "shop_rules") in rules


def test_every_delete_allowlist_and_param_entry_names_a_live_site():
    """Anti-rot: an allowlist line still is a scanned DELETE site; a documented param exists."""
    sites = scan_delete_sites()
    stale = [
        f"{a.path}: {a.source_line!r}"
        for a in DELETE_ALLOWLIST
        if not any(s.path == a.path and a.source_line in s.source for s in sites)
    ]
    for doc in DELETE_PARAMS:
        body = (REPO_ROOT / doc.path).read_text(encoding="utf-8")
        if f"def {doc.function}(" not in body or f"\n{doc.source}" not in body:
            stale.append(f"{doc.path}: {doc.function}({doc.param}) / {doc.source}")

    assert stale == [], (
        "a DELETE allowlist/param entry no longer matches the code:\n  " + "\n  ".join(stale)
    )


@requires_postgres
def test_every_required_verb_has_a_matching_policy():
    """A grant on an RLS table without a policy for that verb is a silent no-op (0 rows).

    D481: for each GRANT_REQUIRED (table, verb) on a table with row security on, a policy for
    that verb (or ALL) must apply to juli_app (roles ``public`` or ``juli_app``)."""
    sql = text(
        "SELECT n.nspname, c.relname, c.relrowsecurity, "
        "       coalesce(array_agg(p.cmd::text) FILTER (WHERE p.polname IS NOT NULL), '{}'), "
        "       coalesce(array_agg(p.roles::text) FILTER (WHERE p.polname IS NOT NULL), '{}') "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "LEFT JOIN LATERAL ("
        "  SELECT pol.polname, pol.polcmd AS cmd, "
        "         CASE WHEN 0 = ANY(pol.polroles) THEN 'public' "
        "              ELSE array_to_string(ARRAY(SELECT rolname FROM pg_roles "
        "                   WHERE oid = ANY(pol.polroles)), ',') END AS roles "
        "  FROM pg_policy pol WHERE pol.polrelid = c.oid"
        ") p ON true "
        "WHERE c.relkind IN ('r', 'p') GROUP BY n.nspname, c.relname, c.relrowsecurity"
    )
    letter = {"SELECT": "r", "INSERT": "a", "UPDATE": "w", "DELETE": "d"}
    with owner_sync_engine() as engine, engine.connect() as conn:
        catalog = {(row[0], row[1]): row[2:] for row in conn.execute(sql)}

    missing: list[str] = []
    for site in GRANT_REQUIRED:
        entry = catalog.get((site.schema, site.table))
        if entry is None or not entry[0]:
            continue
        _, cmds, roles = entry
        ok = any(
            cmd in {letter[site.privilege], "*"}
            and ({"public", RUNTIME_ROLE} & set(role.split(",")))
            for cmd, role in zip(cmds, roles, strict=True)
        )
        if not ok:
            missing.append(f"{site.schema}.{site.table} {site.privilege} -- {site.why}")

    assert missing == [], (
        "juli_app holds (or needs) a verb on an RLS table with no policy for it, so the "
        "statement touches 0 rows:\n  " + "\n  ".join(sorted(set(missing)))
    )
