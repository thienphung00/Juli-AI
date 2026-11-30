import os
import uuid
import warnings

import pytest

# #1217 / ADR-075 decision 3: `workers/celery_app.py` now runs
# `assert_agent_runtime_config()` at *module import* time, whose check 5
# (SUPABASE_JWT_SECRET) is unconditional -- independent of
# AGENT_WORKFLOWS_ENABLED, which stays unset (and therefore skips every
# other check) for the whole unit-test suite by default. `celery_app` is
# imported transitively by many test modules that have nothing to do with
# auth (any test importing `workers.tasks`, which imports
# `workers.tasks.agent_workflow`, which imports `celery_app`) -- pytest
# imports every test module during collection, before any per-test
# `monkeypatch` fixture ever runs, so those modules need this set at import
# time, not test time. `setdefault` only fills the gap: any test that
# `monkeypatch.delenv("SUPABASE_JWT_SECRET", ...)` to exercise the
# missing-secret path (e.g. `test_api_main.py`,
# `test_get_current_user.py`) still removes it for that test's duration and
# `monkeypatch` restores it afterward, unaffected by this default.
os.environ.setdefault("SUPABASE_JWT_SECRET", "test-jwt-secret-collection-default")

# #1282 / AGT-W5B: check 5 is extended to also require SUPABASE_URL be a
# structurally usable Supabase API URL (JWKS derives from it) -- see
# `workers/agent_runtime_boot.py`'s check 5 docstring for what this proves
# and does not. Same import-time-default rationale as SUPABASE_JWT_SECRET
# above: `celery_app` imports transitively, before any per-test monkeypatch
# runs. A test exercising the "SUPABASE_URL missing/unusable" failure path
# still `monkeypatch.delenv`/`setenv`s it for that test's duration.
os.environ.setdefault("SUPABASE_URL", "https://test-project.supabase.co")
# Tests exercise every scoring workflow; production defaults to Tối ưu sản phẩm +
# content only (persist.enabled_card_workflows, owner 2026-10-11).
os.environ.setdefault("CDP_ENABLED_WORKFLOWS", "*")
# P82: the runs list's few-second Redis cache is off in the suites -- CI runs a real
# Redis, and a list cached by one test must never answer another test's read. Its own
# tests turn it on with a fake client (`test_p82_egress_cuts.py`).
os.environ.setdefault("RUNS_LIST_CACHE_SECONDS", "0")


DISPOSABLE_MARKER = "JULI_TEST_DATABASE_DISPOSABLE"


class NonDisposableTestDatabaseError(RuntimeError):
    """`DATABASE_URL` names a database that has not declared itself throwaway."""


