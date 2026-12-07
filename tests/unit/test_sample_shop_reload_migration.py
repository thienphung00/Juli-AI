"""b5 (owner #335 option a): migration 144, the sample shop reload's owner function.

- the revision id fits alembic (<= 32), chains on 143, the tree keeps ONE head (none pinned);
- literal SQL only; ONE SECURITY DEFINER function with a pinned search_path, EXECUTE revoked from
  PUBLIC and granted to juli_app only; it takes no shop id; downgrade drops it;
- its table list is exactly the loader's ``reset.GENERATED_TABLES``;
- on Postgres (the owner's / CI's run, ``fasttrack/bin/pg-test.sh``): it refuses a real, an
  out-of-range or a credentialed shop and writes nothing; it deletes the sample shop's generated
  rows only (another shop's rows and the shop's kept rows stay); juli_app can execute, PUBLIC
  cannot."""

from __future__ import annotations

import importlib.util
import re
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from juli_backend.services.sample_shop.reset import GENERATED_TABLES
from tests.support.postgres import RUNTIME_ROLE, owner_sync_engine, requires_postgres

REPO = Path(__file__).resolve().parents[2]
MIGRATION = (
    REPO / "backend/src/juli_backend/database/migrations/versions/144_sample_shop_reload_fn.py"
)


def _module():
    spec = importlib.util.spec_from_file_location("m144", MIGRATION)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


#: a Python f-string opener (``f"`` / ``f'``); the SQL's ``contype = 'f'`` is not one
F_STRING = re.compile(r"(?<![\w'])f[\"']")


def _body(fn: str) -> str:
    return MIGRATION.read_text("utf-8").split(f"def {fn}")[1].split("\ndef ")[0]


def test_144_fits_alembic_chains_on_143_and_the_tree_keeps_one_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    mig = _module()
    assert mig.revision == "144_sample_shop_reload_fn" and len(mig.revision) <= 32
    assert mig.down_revision == "143_order_status_nullable"
    script = ScriptDirectory.from_config(Config(str(REPO / "alembic.ini")))
    assert len(script.get_heads()) == 1
    assert mig.revision in {r.revision for r in script.walk_revisions()}


def test_upgrade_is_one_literal_security_definer_function_for_juli_app_only():
    up = _body("upgrade")
    assert not F_STRING.search(up)  # literal SQL (bandit B608)
    assert up.count("CREATE OR REPLACE FUNCTION") == 1
    assert "public.sample_shop_replace_generated(p_delete boolean)" in up
    assert "SECURITY DEFINER SET search_path = pg_catalog, public" in up
    assert "REVOKE ALL ON FUNCTION public.sample_shop_replace_generated(boolean) FROM PUBLIC" in up
    grants = re.findall(r"GRANT EXECUTE ON FUNCTION [^;]+ TO (\w+)", up)
    assert grants == ["juli_app"]
    # it never takes a shop id from its caller: the one parameter is the delete switch
    assert re.findall(r"sample_shop_replace_generated\(([^)]*)\)", up) == [
        "p_delete boolean",
        "boolean",
        "boolean",
    ]
    # the guards: kind, platform, reserved range, credentials
    for guard in (
        "s.kind = 'sample'",
        "s.platform = 'shopee'",
        "BETWEEN 990000000000 AND 990000000999",
        "public.tiktok_credentials",
        "public.ingest_tokens",
        "public.production_write_shops",
    ):
        assert guard in up, guard


def test_the_reserved_range_in_the_function_is_the_catalogues():
    from juli_backend.services.sample_shop.catalog import (
        SAMPLE_SHOPEE_SHOP_ID_MAX,
        SAMPLE_SHOPEE_SHOP_ID_MIN,
    )

    assert f"BETWEEN {SAMPLE_SHOPEE_SHOP_ID_MIN} AND {SAMPLE_SHOPEE_SHOP_ID_MAX}" in _body(
        "upgrade"
    )


def test_the_function_deletes_exactly_the_loaders_generated_tables():
    up = _body("upgrade")
    listed = up.split("v_tables text[] := ARRAY[")[1].split("];")[0]
    tables = set(re.findall(r"'([a-z_]+\.[a-z_]+)'", listed))
    assert tables == set(GENERATED_TABLES)


def test_downgrade_drops_the_function():
    down = _body("downgrade")
    assert not F_STRING.search(down)
    assert "DROP FUNCTION IF EXISTS public.sample_shop_replace_generated(boolean)" in down


# ------------------------------------------------------------------------------- Postgres
SAMPLE_ID = "990000000777"


@pytest.fixture
def conn() -> Iterator[Connection]:
    """One owner transaction, rolled back at the end: the shared database keeps no row."""
    with owner_sync_engine() as engine, engine.connect() as connection:
        outer = connection.begin()
        try:
            # no other sample shop in the reserved range may exist inside this transaction
            connection.execute(
                text(
                    "UPDATE public.shops SET kind = 'real' WHERE kind = 'sample' "
                    "AND shopee_shop_id LIKE '990000000%'"
                )
            )
            yield connection
        finally:
            outer.rollback()


