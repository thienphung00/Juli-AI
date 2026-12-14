"""Alembic autogenerate must be safe and honest against a DB at head (P2-G1).

Before this guard, ``compare_metadata`` on a database upgraded to head reported
70 ops, two of them classes of harm:

* every model table in the medallion schemas (bronze/silver/gold/ops) showed as
  ``add_table`` because env.py compared without ``include_schemas`` -- a false
  positive that hid the real drift behind noise;
* the migration-only legacy public tables (no model) showed as ``remove_table``,
  so anyone running ``alembic revision --autogenerate`` would get DROP TABLE for
  tables that may hold production rows.

The test upgrades a throwaway local database to head, then runs the comparison
THROUGH env.py (``EnvironmentContext`` + ``run_env``), so the configure options
under test are exactly the ones autogenerate uses -- not a copy of them.

``DRIFT_CEILING`` is the remaining true drift (type/nullability, index names,
table comments; tracked for Wave C). Fixes only ever lower it.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.environment import EnvironmentContext
from alembic.script import ScriptDirectory
from sqlalchemy import String, Text, create_engine, inspect, text
from sqlalchemy.engine import make_url

from juli_backend.core.config.runtime import sync_database_url
from tests.integration.test_migrations import requires_postgres

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI = REPO_ROOT / "alembic.ini"
SCRIPT_LOCATION = REPO_ROOT / "backend/src/juli_backend/database/migrations"
DISPOSABLE_MARKER = "JULI_TEST_DATABASE_DISPOSABLE"

# Remaining true drift at head after the guard (classes c/d/e/f of
# fasttrack-notes alembic-drift.json). Lower it when Wave C fixes drift; never raise it.
DRIFT_CEILING = 44


def _alembic_config(url: str) -> Config:
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(SCRIPT_LOCATION))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


@pytest.fixture(scope="module")
def head_database_url() -> Iterator[str]:
    """A private database, upgraded to head, dropped afterwards."""
    if os.environ.get(DISPOSABLE_MARKER, "").strip() != "1":
        pytest.skip(f"{DISPOSABLE_MARKER}=1 is required to create a throwaway database")

    from alembic import command

    base = make_url(sync_database_url(os.environ["DATABASE_URL"]))
    db_name = f"juli_autogen_guard_{uuid.uuid4().hex[:8]}"
    admin = create_engine(base.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{db_name}"'))
        # Migrations that read now() assume UTC, the same as CI and prod.
        conn.execute(text(f"ALTER DATABASE \"{db_name}\" SET timezone TO 'UTC'"))

    url = base.set(database=db_name).render_as_string(hide_password=False)
    saved = {k: os.environ.get(k) for k in ("DATABASE_URL", "DATABASE_DIRECT_URL")}
    # env.py resolves its URL via migration_database_url (DIRECT first), so pin both.
    os.environ["DATABASE_URL"] = url
    os.environ["DATABASE_DIRECT_URL"] = url
    try:
        command.upgrade(_alembic_config(url), "head")
        yield url
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'))
        admin.dispose()


def _autogenerate_ops(url: str) -> list[tuple[Any, ...]]:
    """compare_metadata with env.py's own configure() options, flattened."""
    cfg = _alembic_config(url)
    script = ScriptDirectory.from_config(cfg)
    captured: list[Any] = []

    def _compare(_rev: Any, context: Any) -> list[Any]:
        captured.extend(compare_metadata(context, context.opts["target_metadata"]))
        return []

    with EnvironmentContext(cfg, script, fn=_compare):
        script.run_env()

    flat: list[tuple[Any, ...]] = []
    for diff in captured:
        flat.extend(diff if isinstance(diff, list) else [diff])
    return flat


@pytest.fixture(scope="module")
def autogenerate_ops(head_database_url: str) -> list[tuple[Any, ...]]:
    return _autogenerate_ops(head_database_url)


def _length(type_: Any) -> int | None:
    """None = unbounded (TEXT or VARCHAR without length)."""
    if isinstance(type_, String) and not isinstance(type_, Text):
        return type_.length
    return None


def _narrows(existing: Any, new: Any) -> bool:
    if not isinstance(existing, String) or not isinstance(new, String):
        return False
    old_len, new_len = _length(existing), _length(new)
    if new_len is None:
        return False
    return old_len is None or new_len < old_len


@requires_postgres
def test_autogenerate_emits_no_drop_table(autogenerate_ops: list[tuple[Any, ...]]) -> None:
    drops = [
        f"{op[1].schema or 'public'}.{op[1].name}"
        for op in autogenerate_ops
        if op[0] == "remove_table"
    ]
    assert drops == [], f"autogenerate would DROP TABLE: {drops}"


@requires_postgres
def test_autogenerate_adds_no_table_that_exists(
    head_database_url: str, autogenerate_ops: list[tuple[Any, ...]]
) -> None:
    engine = create_engine(head_database_url)
    try:
        insp = inspect(engine)
        existing = [
            f"{op[1].schema or 'public'}.{op[1].name}"
            for op in autogenerate_ops
            if op[0] == "add_table" and insp.has_table(op[1].name, schema=op[1].schema)
        ]
    finally:
        engine.dispose()
    assert existing == [], f"add_table for tables already in the DB: {existing}"


@requires_postgres
def test_autogenerate_never_narrows_a_column(autogenerate_ops: list[tuple[Any, ...]]) -> None:
    narrowing = [
        f"{op[2]}.{op[3]}: {op[5]} -> {op[6]}"
        for op in autogenerate_ops
        if op[0] == "modify_type" and _narrows(op[5], op[6])
    ]
    assert narrowing == [], f"autogenerate would narrow: {narrowing}"


@requires_postgres
def test_autogenerate_drift_stays_under_ceiling(autogenerate_ops: list[tuple[Any, ...]]) -> None:
    kinds = sorted({op[0] for op in autogenerate_ops})
    assert len(autogenerate_ops) <= DRIFT_CEILING, (
        f"{len(autogenerate_ops)} autogenerate ops > ceiling {DRIFT_CEILING}: {kinds}"
    )