# --------------------------------------------------------------------------
# SAFETY: the test suite must never point at a database it does not own.
#
# `requires_postgres` in seventeen modules skips on *unreachable*, not on
# *disposable*. Production is extremely reachable. And nothing has to be
# misconfigured for it to be selected: `core/config/runtime.py` calls
# `load_dotenv(repo_root/".env", override=False)` at import time, so on a
# developer machine with a `.env`, importing anything under `juli_backend`
# injects the production DATABASE_URL into the environment. Verified on this
# checkout with DATABASE_URL unset:
#
#     host: aws-1-us-west-2.pooler.supabase.com
#
# Eleven of those modules then run `downgrade(cfg, "base")`, which drops every
# table in whatever they are pointed at. That is the 2026-07-30 production wipe
# again, and the only thing that has prevented it is that individual modules
# each remembered their own `_assert_local_database_url` — sixteen separate
# copies, any one of which the next module can omit.
#
# THE TEST IS DISPOSABILITY, NOT LOCALITY.
#
# An earlier version of this guard asked "is the host local?". That is the wrong
# axis in both directions: it rejects a legitimate ephemeral cloud database (a
# branch database, a per-run instance) while accepting a local restore of a
# production dump. Locality is a proxy for "safe to destroy", and a poor one.
#
# So the database must SAY it is disposable. A positive declaration cannot be
# arrived at by accident: CI sets it beside the Postgres service container it
# just created, and a developer sets it for a database they made to throw away.
# Production carries no such marker and never will, because nothing sets it
# there.
#
# FAIL-CLOSED IN CI, DEGRADE ON A DEVELOPER MACHINE.
#
# On a developer machine an unmarked URL is a misconfiguration with an obvious
# recovery: clear it and let the Postgres-backed modules skip, exactly as they
# do on a machine with no Postgres — the already-supported path, not a new one.
#
# In CI it is not recoverable, and silence would be dangerous. Clearing the URL
# there would skip twenty-nine modules while the job still reported success:
# attested evidence rather than executed evidence, which is the failure mode
# this repository has been bitten by repeatedly. So CI raises instead.
# --------------------------------------------------------------------------
def _require_disposable_test_database() -> None:
    url = os.environ.get("DATABASE_URL", "").strip()

    # Claim the key even when it is currently unset. `load_dotenv(override=False)`
    # skips any name already present in os.environ, and it runs LATER than this
    # file: conftest is imported before collection, but `.env` is only read when
    # a test module first imports something under `juli_backend`. Popping the
    # variable would therefore leave the door open — the next module import
    # re-injects the production URL and every `_postgres_reachable()` after that
    # point says yes. An empty string counts as present, so this closes it.
    if not url:
        os.environ["DATABASE_URL"] = ""
        return

    if not url.startswith("postgresql"):
        return

    if os.environ.get(DISPOSABLE_MARKER, "").strip() == "1":
        return

    if os.environ.get("CI", "").strip().lower() in {"1", "true"}:
        raise NonDisposableTestDatabaseError(
            f"DATABASE_URL is set but {DISPOSABLE_MARKER}=1 is not. In CI this is a "
            "misconfiguration, not a fallback: clearing the URL would skip every "
            "Postgres-backed module while the job still reported success. Set "
            f"{DISPOSABLE_MARKER}=1 alongside the ephemeral Postgres service."
        )

    os.environ["DATABASE_URL"] = ""
    warnings.warn(
        f"DATABASE_URL is set but {DISPOSABLE_MARKER}=1 is not, so it has been "
        "cleared for this test session and Postgres-backed tests will skip. These "
        "tests drop tables, roles and whole databases. Set "
        f"{DISPOSABLE_MARKER}=1 only for a database you are willing to lose.",
        stacklevel=1,
    )


_require_disposable_test_database()


