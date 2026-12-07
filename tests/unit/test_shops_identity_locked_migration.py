"""b5 phase 3 (owner #339 1a): migration 145, ``juli_app`` cannot change what a shop IS.

- the revision id fits alembic (<= 32), chains on 144, the tree keeps ONE head (none pinned);
- literal SQL only; ``shops``: table-level REVOKE UPDATE, then UPDATE on ``is_active`` /
  ``updated_at`` only; ``ingest_tokens``: the same, re-granting only the columns the app writes
  (``shop_id`` never); ONE SECURITY DEFINER ``mark_shop_sandbox(uuid)``, ``search_path =
  pg_catalog, pg_temp``, EXECUTE revoked from PUBLIC and granted to juli_app only; downgrade
  restores the table grants and drops the function;
- every column the app's ORM writes is inside the grant (the models' writable columns);
- on Postgres (``fasttrack/bin/pg-test.sh``): juli_app gets ``permission denied`` updating
  ``shops.kind`` / ``shopee_shop_id`` / ``platform`` / ``shop_name`` and ``ingest_tokens.shop_id``,
  and still updates ``shops.is_active`` and the token columns pairing writes;
  ``mark_shop_sandbox`` flips real -> sandbox for a member only, and only when the shop holds a
  ``sandbox_write`` credential (130's backfill rule), never a sample / sandbox shop, and PUBLIC
  cannot execute it."""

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

from tests.support.postgres import RUNTIME_ROLE, owner_sync_engine, requires_postgres

REPO = Path(__file__).resolve().parents[2]
VERSIONS = REPO / "backend/src/juli_backend/database/migrations/versions"
MIGRATION = VERSIONS / "145_shops_identity_locked.py"

#: the columns ``juli_app`` may UPDATE after 145 (the app's writes; see the migration docstring)
SHOPS_COLUMNS = ("is_active", "updated_at")
TOKEN_COLUMNS = ("revoked_at", "revoked_reason", "superseded_at", "install_id", "last_used_at")

#: a Python f-string opener (``f"`` / ``f'``)
F_STRING = re.compile(r"(?<![\w'])f[\"']")


def _module():
    spec = importlib.util.spec_from_file_location("m145", MIGRATION)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _body(fn: str) -> str:
    return MIGRATION.read_text("utf-8").split(f"def {fn}")[1].split("\ndef ")[0]


def _function_body() -> str:
    return _body("upgrade").split("AS $fn$")[1].split("$fn$;")[0]


def _flat(sql: str) -> str:
    return " ".join(sql.split())


def test_145_fits_alembic_chains_on_144_and_the_tree_keeps_one_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    mig = _module()
    assert mig.revision == "145_shops_identity_locked" and len(mig.revision) <= 32
    assert mig.down_revision == "144_sample_shop_reload_fn"
    script = ScriptDirectory.from_config(Config(str(REPO / "alembic.ini")))
    assert len(script.get_heads()) == 1
    assert mig.revision in {r.revision for r in script.walk_revisions()}


def test_upgrade_revokes_the_table_grants_then_grants_only_the_written_columns():
    up = _flat(_body("upgrade"))
    assert not F_STRING.search(_body("upgrade"))  # literal SQL (bandit B608)
    shops_revoke = "REVOKE UPDATE ON public.shops FROM juli_app;"
    shops_grant = f"GRANT UPDATE ({', '.join(SHOPS_COLUMNS)}) ON public.shops TO juli_app;"
    tokens_revoke = "REVOKE UPDATE ON public.ingest_tokens FROM juli_app;"
    tokens_grant = f"GRANT UPDATE ({', '.join(TOKEN_COLUMNS)}) ON public.ingest_tokens TO juli_app;"
    for stmt in (shops_revoke, shops_grant, tokens_revoke, tokens_grant):
        assert up.count(stmt) == 1, stmt
    # a column REVOKE alone does nothing under a table grant: the table REVOKE comes first
    assert up.index(shops_revoke) < up.index(shops_grant)
    assert up.index(tokens_revoke) < up.index(tokens_grant)
    assert "shop_id" not in up.split(tokens_revoke)[1].split(";")[0]
    # nothing else of either table is granted UPDATE
    assert len(re.findall(r"GRANT UPDATE", up)) == 2


def test_the_shops_grant_covers_every_column_the_app_writes():
    """The ORM writes ``is_active`` (pause / reconnect / Ops disconnect) and ``updated_at``
    (``onupdate``); every other column is written by INSERT or a SECURITY DEFINER function."""
    from juli_backend.models.models import Shop

    onupdate = {c.name for c in Shop.__table__.columns if c.onupdate is not None}
    assert onupdate <= set(SHOPS_COLUMNS)


