"""Schema/migration checks for #1359 (migration
`042_stop_reason_prompt_pin`) -- ties directly to the
issue's acceptance criteria: revision id length, `down_revision` chained on
`041_stop_reason_diverged`, single migration head, that the migration touches
nothing beyond `ck_workflow_runs_stop_reason`, that
`INSERT ... stop_reason='prompt_version_unrecoverable'` actually succeeds
against the migrated schema (not merely that the constraint text contains the
string), that a bogus value still raises `CheckViolation`, that the
constraint's value list is derived programmatically from `StopReason` rather
than duplicated as a second hardcoded list, and a clean upgrade/downgrade
round trip.

Class of bug (issue #1359): model constraint edited without migration causes
production IntegrityError on the fail-closed code path that writes the value.
Unit tests pass because the test database is built from models.py directly;
production uses Alembic migrations. This whole test file is invisible to issue
tier by necessity -- it needs a real Postgres database and Alembic's upgrade/
downgrade machinery, so tests are Postgres-backed and individually marked
`@pytest.mark.migration_heavy`. File-content assertions still run at issue
tier (no database needed).
"""

from __future__ import annotations

import os
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from juli_backend.core.config.runtime import sync_database_url
from juli_backend.services.agent.status import StopReason
from tests.integration.test_migrations import postgres_at_head, requires_postgres  # noqa: F401
from tests.support.builders import seed_user_row_at_any_revision

__all__ = ["postgres_at_head", "requires_postgres"]

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI = REPO_ROOT / "alembic.ini"
MIGRATIONS_DIR = REPO_ROOT / "backend/src/juli_backend/database/migrations/versions"
MIGRATION_042_PATH = MIGRATIONS_DIR / "042_stop_reason_prompt_pin.py"

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

#: The exact value #1359 needs the constraint to accept -- named explicitly
#: because it is the single fact this whole issue exists to assert, the same
#: way the issue's own acceptance criteria name it literally. Unioned with
#: the *live* `StopReason` enum below.
_PROMPT_VERSION_UNRECOVERABLE = "prompt_version_unrecoverable"


def _database_url() -> str:
    return os.environ.get("DATABASE_URL", "").strip()


def _alembic_config() -> Config:
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option(
        "script_location", str(REPO_ROOT / "backend/src/juli_backend/database/migrations")
    )
    cfg.set_main_option("sqlalchemy.url", sync_database_url(_database_url()))
    return cfg


def _sync_engine() -> Engine:
    return create_engine(sync_database_url(_database_url()), pool_pre_ping=True)


def _assert_local_database_url(url: str) -> None:
    """Refuse to downgrade against anything but a local, disposable Postgres."""
    hostname = urlparse(url).hostname
    if hostname is not None and hostname.lower() not in _LOCAL_HOSTS:
        raise RuntimeError(
            "Refusing a destructive Alembic downgrade against a non-local "
            f"DATABASE_URL host ({hostname}); this test only ever downgrades a "
            "throwaway local database."
        )


def _reset_to_revision(cfg: Config, revision: str) -> None:
    _assert_local_database_url(_database_url())
    command.downgrade(cfg, "base")
    command.upgrade(cfg, revision)


def _seed_shop_and_product(session) -> tuple:
    # Seeded column-by-column, not via the ORM (#1973): the model describes
    # HEAD, and this schema is an older revision that lacks every `shops` /
    # `products` column added since (`shops.tiktok_numeric_shop_id` first). Only
    # columns that exist at every revision from 041 on are named; the rest come
    # from their own server defaults.
    user_id = seed_user_row_at_any_revision(session, "+15550001359")
    shop_id = uuid.uuid4()
    session.execute(
        text("INSERT INTO shops (id, user_id, shop_name) VALUES (:id, :user_id, :name)"),
        {"id": str(shop_id), "user_id": str(user_id), "name": "AGT-W5A-PROMPTPIN #1359 Test Shop"},
    )
    product_id = uuid.uuid4()
    session.execute(
        text(
            "INSERT INTO products (id, shop_id, tiktok_product_id, name, status, update_time) "
            "VALUES (:id, :shop_id, :tpid, :name, 'active', :update_time)"
        ),
        {
            "id": str(product_id),
            "shop_id": str(shop_id),
            "tpid": f"agt-w5a-promptpin-1359-{uuid.uuid4().hex[:8]}",
            "name": "Test Widget 1359",
            "update_time": datetime.now(UTC),
        },
    )
    return SimpleNamespace(id=shop_id), SimpleNamespace(id=product_id)