# --------------------------------------------------------------------------
# #1405: `downgrade(cfg, "base")` needs exclusive ownership of a database.
#
# Eleven modules run a full Alembic downgrade to base against whatever
# DATABASE_URL points at. That drops every table in the database, so each one
# wipes the schema out from under whatever pytest runs next. It only becomes
# visible when the ordering happens to line up, which is why it reproduced in
# `full-regression` and nowhere else: run alone, `test_workflow_runs_schema.py`
# is 14/14 and the three CI-failing modules together are 31/31.
#
# The symptom in CI was migration 034's downgrade hitting foreign keys from W7
# tables that were still present while alembic_version had been left BELOW the
# migrations that created them:
#
#     cannot drop table workflow_runs because other objects depend on it
#     DETAIL: production_write_authorizations_consumed_by_run_id_fkey
#             production_write_audit_run_id_fkey
#
# Four separate attempts to name the specific predecessor test each produced a
# different answer, because the corruption is emergent from the whole ordering
# rather than caused by any one pair — running the two prime suspects together
# passes 17/17 and leaves the database clean. Whichever test were named would
# stop being the culprit the next time the order shifted, so this fixes the
# class instead: give every module that downgrades to base its own database,
# and the ordering stops mattering.
#
# Keyed off an explicit list rather than the `migration_heavy` marker on
# purpose. That marker is a CI *selection* filter — `pr.yml` deselects it in
# two jobs — so marking the two currently-unmarked modules to reach them here
# would silently drop them from those jobs. Isolation and selection are
# different concerns and must not share a switch.
#
# TWO reasons a module needs its own database (#1425):
#
#   1. It MUTATES shared schema state — `downgrade(cfg, "base")` drops every
#      table, or `Base.metadata.create_all` creates them outside Alembic. Either
#      leaves the database in a shape the next module did not expect.
#   2. It ASSERTS ON global state — an unscoped `SELECT COUNT(*)` is only
#      correct if nothing else has written to the table.
#
# The second reason surfaced when #1405 fixed the first. `test_rls_policies`
# asserts `COUNT(*) FROM products == 2` to show the owner bypassing RLS; that
# held only because a destructive module happened to have emptied the table
# first. Give the destructive modules their own databases and the accidental
# cleanup disappears, so the count sees every row the run has accumulated.
#
# Scoping those queries would also work, but it changes what a security test
# asserts to work around an infrastructure problem. An owner-bypass test is
# *about* seeing everything RLS would otherwise hide; narrowing its queries
# weakens the contrast it exists to demonstrate.
# --------------------------------------------------------------------------
_DESTRUCTIVE_MIGRATION_MODULES = frozenset(
    {
        # Downgrades to base, dropping every table (#1405).
        "test_stop_reason_diverged_schema.py",
        "test_stop_reason_prompt_version_unrecoverable_schema.py",
        "test_run_confirmations_approvals_schema.py",
        "test_workflow_runs_schema.py",
        "test_workflow_run_rollup_migration.py",
        # Downgrades to base too (via `_reset_to_revision`), for the same
        # reason: migration 062's round trip needs rows seeded BEFORE the
        # upgrade, at revision 061_credential_owner_enum's shape, which only a
        # private database can guarantee (#1701). #1701's migration was
        # renumbered 061->062 when #2019 merged first and took 061.
        "test_migration_workflow_subject_roundtrip.py",
        # And again for migration 073 (#1706): it inherits `postgres_at_head`
        # from `test_migrations.py`, so its reset downgrades to base — and its
        # downgrade half deliberately parks a `waiting_external` run to prove
        # the revision REFUSES to narrow its CHECK under one. Against the
        # shared database that row would block the next module's reset with
        # 073's own refusal, which is the guard working correctly in the wrong
        # place.
        "test_waiting_external_migration.py",
        # And again for migration 069 (#1712): the two new tables must be
        # proved absent BEFORE the upgrade and dropped again by `downgrade -1`,
        # against `shops`/`workflow_runs` rows seeded at 065's shape. Both
        # halves need a database nothing else is writing to.
        "test_migration_act_records_roundtrip.py",
        "test_workflow_run_events_schema.py",
        "test_workflow_run_action_card_fk_schema.py",
        "test_juli_app_role_downgrade_cross_database.py",
        "test_migrations.py",
        "test_restore_drill.py",
        # Same reason: it calls command.downgrade(cfg, "base") twice against
        # DATABASE_URL while proving a restore preserves tenant isolation (#1554).
        "test_rls_restore_integrity.py",
        "test_safe_alembic_upgrade.py",
        "test_safe_alembic_upgrade_local.py",
        # Downgrades to base twice (`:98`, `:142`) — but never writes the word,
        # because it acquires `postgres_at_head` by importing it from
        # `test_migrations.py:55`. That is why a name list could not find it and
        # why the AST scan below now follows imports: destructiveness is
        # inherited here, not declared. Its purpose — diffing the ORM models
        # against a migration-built schema — is a private-database job anyway.
        "test_schema_parity.py",
        # Fast track P60-1a: proves migration 095's `downgrade -1` drops
        # `card_events` and `upgrade head` restores it, after its two-tenant
        # RLS / append-only / backfill tests (which also seed tenants).
        "test_card_events_db.py",
        # ADR-120: downgrades 112 -> 111 and back, after its two-tenant RLS tests.
        "test_shopee_profit_db.py",
        # P90 step 2: downgrades 113 -> 112 and back, after its two-tenant RLS tests and the
        # gateway writing order lines, ad log, shop health and item snapshots as juli_app.
        "test_shopee_orders_db.py",
        # D76 / ADR-116: downgrades 103 -> 102 and back.
        "test_data_use_consents_db.py",
        # D76 / ADR-116 §4: downgrades 104 -> 103 and back, and runs the
        # payload clean-up as the owner over every shop.
        "test_payload_privacy_db.py",
        # D76 / ADR-116 §5: downgrades 105 -> 104 and back (llm_call_log).
        "test_llm_call_log_db.py",
        # D76 / ADR-116 §6: downgrades 106 -> 105 and back (per-platform write
        # columns), and runs the operator backfill as the owner over every row.
        "test_write_platform_columns_db.py",
        # D76 / D11 (ADR-116 §3): downgrades 107 -> 106 and back (the Ops pooled
        # prior's consent filter on ops_group_lift_draws()), after seeding four shops.
        "test_ops_pooled_consent_db.py",
        # ADR-117: downgrades 108 -> 107 and back (Shopee files, contract KPIs, the
        # public market lane), after seeding two tenants.
        "test_shopee_ops_data_db.py",
        # Fast track P60-1b: migration 096 round trip with pre-096 rows seeded
        # at 095 (its data step fills hashes, audit links and attribution),
        # after the two-tenant end-to-end attribution walk.
        "test_change_attribution_db.py",
        # T5: migration 134 round trip with rows seeded at 133 (naive times, an unknown status),
        # after its two-tenant RLS tests through the tables and the compat views.
        "test_t5_canonical_tables_db.py",
        # batch-1125-idx: migration 139 round trip (downgrade 139 -> 138 and back), after
        # seeding five shops x 2,000 rows in three tables so the planner's choices are stable.
        "test_hot_path_indexes_db.py",
    }
)