def test_mark_shop_sandbox_is_one_narrow_security_definer_function_for_juli_app_only():
    up = _body("upgrade")
    assert up.count("CREATE OR REPLACE FUNCTION") == 1
    assert "CREATE OR REPLACE FUNCTION public.mark_shop_sandbox(p_shop uuid)" in up
    assert "SECURITY DEFINER\n      SET search_path = pg_catalog, pg_temp\n" in up
    body = _flat(_function_body())
    # only kind 'real' -> 'sandbox' (and the timestamp), only the named shop
    assert "SET kind = 'sandbox', updated_at = pg_catalog.now() WHERE s.id = p_shop" in body
    assert "AND s.kind = 'real'" in body
    assert "'sample'" not in body
    # the user-keyed shops UPDATE policy's predicate (130): business member, shop member, owner
    assert body.count("public.app_current_user_id()") == 6
    for relation in ("public.business_members AS bm", "public.shop_members AS m"):
        assert relation in body, relation
    # security review finding 3: a member's REAL shop flips only when it was connected under a
    # sandbox_write credential (the condition 130's backfill uses), never on membership alone
    assert (
        "AND EXISTS (SELECT 1 FROM public.tiktok_credentials AS c "
        "WHERE c.shop_id = s.id AND c.capability = 'sandbox_write')"
    ) in body
    # with public off the path, every relation and helper is schema-qualified
    named = re.findall(r"\b(?:FROM|JOIN|UPDATE)\s+([a-z_.]+)", body)
    assert {n for n in named if "." not in n} == {"changed"}  # the CTE
    assert "REVOKE ALL ON FUNCTION public.mark_shop_sandbox(uuid) FROM PUBLIC" in up
    assert re.findall(r"GRANT EXECUTE ON FUNCTION [^;]+ TO (\w+)", up) == ["juli_app"]


def test_downgrade_drops_the_function_and_restores_the_table_grants():
    down = _flat(_body("downgrade"))
    assert not F_STRING.search(_body("downgrade"))
    assert "DROP FUNCTION IF EXISTS public.mark_shop_sandbox(uuid)" in down
    assert "GRANT UPDATE ON public.shops TO juli_app;" in down
    assert "GRANT UPDATE ON public.ingest_tokens TO juli_app;" in down