def _shop(conn: Connection, *, shopee_id: str | None, kind: str) -> uuid.UUID:
    user_id, shop_id = uuid.uuid4(), uuid.uuid4()
    conn.execute(
        text("INSERT INTO public.users (id, phone) VALUES (:id, :phone)"),
        {"id": user_id, "phone": None},
    )
    conn.execute(
        text(
            "INSERT INTO public.shops (id, user_id, shop_name, platform, shopee_shop_id, kind) "
            "VALUES (:id, :user_id, 'b5 test', 'shopee', :shopee_id, :kind)"
        ),
        {"id": shop_id, "user_id": user_id, "shopee_id": shopee_id, "kind": kind},
    )
    for item in ("item-1", "item-2"):
        conn.execute(
            text(
                "INSERT INTO public.stock_history (id, shop_id, item_id, read_at) "
                "VALUES (gen_random_uuid(), :shop, :item, now())"
            ),
            {"shop": shop_id, "item": item},
        )
    return shop_id


def _rows(conn: Connection, table: str, shop_id: uuid.UUID) -> int:
    # table names below are fixed literals of this test, never input
    stmt = {
        "stock_history": "SELECT count(*) FROM public.stock_history WHERE shop_id = :s",
        "shops": "SELECT count(*) FROM public.shops WHERE id = :s",
    }[table]
    return int(conn.execute(text(stmt), {"s": shop_id}).scalar_one())


def _call_as_app(conn: Connection, delete: bool) -> tuple[uuid.UUID, int]:
    with conn.begin_nested():
        conn.execute(text("SET LOCAL ROLE juli_app"))
        row = conn.execute(
            text("SELECT out_shop_id, out_deleted FROM public.sample_shop_replace_generated(:d)"),
            {"d": delete},
        ).one()
        conn.execute(text("RESET ROLE"))
    return uuid.UUID(str(row[0])), int(row[1])


def _refused(conn: Connection, match: str) -> None:
    with pytest.raises(DBAPIError) as excinfo:
        with conn.begin_nested():
            conn.execute(text("SELECT * FROM public.sample_shop_replace_generated(true)"))
    assert "sample shop reload refused" in str(excinfo.value)
    assert match in str(excinfo.value)


@requires_postgres
def test_pg_the_function_exists_and_only_juli_app_may_execute(conn):
    owner_check = text(
        "SELECT p.prosecdef, has_function_privilege(:role, p.oid, 'EXECUTE'), "
        "has_function_privilege('public', p.oid, 'EXECUTE'), "
        "array_to_string(p.proconfig, ',') "
        "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
        "WHERE n.nspname = 'public' AND p.proname = 'sample_shop_replace_generated'"
    )
    definer, app_can, public_can, config = conn.execute(owner_check, {"role": RUNTIME_ROLE}).one()
    assert definer is True and app_can is True and public_can is False
    assert "search_path=pg_catalog, public" in config


@requires_postgres
def test_pg_deletes_the_sample_shops_generated_rows_only(conn):
    sample = _shop(conn, shopee_id=SAMPLE_ID, kind="sample")
    real = _shop(conn, shopee_id="123456789", kind="real")

    found, none_deleted = _call_as_app(conn, delete=False)
    assert (found, none_deleted) == (sample, 0)
    assert _rows(conn, "stock_history", sample) == 2  # p_delete = false writes nothing

    found, deleted = _call_as_app(conn, delete=True)
    assert (found, deleted) == (sample, 2)
    assert _rows(conn, "stock_history", sample) == 0
    assert _rows(conn, "shops", sample) == 1  # the shop row is kept
    assert _rows(conn, "stock_history", real) == 2  # another shop: untouched


@requires_postgres
def test_pg_refuses_with_no_sample_shop_and_writes_nothing(conn):
    real = _shop(conn, shopee_id="123456789", kind="real")
    tagged_out_of_range = _shop(conn, shopee_id="123456790", kind="sample")
    _refused(conn, "no sample shop")
    assert _rows(conn, "stock_history", real) == 2
    assert _rows(conn, "stock_history", tagged_out_of_range) == 2


@requires_postgres
def test_pg_a_reserved_id_on_a_real_shop_is_not_the_sample_shop(conn):
    real = _shop(conn, shopee_id=SAMPLE_ID, kind="real")
    _refused(conn, "no sample shop")
    assert _rows(conn, "stock_history", real) == 2


@requires_postgres
def test_pg_refuses_a_credentialed_sample_shop_and_writes_nothing(conn):
    sample = _shop(conn, shopee_id=SAMPLE_ID, kind="sample")
    conn.execute(
        text(
            "INSERT INTO public.production_write_shops (shop_id, enabled_by) VALUES (:s, 'b5 test')"
        ),
        {"s": sample},
    )
    _refused(conn, "credential")
    assert _rows(conn, "stock_history", sample) == 2


@requires_postgres
def test_pg_refuses_two_sample_shops(conn):
    first = _shop(conn, shopee_id=SAMPLE_ID, kind="sample")
    _shop(conn, shopee_id="990000000778", kind="sample")
    _refused(conn, "2 sample shops")
    assert _rows(conn, "stock_history", first) == 2