# Isolated for the other two reasons. Kept separate so the subset relationship
# below holds by construction rather than by subtracting names — subtraction
# silently stops being correct the moment a name is added to one set and not
# the other.
_SHARED_STATE_MODULES = frozenset(
    {
        # Reason 2: asserts on unscoped global counts (#1425).
        "test_rls_policies.py",
        # Reason 1: `Base.metadata.create_all` against the shared database, which
        # leaves tables that a module running `alembic upgrade head` afterwards
        # collides with ("relation \"users\" already exists"). Surfaced when
        # #1429 made that create_all succeed — before then it failed on a missing
        # schema and never got far enough to leave anything behind.
        "test_tenant_context_seam.py",
        # Reason 1 again, one file over: `Base.metadata.create_all` on the shared
        # database (`:53-61`), leaving `users`/`shops` with no `alembic_version`
        # row. Same defect as the seam module; found by the #1425 map rather than
        # by another red build (#1429).
        "test_tenant_context_integration.py",
        # Reason 2 again: seeds two full tenants for the W7-bis evidence fixture
        # (#1483). test_rls_policies.py was isolated for asserting unscoped
        # global counts, and these rows would corrupt exactly that class of
        # assertion from any module sharing the database.
        "test_two_tenant_fixture.py",
        # Reason 2 again: uses the same seeding fixture (#1487).
        "test_fleet_enumeration_functions.py",
        # Reason 2 again: seeds two tenants for #1488 (impact_reader per-tenant context).
        "test_impact_reader_two_tenant.py",
        # Reason 2 again: uses the two-tenant seeding fixture to prove reaper works
        # as juli_app on both tenants (#1489).
        "test_reaper_two_tenant.py",
        # Reason 2 again: seeds two tenants to prove a scope's GUC does not
        # outlive the scope (#1495).
        "test_shop_scope_guc_lifecycle.py",
        # Reason 2 again: seeds two tenants for #1514 (credential_refresh_beat per-tenant context).
        "test_credential_refresh_beat_two_tenant.py",
        # Reason 2 again: seeds two tenants for fast track P61-D
        # (the targeted fetch signs with each shop's own credential, as juli_app).
        "test_targeted_fetch_two_shop.py",
        # Reason 2 again: seeds two tenants for fast track P61-D ("Từ chối" through
        # the real app as juli_app: B cannot reject A's card; a repeat is a no-op).
        "test_reject_route_two_tenant.py",
        # Reason 2 again: seeds two tenants for fast track P1-B (per-shop
        # ingestion as juli_app, AC-1.12).
        "test_shop_ingestion_two_tenant.py",
        # Reason 2 again: seeds two tenants for fast track P8-C (write values,
        # rules and revert questions as juli_app, AC-8.3).
        "test_run_changes_two_tenant.py",
        # Reason 2 again: seeds two tenants for fast track P10-B (lever flows,
        # photos, calibration and day-14 verdicts as juli_app, AC-10.2).
        "test_lever_flows_two_tenant.py",
        # Reason 2 again: seeds two tenants for fast track P14-C (per-order
        # cost data written as juli_app under each shop's scope).
        "test_order_costs_two_tenant.py",
        # Reason 2 again: seeds two tenants for fast track P16 (Juli Ops tables,
        # juli_ops role path, SECURITY DEFINER functions, handover).
        "test_ops_console_db.py",
        # Reason 2 again: seeds tenants for fast track P93 (shop_members, the shops
        # policies that read it, invite / remove as juli_app + juli_ops, the backfill).
        "test_shop_team_db.py",
        # Reason 2 again: seeds two tenants for fast track P17 (quick scan and
        # onboarding state written as juli_app under each shop's scope).
        "test_onboarding_speed_two_tenant.py",
        # Reason 2 again: seeds two tenants for fast track P24 (pairing codes,
        # ingest tokens and the normalized ingest rows as juli_app).
        "test_ingest_two_tenant.py",
        # Reason 2 again: the Ops fleet pages (Chi phí, Thời hạn) walk EVERY
        # shop ops_list_shops() returns, 2 round trips per shop (P29), and the
        # module bounds them for its own two tenants. Any earlier module's
        # leftover shops in the shared database (e.g. test_fetch_executor_scope)
        # inflate the count, which is data drift, not a latency regression.
        "test_ops_round_trips.py",
        # Reason 2 again: seeds two tenants for fast track P32-A (the partner
        # reviewer pinned to one shop, read as juli_app through the real app).
        "test_reviewer_two_tenant.py",
        # Reason 2 again: seeds two tenants for fast track P33-F (the ops-only
        # trial_signups table refused to juli_app under each scope).
        "test_trial_signups_two_tenant.py",
        # Reason 1 and 2: fast track P50-B (D68) seeds tenants and DELETES whole
        # accounts through privacy_purge_account, and asserts per-shop counts.
        "test_privacy_db.py",
        # Reason 2 again: seeds two tenants for fast track P61-B (a production
        # write for the enabled shop only, as juli_app, migration 097).
        "test_p61b_production_write_two_shop.py",
        # Reason 2 again: seeds two tenants for fast track P61-F (the agent run's
        # confirmed write goes live for the enabled shop only, as juli_app, plus
        # the deferred migration-101 backfill on the real workflow_runs table).
        "test_p61f_agent_production_write_two_shop.py",
        # Reason 2 again: seeds two tenants for fast track P61-A (agent read
        # built from each shop's own credential, as juli_app).
        "test_agent_read_two_shop.py",
        # Reason 2 again: seeds two tenants for fast track P63 (get_shop_identity
        # through each shop's own read credential, as juli_app).
        "test_agent_shop_identity_two_shop.py",
        # Reason 2 again: fast track P61-E (D71.5) seeds a pre-existing shop, the sandbox
        # shop and a newly connected one (OAuth callback -> ingestion -> approval -> agent
        # run -> product re-read -> impact reader), all as juli_app, and asserts per-shop
        # row counts; the impact reader also walks every shop's executions.
        "test_p61e_any_shop_end_to_end.py",
        # Reason 2 again: fast track P69 seeds the sandbox shop (clearing every other
        # sandbox_write row), a reviewer and a seller, and bounds each route's round trips.
        "test_reviewer_round_trips.py",
        # Reason 2 again: fast track P82 seeds several approved cards of one workflow per
        # shop (each card's latest run, the reviewer's Ngày 0 readings); left on the shared
        # database they block a later downgrade past 062 (uq_action_cards_shop_workflow).
        "test_p82_egress_postgres.py",
        # Reason 1 and 2: D16 seeds two tenants, records webhooks as juli_app, and
        # runs the payload clean-up as the owner over the whole webhook_raw_events
        # archive (it has no shop column), asserting its counts.
        "test_nda_buyer_data_db.py",
        # Reason 2 again: P90 step 4 seeds two Shopee tenants and writes rule versions as
        # juli_app (the versioned import: history + projection in one transaction).
        "test_shop_inputs_db.py",
        # Reason 2 again: P100 S2 loads THE sample shop (one fixed reserved shopee_shop_id, the
        # loader re-uses it and skips the cards once seeded). On a shared database a module that
        # approves a card (sample writes) leaves it approved for the next (end to end), and the
        # reset module deletes the shop's rows under both.
        "test_sample_shop_postgres.py",
        "test_reviewer_sample_writes_postgres.py",
        "test_sample_shop_reset_postgres.py",
        "test_jobs_run_as_app_role.py",  # Reason 2: W49 A3 seeds 2 Shopee + 2 TikTok tenants.
    }
)

