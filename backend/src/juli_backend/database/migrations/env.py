from collections.abc import MutableMapping
from logging.config import fileConfig
from typing import Literal

from alembic import context
from sqlalchemy import engine_from_config, pool

from juli_backend.core.config.runtime import migration_database_url
from juli_backend.database.database import Base
from juli_backend.models.models import Shop, TikTokCredential, User  # noqa: F401 — register models

config = context.config

# DATABASE_DIRECT_URL first, then DATABASE_URL (#1575).
#
# This read DATABASE_URL directly, which since #1339's cutover is the non-owner
# runtime role `juli_app`. It cannot read public.alembic_version, so alembic
# failed before applying anything — while every other step in the migration path
# (pg_dump, row counts, the revision read) resolved through the helper and
# correctly used the owner. The backup and the migration ran as two roles.
#
# The precedence lives in migration_database_url so this file and
# safe_alembic_helpers cannot drift apart again.
config.set_main_option(
    "sqlalchemy.url",
    migration_database_url(default="postgresql://localhost/juli"),
)

# disable_existing_loggers=False: fileConfig() defaults to True, which sets
# logger.disabled = True on every already-created logger not named in alembic.ini.
# When the migration chain runs in-process (e.g. a test fixture), that permanently
# kills every juli_backend.* logger for the rest of the process — see #1019. Do not
# remove this kwarg "for cleanliness"; that reintroduces the bug.
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata

# Autogenerate scope (P2-G1). Without include_schemas every model table in the
# medallion schemas showed as "add_table" (a false positive), and the comparison
# reflected only `public`. These filters only affect autogenerate / compare_metadata;
# `alembic upgrade` never calls them.
#
# Schemas the app owns: `public` (the default; alembic passes it as None) and the
# medallion schemas created by migration 021. Anything else on the cluster
# (Supabase's auth/storage/realtime, extensions) is not ours to diff.
APP_SCHEMAS: frozenset[str | None] = frozenset({None, "public", "bronze", "silver", "gold", "ops"})

# Reflected-only legacy tables: created by migrations, no model, may hold prod rows.
# Without this list autogenerate emits DROP TABLE for each. Names are explicit and
# schema-qualified on purpose: no pattern, so a new table can never hide here.
LEGACY_TABLES_WITHOUT_MODEL: frozenset[tuple[str, str]] = frozenset(
    {
        # Migration-era public copy; the model now lives in silver.orders.
        ("public", "orders"),
        # Migration-era public copy; the model now lives in silver.returns.
        ("public", "returns"),
        # Migration 069 only; the run audit trail has no ORM model.
        ("public", "run_act_records"),
        # Migration 069 only; the run checklist has no ORM model.
        ("public", "run_checklist_items"),
        # Migration 021 only; ML feature store with no ORM model yet (DEBT P60-1a).
        ("gold", "ml_feature_snapshots"),
    }
)


def include_name(
    name: str | None,
    type_: Literal[
        "schema", "table", "column", "index", "unique_constraint", "foreign_key_constraint"
    ],
    parent_names: MutableMapping[
        Literal["schema_name", "table_name", "schema_qualified_table_name"], str | None
    ],
) -> bool:
    """Reflection filter: app schemas only, minus the legacy tables above."""
    if type_ == "schema":
        return name in APP_SCHEMAS
    if type_ == "table":
        schema = parent_names.get("schema_name") or "public"
        return (schema, str(name)) not in LEGACY_TABLES_WITHOUT_MODEL
    return True


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_schemas=True,
        include_name=include_name,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_schemas=True,
            include_name=include_name,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
