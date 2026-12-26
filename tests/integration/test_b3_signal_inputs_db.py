"""ETL-B3 on Postgres: migration 168, the affiliate columns of metric_windows (MIG).

At head both columns exist, nullable, with their types; the migration's downgrade drops them and
its upgrade restores them (one owner transaction, rolled back: the shared database stays at head);
juli_app keeps SELECT / INSERT / DELETE on the table and still has no UPDATE.
Synthetic, no shop data.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

from sqlalchemy import text

from tests.support.postgres import requires_postgres

pytestmark = [requires_postgres]

REPO = Path(__file__).resolve().parents[2]
MIGRATION = REPO / "backend/src/juli_backend/database/migrations/versions/168_b3_signal_inputs.py"
WANT = {"affiliate_gmv": ("numeric", "YES"), "affiliate_orders": ("bigint", "YES")}


def _module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _columns(conn) -> dict[str, tuple[str, str]]:
    rows = conn.execute(
        text(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'metric_windows' "
            "AND column_name IN ('affiliate_gmv', 'affiliate_orders')"
        )
    )
    return {name: (kind, nullable) for name, kind, nullable in rows}


def _privileges(conn) -> tuple[bool, ...] | None:
    if conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = 'juli_app'")).first() is None:
        return None
    return tuple(
        conn.execute(
            text("SELECT has_table_privilege('juli_app', 'public.metric_windows', :p)"),
            {"p": p},
        ).scalar_one()
        for p in ("SELECT", "INSERT", "UPDATE", "DELETE")
    )


def test_168_head_has_the_columns_the_round_trip_works_and_grants_are_unchanged(owner_engine):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    mod = _module(MIGRATION, "m168_db")
    with owner_engine.connect() as conn:
        outer = conn.begin()
        try:
            assert _columns(conn) == WANT
            grants = _privileges(conn)
            assert grants in (None, (True, True, False, True))  # no UPDATE
            with Operations.context(MigrationContext.configure(conn)):
                mod.downgrade()
            assert _columns(conn) == {}
            with Operations.context(MigrationContext.configure(conn)):
                mod.upgrade()
            assert _columns(conn) == WANT
            assert _privileges(conn) == grants
        finally:
            outer.rollback()
    with owner_engine.connect() as conn:  # the rollback left head as it was
        assert _columns(conn) == WANT