_ISOLATED_DATABASE_MODULES = _DESTRUCTIVE_MIGRATION_MODULES | _SHARED_STATE_MODULES


# --------------------------------------------------------------------------
# The shared database has a contract: it is at head before any test runs.
#
# CI's `full-regression` runs TWO pytest invocations against ONE database
# (`pr.yml`): `pytest tests/unit`, then `pytest tests/integration`. Nothing
# migrates it — no alembic step in the workflow, no fixture until now. It has
# only ever worked because some module happened to migrate before a module
# happened to need it, and the current provider is
# `test_agent_approval_concurrency.py` purely because it sorts first.
#
# That accident is why fixing this class kept revealing more of it: #1405 and
# #1429 moved `test_migrations.py` and `test_rls_policies.py` onto private
# databases, and both had been de-facto providers. Each fix deleted the thing
# making the next test pass.
#
# So state it as a contract instead. This runs once per pytest process, which
# means the integration invocation repairs whatever the unit invocation left —
# the two are separate processes, so the second inherits the first's mess.
#
# RESET, don't just upgrade. A bare `alembic upgrade head` cannot recover the
# state that has bitten us twice: tables present from a `create_all` with no
# `alembic_version` row. Alembic starts from base, hits `relation "users"
# already exists`, and dies. Dropping the schemas first makes the outcome the
# same whatever arrived.
#
# The roles/grants step is not optional and not decoration: a fresh Postgres 16
# substrate never auto-grants table privileges to non-owner roles, so migration
# 029's `ALTER DEFAULT PRIVILEGES ... REVOKE ALL` would have nothing to
# counteract and the "born closed" assertions would pass whether or not the
# clause ran (#929). `_reset_to_head` in test_migrations.py documents this; the
# same ordering is reproduced here rather than a bare upgrade.
# --------------------------------------------------------------------------
_RUNTIME_SCHEMAS = ("bronze", "silver", "gold", "ops")


