"""Batch 10 TD-02 (owner D339 1a): migration 152, ``juli_app`` cannot change what a shop IS.

- the revision id fits alembic (<= 32), chains on 151, the tree keeps ONE head (none pinned);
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

from juli_backend.services.ingest import read_days
from tests.support.postgres import RUNTIME_ROLE, owner_sync_engine, requires_postgres

REPO = Path(__file__).resolve().parents[2]
VERSIONS = REPO / "backend/src/juli_backend/database/migrations/versions"
MIGRATION = VERSIONS / "152_b10_shop_identity_lock.py"

#: the columns ``juli_app`` may UPDATE after 152 (the app's writes; see the migration docstring)
SHOPS_COLUMNS = ("is_active", "updated_at")
TOKEN_COLUMNS = ("revoked_at", "revoked_reason", "superseded_at", "install_id", "last_used_at")
#: owner Q118 (batch 10): the settled re-read moves only ``captured_at`` on a raw payload
RAW_COLUMNS = ("captured_at",)

#: a Python f-string opener (``f"`` / ``f'``)
F_STRING = re.compile(r"(?<![\w'])f[\"']")


def _module():
    spec = importlib.util.spec_from_file_location("m152", MIGRATION)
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


def test_152_fits_alembic_chains_on_151_and_the_tree_keeps_one_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    mig = _module()
    assert mig.revision == "152_b10_shop_identity_lock" and len(mig.revision) <= 32
    assert mig.down_revision == "151_b9_connector_read_lease"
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
    # owner Q118: the raw payloads get captured_at only, behind a shop-scoped UPDATE policy
    raw_grant = "GRANT UPDATE (captured_at) ON public.ingest_raw_payloads TO juli_app;"
    assert up.count(raw_grant) == 1
    assert (
        "CREATE POLICY ingest_raw_payloads_update_public ON public.ingest_raw_payloads "
        "FOR UPDATE USING (shop_id = public.app_current_shop_id()) "
        "WITH CHECK (shop_id = public.app_current_shop_id())"
    ) in up
    # nothing else of these tables is granted UPDATE
    assert len(re.findall(r"GRANT UPDATE", up)) == 3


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
    assert (
        "DROP POLICY IF EXISTS ingest_raw_payloads_update_public ON public.ingest_raw_payloads"
    ) in down
    assert "REVOKE UPDATE ON public.ingest_raw_payloads FROM juli_app;" in down


def test_the_additive_gate_accepts_152():
    """deploy.sh refuses a release the gate refuses (the REVOKE / GRANT pairs and the function)."""
    import subprocess
    import sys

    gate = REPO / "infra/scripts/migration_additive_gate.py"
    done = subprocess.run(  # noqa: S603 - fixed interpreter, fixed repo script and files
        [
            sys.executable,
            str(gate),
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
            "VALUES (:id, :user_id, 'b10 152 test', 'tiktok', :kind)"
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
        {
            "id": uuid.uuid4(),
            "s": shop_id,
            "m": f"b10-152-{uuid.uuid4().hex[:12]}",
            "c": capability,
        },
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
    for table, columns in (
        ("shops", SHOPS_COLUMNS),
        ("ingest_tokens", TOKEN_COLUMNS),
        ("ingest_raw_payloads", RAW_COLUMNS),
    ):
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


# ---------------------------------------------------- raw payloads (owner Q118, batch 10)


#: the settling datasets whose duplicate posts hit the missing grant in prod (owner Q118), then
#: every settling dataset the re-read moves (``read_days.SETTLING_DATASETS``)
SETTLING_SEEN = ("shop_overview", "ads_campaign_daily")
SETTLING_ALL = tuple(sorted(set(SETTLING_SEEN) | read_days.SETTLING_DATASETS))


def test_the_prod_datasets_are_settling_datasets():
    assert set(SETTLING_SEEN) <= read_days.SETTLING_DATASETS


def _raw(conn: Connection, shop_id: uuid.UUID, dataset: str = "shop_overview") -> uuid.UUID:
    """One raw payload of ``shop_id``, captured a day ago (the owner role writes it)."""
    raw_id = uuid.uuid4()
    conn.execute(
        text(
            "INSERT INTO public.ingest_raw_payloads (id, shop_id, platform, dataset, source, "
            "source_version, captured_at, received_at, period_start, period_end, granularity, "
            "order_type, content_hash, row_count, payload) VALUES (:id, :s, 'shopee', :d, "
            "'extension', '0.3.40', now() - interval '1 day', now(), current_date, current_date, "
            "'day', 'none', :h, 0, '{}'::jsonb)"
        ),
        {"id": raw_id, "s": shop_id, "d": dataset, "h": uuid.uuid4().hex * 2},
    )
    return raw_id


def _captured_moved(conn: Connection, raw_id: uuid.UUID, *, shop: uuid.UUID) -> int:
    """The settled re-read's UPDATE as juli_app under ``shop``'s scope; the rows it moved."""
    with conn.begin_nested() as nested:
        _as_app(conn, shop=shop)
        moved = conn.execute(
            text(
                "UPDATE public.ingest_raw_payloads SET captured_at = now() "
                "WHERE id = :r AND captured_at < now()"
            ),
            {"r": raw_id},
        ).rowcount
        conn.execute(text("RESET ROLE"))
        nested.commit()
    return int(moved)


@requires_postgres
@pytest.mark.parametrize("dataset", SETTLING_ALL)
def test_pg_a_duplicate_settling_post_moves_its_own_shops_captured_at(conn, dataset):
    shop = _shop(conn, _user(conn))
    raw_id = _raw(conn, shop, dataset)

    assert _captured_moved(conn, raw_id, shop=shop) == 1


@requires_postgres
@pytest.mark.parametrize("dataset", SETTLING_ALL)
def test_pg_juli_app_cannot_move_another_shops_captured_at(conn, dataset):
    mine, theirs = _shop(conn, _user(conn)), _shop(conn, _user(conn))
    raw_id = _raw(conn, theirs, dataset)

    assert _captured_moved(conn, raw_id, shop=mine) == 0  # the policy hides the row


@requires_postgres
def test_pg_juli_app_updates_no_other_raw_payload_column(conn):
    shop = _shop(conn, _user(conn))
    raw_id = _raw(conn, shop)
    for statement in (
        "UPDATE public.ingest_raw_payloads SET shop_id = shop_id WHERE id = :r",
        "UPDATE public.ingest_raw_payloads SET payload = '{}'::jsonb WHERE id = :r",
        "UPDATE public.ingest_raw_payloads SET row_count = 1 WHERE id = :r",
    ):
        _denied(conn, statement, {"r": raw_id}, shop=shop)