def _stop_reason_check_sqltext(engine: Engine) -> str:
    inspector = inspect(engine)
    checks = {c["name"]: c["sqltext"] for c in inspector.get_check_constraints("workflow_runs")}
    assert "ck_workflow_runs_stop_reason" in checks, (
        "workflow_runs is missing ck_workflow_runs_stop_reason entirely"
    )
    return checks["ck_workflow_runs_stop_reason"]


def _values_in_check_sqltext(sqltext: str) -> set[str]:
    """Postgres rewrites `col IN (...)` into an ANY(ARRAY[...]) form."""
    return set(re.findall(r"'([^']*)'::character varying", sqltext))


# ---------------------------------------------------------------------------
# File-content assertions -- no database needed.
# ---------------------------------------------------------------------------


def test_migration_042_revision_equals_filename_stem():
    assert MIGRATION_042_PATH.exists(), f"missing {MIGRATION_042_PATH}"
    body = MIGRATION_042_PATH.read_text(encoding="utf-8")
    rev = re.search(r'^revision: str = "([^"]+)"', body, re.M)
    assert rev is not None, "migration 042 has no `revision: str = ...` line"
    assert rev.group(1) == MIGRATION_042_PATH.stem, (
        f"revision id {rev.group(1)!r} must match filename {MIGRATION_042_PATH.stem!r}"
    )
    assert len(rev.group(1)) <= 32, (
        f"revision id {rev.group(1)!r} is {len(rev.group(1))} chars -- "
        "alembic_version.version_num is VARCHAR(32), a longer id fails only "
        "at upgrade time with StringDataRightTruncation"
    )


def test_migration_042_down_revision_is_041():
    body = MIGRATION_042_PATH.read_text(encoding="utf-8")
    down = re.search(r'^down_revision: str \| None = "([^"]+)"', body, re.M)
    assert down is not None, "migration 042 has no string `down_revision`"
    assert down.group(1) == "041_stop_reason_diverged"


def test_migration_042_touches_only_stop_reason_constraint():
    """The issue's "touch no other column, table or constraint" lock."""
    body = MIGRATION_042_PATH.read_text(encoding="utf-8")
    upgrade_body = body.split("def upgrade()", 1)[1].split("def downgrade()", 1)[0]

    forbidden_ops = (
        "add_column",
        "drop_column",
        "create_table",
        "drop_table",
        "alter_column",
        "create_foreign_key",
        "create_index",
        "drop_index",
    )
    for op_name in forbidden_ops:
        assert f"op.{op_name}" not in upgrade_body, (
            f"migration XXX must only touch ck_workflow_runs_stop_reason, found op.{op_name}"
        )

    constraint_names = set(re.findall(r'"(ck_[a-z_]+)"', body))
    assert constraint_names == {"ck_workflow_runs_stop_reason"}, (
        f"migration XXX references unexpected constraint(s): "
        f"{constraint_names - {'ck_workflow_runs_stop_reason'}}"
    )


# ---------------------------------------------------------------------------
# Postgres-backed schema assertions.
# ---------------------------------------------------------------------------


@requires_postgres
@pytest.mark.migration_heavy
def test_prompt_version_unrecoverable_insert_succeeds_at_head(postgres_at_head: Engine):
    """Proof by insertion: `INSERT ... stop_reason='prompt_version_unrecoverable'`
    must succeed against a database migrated through XXX."""
    from sqlalchemy.orm import Session

    from juli_backend.models import models as m

    with Session(postgres_at_head) as session:
        shop, product = _seed_shop_and_product(session)

        run = m.WorkflowRun(
            shop_id=shop.id,
            product_id=product.id,
            state={},
            status="failed",
            stop_reason="prompt_version_unrecoverable",
            prompt_version="optimize_product.v1",
            prompt_sha256="e" * 64,
        )
        session.add(run)
        session.commit()
        session.refresh(run)

        assert run.stop_reason == "prompt_version_unrecoverable"

        # Clean up: this row's `stop_reason` value only fits the migrated
        # constraint. Shared disposable database -- downgrade elsewhere fails on stale data.
        session.delete(run)
        session.commit()


@requires_postgres
@pytest.mark.migration_heavy
def test_bogus_stop_reason_insert_raises_check_violation_at_head(postgres_at_head: Engine):
    """The flip side: widening the constraint must not accept anything."""
    from sqlalchemy.orm import Session

    from juli_backend.models import models as m

    bogus = "not_a_real_stop_reason"
    assert len(bogus) <= 32
    assert bogus not in {reason.value for reason in StopReason}

    with Session(postgres_at_head) as session:
        shop, product = _seed_shop_and_product(session)

        run = m.WorkflowRun(
            shop_id=shop.id,
            product_id=product.id,
            state={},
            status="failed",
            stop_reason=bogus,
            prompt_version="optimize_product.v1",
            prompt_sha256="f" * 64,
        )
        session.add(run)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()