@pytest.fixture(scope="session", autouse=True)
def _shared_database_at_head():
    """Guarantee the shared database is at head before any test runs.

    A no-op for a non-Postgres or cleared DATABASE_URL, so a run without
    Postgres behaves exactly as it does today.
    """
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url.startswith("postgresql"):
        yield
        return

    import sys
    from pathlib import Path

    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, text

    from juli_backend.core.config.runtime import sync_database_url

    repo_root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(repo_root / "agent-runtime" / "scripts" / "ci"))
    from ensure_postgrest_client_roles import (  # noqa: E402
        ensure_roles,
        seed_supabase_bootstrap_grants,
    )

    sync_url = sync_database_url(url)
    engine = create_engine(sync_url, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            # CASCADE because `public` carries the tables every other schema's
            # foreign keys point at; dropping them one at a time would fail on
            # exactly the dependencies this reset exists to clear.
            conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
            for schema in _RUNTIME_SCHEMAS:
                conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
            conn.execute(text("CREATE SCHEMA public"))
    finally:
        engine.dispose()

    ensure_roles(url)
    seed_supabase_bootstrap_grants(url)

    cfg = Config(str(repo_root / "alembic.ini"))
    cfg.set_main_option(
        "script_location",
        str(repo_root / "backend/src/juli_backend/database/migrations"),
    )
    cfg.set_main_option("sqlalchemy.url", sync_url)
    command.upgrade(cfg, "head")

    yield


@pytest.fixture(scope="module", autouse=True)
def _isolated_migration_database(request):
    """Point a destructive-migration module at a database of its own.

    A no-op for every other module, and for a non-Postgres DATABASE_URL, so the
    overwhelming majority of the suite is untouched.

    The swap is done on `os.environ` rather than by handing modules a fixture
    because each of them resolves the URL through its own `_database_url()`
    helper at call time, reading the environment. Converting eleven modules to
    take a fixture would be a far larger and riskier diff for the same effect.
    """
    module_name = os.path.basename(str(getattr(request, "path", request.node.fspath)))
    base_url = os.environ.get("DATABASE_URL", "").strip()

    if module_name not in _ISOLATED_DATABASE_MODULES or not base_url.startswith("postgresql"):
        yield
        return

    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    from juli_backend.core.config.runtime import sync_database_url

    admin_url = make_url(sync_database_url(base_url)).set(database="postgres")

    # Refuse to create/drop databases on a cluster that has not declared itself
    # throwaway — the same discipline #734 established for the downgrades
    # themselves, now on the same axis as the import-time guard above.
    #
    # This used to test locality, and it was the identical mistake corrected
    # there. `CREATE DATABASE` against the production cluster is not made safe
    # by the client being local, and a per-run cloud instance is exactly as
    # disposable as a service container. Testing locality here would also have
    # made an ephemeral cloud substrate unreachable for the eleven isolated
    # modules while claiming to protect them.
    #
    # `_require_disposable_test_database()` has already cleared or rejected an
    # unmarked URL before collection, so this is defence in depth against a test
    # that sets DATABASE_URL itself afterwards.
    if os.environ.get(DISPOSABLE_MARKER, "").strip() != "1":
        raise NonDisposableTestDatabaseError(
            "Refusing to CREATE/DROP databases on the cluster at "
            f"{admin_url.host or 'localhost'!r}: it has not declared itself "
            f"disposable. Set {DISPOSABLE_MARKER}=1 only for a cluster you are "
            "willing to lose."
        )

    # Postgres identifiers cap at 63 bytes; the stem keeps failures legible in
    # `\l` output when a run is interrupted before teardown.
    stem = module_name.removeprefix("test_").removesuffix(".py")[:28]
    db_name = f"juli_iso_{stem}_{uuid.uuid4().hex[:8]}"

    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}"'))
        conn.execute(text(f'CREATE DATABASE "{db_name}"'))
    admin.dispose()

    isolated = make_url(sync_database_url(base_url)).set(database=db_name)
    # `str(URL)` masks the password as `***`; render_as_string(hide_password=False)
    # is required or every connection authenticates with a literal `***`. Same
    # defect as #1121 and #1131 (see test_agent_runner_concurrency.py).
    previous = os.environ["DATABASE_URL"]
    os.environ["DATABASE_URL"] = isolated.render_as_string(hide_password=False)
    # DATABASE_DIRECT_URL too, whenever it is set. Alembic's env.py resolves its
    # URL through `migration_database_url`, which PREFERS DATABASE_DIRECT_URL
    # (#1575) over the `sqlalchemy.url` a test's own Config sets. Swapping only
    # DATABASE_URL sent every `command.upgrade`/`downgrade` in an isolated module
    # to the SHARED database while the module's engine read the empty private one
    # -- "relation public.workflow_runs does not exist" right after
    # `postgres_at_head`. CI never set DATABASE_DIRECT_URL, so it never showed;
    # fasttrack/check.sh pins both (so a .env cannot point alembic at production).
    previous_direct = os.environ.get("DATABASE_DIRECT_URL")
    if previous_direct:
        os.environ["DATABASE_DIRECT_URL"] = os.environ["DATABASE_URL"]
    try:
        yield
    finally:
        os.environ["DATABASE_URL"] = previous
        if previous_direct:
            os.environ["DATABASE_DIRECT_URL"] = previous_direct
        admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
        with admin.connect() as conn:
            # Terminate stragglers first: a leaked connection makes DROP DATABASE
            # fail, and a leaked database is what creates the cross-database
            # juli_app grant that #1406 had to tolerate.
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :name AND pid <> pg_backend_pid()"
                ),
                {"name": db_name},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}"'))
        admin.dispose()


@pytest.fixture
def app_key():
    return "test_app_key_12345"


@pytest.fixture
def app_secret():
    return "test_app_secret_67890"


@pytest.fixture
def access_token():
    return "ROW_test_access_token"


@pytest.fixture
def refresh_token():
    return "ROW_test_refresh_token"


@pytest.fixture
def shop_id():
    return "shop_001"


@pytest.fixture
def tiktok_config(app_key, app_secret):
    return {
        "app_key": app_key,
        "app_secret": app_secret,
        "base_url": "https://open-api.tiktokglobalshop.com",
    }


@pytest.fixture(autouse=True)
def _forget_cached_ops_staff():
    """The Ops caches are process-wide; no test may inherit one.

    P22: the resolved staff. P29: the signed-in user (cleared with the staff),
    each shop's cap + tunables, and the system banner figure.
    """
    from juli_backend.services.ops.settings import forget_cap_and_tunables
    from juli_backend.services.ops.staff import clear_staff_cache
    from juli_backend.services.ops.system_cap import forget_banner

    def forget() -> None:
        clear_staff_cache()
        forget_cap_and_tunables()
        forget_banner()

    forget()
    yield
    forget()
