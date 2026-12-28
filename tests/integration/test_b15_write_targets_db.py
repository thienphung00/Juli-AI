"""ETL-B15 on Postgres: migration 171, shop-level production-write rows (ADR-085 §3, D626).

At head: ``tiktok_product_id`` is nullable and ``target_id`` exists on both
``production_write_authorizations`` and ``production_write_audit``, each with its shop-level
CHECK, and ``production_write_shops.enabled`` is boolean NOT NULL DEFAULT true. The migration's
downgrade removes all of it and restores NOT NULL, and its upgrade puts it back (one owner
transaction, rolled back: the shared database stays at head). The CHECK refuses a product-less row
for a product-level kind and takes one for a shop-level kind. Synthetic, no shop data.
"""

from __future__ import annotations

import importlib.util
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.support.postgres import requires_postgres

pytestmark = [requires_postgres]

REPO = Path(__file__).resolve().parents[2]
MIGRATION = (
    REPO / "backend/src/juli_backend/database/migrations/versions/171_b15_tiktok_write_targets.py"
)
TABLES = ("production_write_authorizations", "production_write_audit")
AT_HEAD = {
    "production_write_authorizations": {"tiktok_product_id": "YES", "target_id": "YES"},
    "production_write_audit": {"tiktok_product_id": "YES", "target_id": "YES"},
    "production_write_shops": {"enabled": "NO"},
}
DOWN = {
    "production_write_authorizations": {"tiktok_product_id": "NO"},
    "production_write_audit": {"tiktok_product_id": "NO"},
    "production_write_shops": {},
}


def _module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _shape(conn) -> dict[str, dict[str, str]]:
    rows = conn.execute(
        text(
            "SELECT table_name, column_name, is_nullable FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name IN ("
            "'production_write_authorizations', 'production_write_audit', "
            "'production_write_shops') "
            "AND column_name IN ('tiktok_product_id', 'target_id', 'enabled')"
        )
    )
    shape: dict[str, dict[str, str]] = {name: {} for name in AT_HEAD}
    for table, column, nullable in rows:
        shape[table][column] = nullable
    return shape


def _checks(conn) -> set[str]:
    rows = conn.execute(
        text(
            "SELECT conname FROM pg_constraint WHERE contype = 'c' "
            "AND conname LIKE 'ck_production_write_%_product_or_shop_level'"
        )
    )
    return {name for (name,) in rows}


def test_171_round_trip_on_postgres(owner_engine):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    mod = _module(MIGRATION, "m171_db")
    want_checks = {f"ck_{table}_product_or_shop_level" for table in TABLES}
    with owner_engine.connect() as conn:
        outer = conn.begin()
        try:
            assert _shape(conn) == AT_HEAD
            assert _checks(conn) == want_checks
            with Operations.context(MigrationContext.configure(conn)):
                mod.downgrade()
            assert _shape(conn) == DOWN
            assert _checks(conn) == set()
            with Operations.context(MigrationContext.configure(conn)):
                mod.upgrade()
            assert _shape(conn) == AT_HEAD
            assert _checks(conn) == want_checks
        finally:
            outer.rollback()
    with owner_engine.connect() as conn:  # the rollback left head as it was
        assert _shape(conn) == AT_HEAD


@pytest.mark.parametrize(
    ("kind", "allowed"),
    [("promotion.create_coupon", True), ("product.update_price", False)],
)
def test_the_check_ties_an_empty_product_to_the_shop_level_kinds(owner_engine, kind, allowed):
    with owner_engine.connect() as conn:
        outer = conn.begin()
        try:
            user_id, shop_id = uuid.uuid4(), uuid.uuid4()
            conn.execute(
                text("INSERT INTO users (id, phone) VALUES (:id, :phone)"),
                {"id": user_id, "phone": f"+8499{uuid.uuid4().int % 10**7:07d}"},
            )
            conn.execute(
                text("INSERT INTO shops (id, user_id, shop_name) VALUES (:id, :user, 'b15')"),
                {"id": shop_id, "user": user_id},
            )
            insert = text(
                "INSERT INTO production_write_authorizations "
                "(id, shop_id, tiktok_product_id, mutation_kind, target_id, authorized_by, "
                "expires_at) VALUES (:id, :shop, NULL, :kind, 'new', 'test', now())"
            )
            params = {"id": uuid.uuid4(), "shop": shop_id, "kind": kind}
            if allowed:
                conn.execute(insert, params)
                count = conn.execute(
                    text(
                        "SELECT count(*) FROM production_write_authorizations "
                        "WHERE shop_id = :shop AND tiktok_product_id IS NULL"
                    ),
                    {"shop": shop_id},
                ).scalar_one()
                assert count == 1
            else:
                with pytest.raises(IntegrityError) as refused:
                    conn.execute(insert, params)
                assert "ck_production_write_authorizations_product_or_shop_level" in str(
                    refused.value
                )
        finally:
            outer.rollback()
