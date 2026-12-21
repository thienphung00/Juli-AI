"""SAPI-C1 S4 / S5: migration 159, ``shopee_credentials`` (spec v3 §6.4 row 1, §11 C1).

- the revision id fits alembic (<= 32), chains on 158, the tree keeps ONE head, deferred 101
  now chains on 159; literal SQL only (no f-string, bandit B608);
- one tenant-direct table with RLS on ``shop_id = app_current_shop_id()``; ``juli_app`` SELECT,
  INSERT, UPDATE (refresh, reconnect, revoke), never DELETE; unique (shop, app, environment);
- the columns are §6.4 row 1 exactly (plus ``id`` and ``created_at``);
- the cross-tenant enumerator is a SECURITY DEFINER function with a pinned search_path that
  returns NO token column;
- the ORM matches the migration.

Postgres claims (RLS, the definer function, encryption at rest) live in
``tests/integration/test_shopee_credentials_pg.py`` (``fasttrack/bin/pg-test.sh``).
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

from tests.support.migration_tail import deferred_tail_down_revision, versions_head

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "backend/src/juli_backend"
MIGRATION = SRC / "database/migrations/versions/159_sapi_shopee_credentials.py"
DEFERRED = SRC / "database/migrations/deferred/101_write_mode_backfill.py"
F_STRING = re.compile(r"(?<![\w'])f[\"']")

SPEC_COLUMNS = {
    "shop_id",
    "business_id",
    "app",
    "terms_pending",
    "shopee_shop_id",
    "main_account_id",
    "merchant_id",
    "access_token",
    "refresh_token",
    "access_expires_at",
    "grant_expires_at",
    "status",
    "environment",
    "last_refreshed_at",
    "last_error",
}


def _module():
    spec = importlib.util.spec_from_file_location("m159", MIGRATION)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _body(fn: str) -> str:
    return MIGRATION.read_text("utf-8").split(f"def {fn}")[1].split("\ndef ")[0]


def _flat(sql: str) -> str:
    return " ".join(sql.split())


def test_159_fits_alembic_chains_on_158_and_the_tree_keeps_one_head():
    """The head is never pinned (the 158 precedent): 160 chains on 159; one head only."""
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    mig = _module()
    assert mig.revision == "159_sapi_shopee_credentials" and len(mig.revision) <= 32
    assert mig.down_revision == "158_b12_tiktok_ads_daily"
    script = ScriptDirectory.from_config(Config(str(REPO / "alembic.ini")))
    assert len(script.get_heads()) == 1
    assert mig.revision in {r.revision for r in script.walk_revisions()}


def test_deferred_101_chains_on_the_head():
    text = DEFERRED.read_text("utf-8")
    assert deferred_tail_down_revision() in text
    assert f"Revises: {versions_head()}" in text


def test_the_sql_is_literal():
    assert F_STRING.findall(MIGRATION.read_text("utf-8")) == []


def test_rls_by_shop_and_juli_app_select_insert_update_without_delete():
    up = _flat(_body("upgrade"))
    table = "shopee_credentials"
    assert f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY" in up
    for verb in ("SELECT", "INSERT", "UPDATE"):
        assert f"CREATE POLICY {table}_{verb.lower()}_public ON public.{table} FOR {verb}" in up
    assert f"GRANT SELECT, INSERT, UPDATE ON public.{table} TO juli_app;" in up
    assert "DELETE" not in up
    assert "FORCE ROW LEVEL SECURITY" not in up
    down = _flat(_body("downgrade"))
    assert f"REVOKE ALL ON public.{table} FROM juli_app;" in down
    assert f'op.drop_table("{table}")' in down
    assert "DROP FUNCTION IF EXISTS public.enumerate_shopee_grants()" in down


def test_unique_on_shop_app_environment_and_checked_enums():
    up = _body("upgrade")
    assert '"shop_id", "app", "environment"' in up
    assert "app IN ('erp', 'ads', 'ams')" in up
    assert "status IN ('active', 'needs_reauth', 'revoked')" in up
    assert "environment IN ('sandbox', 'live')" in up
    assert "app = 'ams' OR NOT terms_pending" in up


def test_the_enumerator_is_a_pinned_definer_and_returns_no_token():
    up = _flat(_body("upgrade"))
    fn = up.split("CREATE OR REPLACE FUNCTION public.enumerate_shopee_grants()")[1]
    fn = fn.split("$fn$;")[0]
    assert "SECURITY DEFINER" in fn
    assert "SET search_path = pg_catalog, public" in fn
    assert "token" not in fn.replace("out_", "")
    assert "c.status = 'active'" in fn
    assert "REVOKE ALL ON FUNCTION public.enumerate_shopee_grants() FROM PUBLIC" in up
    assert "GRANT EXECUTE ON FUNCTION public.enumerate_shopee_grants() TO juli_app" in up


def test_the_table_is_classified_tenant_direct():
    from juli_backend.database.tenant_scoped_tables import TABLE_CLASSIFICATION_MAP

    assert TABLE_CLASSIFICATION_MAP[("public", "shopee_credentials")] == "tenant_direct"


def test_the_orm_matches_the_spec_columns():
    from juli_backend.models.shopee_credentials import ShopeeCredential

    cols = set(ShopeeCredential.__table__.c.keys())
    assert cols == SPEC_COLUMNS | {"id", "created_at"}
    c = ShopeeCredential.__table__.c
    assert not c.access_token.nullable and not c.refresh_token.nullable
    assert c.grant_expires_at.nullable  # unknown != 0: NULL until Shopee tells us
    up = _body("upgrade")
    for name in cols:
        assert f'"{name}"' in up, name