def test_the_additive_gate_accepts_144_and_145():
    """deploy.sh refuses a release the gate refuses. 144's plpgsql once read ``SELECT ... INTO
    v_var`` statements, which the gate takes for a data-moving SELECT INTO."""
    import subprocess
    import sys

    gate = REPO / "infra/scripts/migration_additive_gate.py"
    m144 = VERSIONS / "144_sample_shop_reload_fn.py"
    done = subprocess.run(  # noqa: S603 - fixed interpreter, fixed repo script and files
        [
            sys.executable,
            str(gate),
            "--migration-file",
            str(m144),
            "--migration-file",
            str(MIGRATION),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "ADDITIVE-ONLY: ACCEPTED" in done.stdout


# ------------------------------------------------------------------------------- Postgres


@pytest.fixture
def conn() -> Iterator[Connection]:
    """One owner transaction, rolled back at the end: the shared database keeps no row."""
    with owner_sync_engine() as engine, engine.connect() as connection:
        outer = connection.begin()
        try:
            yield connection
        finally:
            outer.rollback()


def _user(conn: Connection) -> uuid.UUID:
    user_id = uuid.uuid4()
    conn.execute(text("INSERT INTO public.users (id, phone) VALUES (:id, NULL)"), {"id": user_id})
    return user_id


def _shop(conn: Connection, owner: uuid.UUID, *, kind: str = "real") -> uuid.UUID:
    """A shop as its owner's INSERT makes it (the triggers add the owner member / business)."""
    shop_id = uuid.uuid4()
    conn.execute(
        text(
            "INSERT INTO public.shops (id, user_id, shop_name, platform, kind) "
            "VALUES (:id, :user_id, 'b5 145 test', 'tiktok', :kind)"
        ),
        {"id": shop_id, "user_id": owner, "kind": kind},
    )
    return shop_id


def _token(conn: Connection, shop_id: uuid.UUID) -> uuid.UUID:
    token_id = uuid.uuid4()
    conn.execute(
        text(
            "INSERT INTO public.ingest_tokens (id, shop_id, token_hash, platform, created_at, "
            "expires_at) VALUES (:id, :shop, :hash, 'shopee', now(), now() + interval '1 day')"
        ),
        {"id": token_id, "shop": shop_id, "hash": uuid.uuid4().hex * 2},
    )
    return token_id


def _credential(conn: Connection, shop_id: uuid.UUID, capability: str) -> None:
    """A TikTok credential row for ``shop_id`` filed under ``capability``."""
    conn.execute(
        text(
            "INSERT INTO public.tiktok_credentials "
            "(id, shop_id, merchant_authorization_id, capability, access_token, refresh_token, "
            " token_expires_at, status, refresh_count, created_at, updated_at) "
            "VALUES (:id, :s, :m, :c, 'a', 'r', now() + interval '30 days', 'active', 0, "
            " now(), now())"
        ),
        {"id": uuid.uuid4(), "s": shop_id, "m": f"b5-145-{uuid.uuid4().hex[:12]}", "c": capability},
    )


def _kind(conn: Connection, shop_id: uuid.UUID) -> str:
    return str(
        conn.execute(
            text("SELECT kind FROM public.shops WHERE id = :s"), {"s": shop_id}
        ).scalar_one()
    )


def _as_app(conn: Connection, *, user: uuid.UUID | None = None, shop: uuid.UUID | None = None):
    """Inside the caller's savepoint: become juli_app with the GUCs the tenant scopes set."""
    conn.execute(text("SET LOCAL ROLE juli_app"))
    if user is not None:
        conn.execute(text("SELECT set_config('app.current_user_id', :u, true)"), {"u": str(user)})
    if shop is not None:
        conn.execute(text("SELECT set_config('app.current_shop_id', :s, true)"), {"s": str(shop)})


def _denied(conn: Connection, statement: str, params: dict, **scope) -> None:
    with pytest.raises(DBAPIError) as excinfo:
        with conn.begin_nested():
            _as_app(conn, **scope)
            conn.execute(text(statement), params)
    assert "permission denied" in str(excinfo.value)


# statements below are fixed literals of this test, never input
_SHOP_IDENTITY_UPDATES = (
    "UPDATE public.shops SET kind = 'sample' WHERE id = :s",
    "UPDATE public.shops SET shopee_shop_id = '990000000777' WHERE id = :s",
    "UPDATE public.shops SET platform = 'shopee' WHERE id = :s",
    "UPDATE public.shops SET shop_name = 'renamed' WHERE id = :s",
)


@requires_postgres
def test_pg_juli_app_cannot_update_a_shops_identity(conn):
    owner = _user(conn)
    shop = _shop(conn, owner)
    for statement in _SHOP_IDENTITY_UPDATES:
        _denied(conn, statement, {"s": shop}, user=owner)
    assert _kind(conn, shop) == "real"


@requires_postgres
def test_pg_juli_app_still_pauses_and_resumes_a_shop(conn):
    owner = _user(conn)
    shop = _shop(conn, owner)
    with conn.begin_nested():
        _as_app(conn, user=owner)
        changed = conn.execute(
            text("UPDATE public.shops SET is_active = false, updated_at = now() WHERE id = :s"),
            {"s": shop},
        ).rowcount
        conn.execute(text("RESET ROLE"))
    assert changed == 1
    active = conn.execute(
        text("SELECT is_active FROM public.shops WHERE id = :s"), {"s": shop}
    ).scalar_one()
    assert active is False


@requires_postgres
def test_pg_juli_app_cannot_move_an_ingest_token_to_another_shop(conn):
    owner = _user(conn)
    shop, other = _shop(conn, owner), _shop(conn, owner)
    token = _token(conn, shop)
    _denied(
        conn,
        "UPDATE public.ingest_tokens SET shop_id = :o WHERE id = :t",
        {"o": other, "t": token},
        shop=shop,
    )
    _denied(
        conn,
        "UPDATE public.ingest_tokens SET token_hash = 'x' WHERE id = :t",
        {"t": token},
        shop=shop,
    )
    owner_of_token = conn.execute(
        text("SELECT shop_id FROM public.ingest_tokens WHERE id = :t"), {"t": token}
    ).scalar_one()
    assert owner_of_token == shop


@requires_postgres
def test_pg_juli_app_still_revokes_rotates_and_stamps_a_token(conn):
    """pairing.py's writes: revoke, rotation, install-id backfill, last-use stamp."""
    owner = _user(conn)
    shop = _shop(conn, owner)
    token = _token(conn, shop)
    with conn.begin_nested():
        _as_app(conn, shop=shop)
        for statement in (
            "UPDATE public.ingest_tokens SET last_used_at = now() WHERE id = :t",
            "UPDATE public.ingest_tokens SET install_id = 'install-1' WHERE id = :t",
            "UPDATE public.ingest_tokens SET superseded_at = now() WHERE id = :t",
            "UPDATE public.ingest_tokens SET revoked_at = now(), revoked_reason = 'ops' "
            "WHERE id = :t",
        ):
            assert conn.execute(text(statement), {"t": token}).rowcount == 1, statement
        conn.execute(text("RESET ROLE"))
    row = conn.execute(
        text(
            "SELECT last_used_at IS NOT NULL, install_id, superseded_at IS NOT NULL, "
            "revoked_reason FROM public.ingest_tokens WHERE id = :t"
        ),
        {"t": token},
    ).one()
    assert tuple(row) == (True, "install-1", True, "ops")


def _mark(conn: Connection, shop: uuid.UUID, user: uuid.UUID) -> bool:
    with conn.begin_nested():
        _as_app(conn, user=user)
        changed = conn.execute(
            text("SELECT public.mark_shop_sandbox(:s)"), {"s": shop}
        ).scalar_one()
        conn.execute(text("RESET ROLE"))
    return bool(changed)


@requires_postgres
def test_pg_mark_shop_sandbox_flips_a_members_real_shop_only(conn):
    owner, stranger = _user(conn), _user(conn)
    shop = _shop(conn, owner)
    _credential(conn, shop, "sandbox_write")

    assert _mark(conn, shop, stranger) is False  # not a member: nothing changes
    assert _kind(conn, shop) == "real"
    assert _mark(conn, shop, owner) is True
    assert _kind(conn, shop) == "sandbox"
    assert _mark(conn, shop, owner) is False  # already sandbox: never anything else


@requires_postgres
def test_pg_mark_shop_sandbox_needs_a_sandbox_write_credential(conn):
    """Security review finding 3: membership alone never flips a real shop."""
    owner = _user(conn)
    bare, production = _shop(conn, owner), _shop(conn, owner)
    _credential(conn, production, "production_read")

    assert _mark(conn, bare, owner) is False  # no credential at all
    assert _mark(conn, production, owner) is False  # a production credential only
    assert (_kind(conn, bare), _kind(conn, production)) == ("real", "real")

    _credential(conn, bare, "sandbox_write")
    assert _mark(conn, bare, owner) is True
    assert _kind(conn, bare) == "sandbox"


@requires_postgres
def test_pg_mark_shop_sandbox_never_touches_a_sample_or_sandbox_shop(conn):
    owner = _user(conn)
    sample, sandbox = _shop(conn, owner, kind="sample"), _shop(conn, owner, kind="sandbox")
    for shop in (sample, sandbox):
        _credential(conn, shop, "sandbox_write")
    assert _mark(conn, sample, owner) is False
    assert _mark(conn, sandbox, owner) is False
    assert (_kind(conn, sample), _kind(conn, sandbox)) == ("sample", "sandbox")


@requires_postgres
def test_pg_mark_shop_sandbox_without_a_user_scope_changes_nothing(conn):
    owner = _user(conn)
    shop = _shop(conn, owner)
    _credential(conn, shop, "sandbox_write")
    with conn.begin_nested():
        _as_app(conn)
        changed = conn.execute(
            text("SELECT public.mark_shop_sandbox(:s)"), {"s": shop}
        ).scalar_one()
        conn.execute(text("RESET ROLE"))
    assert changed is False and _kind(conn, shop) == "real"


@requires_postgres
def test_pg_only_juli_app_may_execute_mark_shop_sandbox(conn):
    row = conn.execute(
        text(
            "SELECT p.prosecdef, has_function_privilege(:role, p.oid, 'EXECUTE'), "
            "has_function_privilege('public', p.oid, 'EXECUTE'), "
            "array_to_string(p.proconfig, ',') "
            "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
            "WHERE n.nspname = 'public' AND p.proname = 'mark_shop_sandbox'"
        ),
        {"role": RUNTIME_ROLE},
    ).one()
    definer, app_can, public_can, config = row
    assert definer is True and app_can is True and public_can is False
    assert config == "search_path=pg_catalog, pg_temp"


@requires_postgres
def test_pg_the_grants_are_exactly_the_written_columns(conn):
    for table, columns in (("shops", SHOPS_COLUMNS), ("ingest_tokens", TOKEN_COLUMNS)):
        table_level = conn.execute(
            text("SELECT has_table_privilege(:role, :t, 'UPDATE')"),
            {"role": RUNTIME_ROLE, "t": f"public.{table}"},
        ).scalar_one()
        assert table_level is False, table
        granted = set(
            conn.execute(
                text(
                    "SELECT column_name FROM information_schema.column_privileges "
                    "WHERE grantee = :role AND table_schema = 'public' "
                    "AND table_name = :t AND privilege_type = 'UPDATE'"
                ),
                {"role": RUNTIME_ROLE, "t": table},
            ).scalars()
        )
        assert granted == set(columns), table