@requires_postgres
@pytest.mark.migration_heavy
def test_stop_reason_constraint_matches_enum_plus_prompt_version_unrecoverable(
    postgres_at_head: Engine,
):
    """Drift-guard: the migrated constraint's value list must equal
    `StopReason`'s members plus `prompt_version_unrecoverable`, derived
    programmatically from the enum."""
    sqltext = _stop_reason_check_sqltext(postgres_at_head)
    actual = _values_in_check_sqltext(sqltext)

    expected = {reason.value for reason in StopReason} | {_PROMPT_VERSION_UNRECOVERABLE}

    assert actual == expected, (
        f"ck_workflow_runs_stop_reason drifted from StopReason: "
        f"db-only={actual - expected} enum-only={expected - actual}"
    )


@requires_postgres
@pytest.mark.migration_heavy
def test_migration_042_upgrade_and_downgrade_round_trip_cleanly():
    """Migration 042's `downgrade()` actually works: at XXX,
    `prompt_version_unrecoverable` is accepted; after downgrading to 041, it
    is rejected again.

    Seeds `workflow_runs` with a raw SQL `INSERT` naming only the columns
    that existed at revisions 041/042 -- not the ORM model, which is always
    mapped to head and would otherwise also try to write the six rollup
    columns #1653 / W8-A / P10-1 added at revision 057, columns that do not
    exist yet at either revision this test resets to. Same reasoning as
    `test_cancel_requested_backfills_false_for_row_seeded_before_036` in
    `test_workflow_runs_schema.py`.
    """
    from sqlalchemy import text
    from sqlalchemy.orm import Session

    cfg = _alembic_config()
    engine = _sync_engine()
    insert_sql = text(
        "INSERT INTO workflow_runs "
        "(id, shop_id, product_id, state, status, stop_reason, prompt_version, prompt_sha256) "
        "VALUES (:id, :shop_id, :product_id, '{}', :status, :stop_reason, "
        ":prompt_version, :prompt_sha256)"
    )
    delete_sql = text("DELETE FROM workflow_runs WHERE id = :id")
    try:
        # Upgrade to the migration before 042 exists
        _reset_to_revision(cfg, "041_stop_reason_diverged")

        with Session(engine) as session:
            shop, product = _seed_shop_and_product(session)
            shop_id, product_id = shop.id, product.id
            session.commit()

        # Now upgrade to 042 and verify the value works
        command.upgrade(cfg, MIGRATION_042_PATH.stem)

        run_id_1 = uuid.uuid4()
        with engine.begin() as conn:
            conn.execute(
                insert_sql,
                {
                    "id": run_id_1,
                    "shop_id": shop_id,
                    "product_id": product_id,
                    "status": "failed",
                    "stop_reason": "prompt_version_unrecoverable",
                    "prompt_version": "optimize_product.v1",
                    "prompt_sha256": "1" * 64,
                },
            )

        # Clean up before downgrade
        with engine.begin() as conn:
            conn.execute(delete_sql, {"id": run_id_1})

        # Downgrade back to 041
        command.downgrade(cfg, "041_stop_reason_diverged")

        run_id_2 = uuid.uuid4()
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    insert_sql,
                    {
                        "id": run_id_2,
                        "shop_id": shop_id,
                        "product_id": product_id,
                        "status": "failed",
                        "stop_reason": "prompt_version_unrecoverable",
                        "prompt_version": "optimize_product.v1",
                        "prompt_sha256": "2" * 64,
                    },
                )

        # Upgrade back to XXX
        command.upgrade(cfg, MIGRATION_042_PATH.stem)

        run_id_3 = uuid.uuid4()
        with engine.begin() as conn:
            conn.execute(
                insert_sql,
                {
                    "id": run_id_3,
                    "shop_id": shop_id,
                    "product_id": product_id,
                    "status": "failed",
                    "stop_reason": "prompt_version_unrecoverable",
                    "prompt_version": "optimize_product.v1",
                    "prompt_sha256": "3" * 64,
                },
            )

        # Clean up
        with engine.begin() as conn:
            conn.execute(delete_sql, {"id": run_id_3})
    finally:
        engine.dispose()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__]))
