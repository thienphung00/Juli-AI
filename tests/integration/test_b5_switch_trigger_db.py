"""ETL-B5-switch-trigger on Postgres: migration 174, the ``bottleneck_engine`` row guard.

A BEFORE INSERT OR UPDATE trigger on ``shop_rules`` refuses (SQLSTATE 42501) any write of the
``bottleneck_engine`` row unless the transaction carries ``juli.bottleneck_engine_writer = on``,
which only ``rules.set_bottleneck_engine`` sets (and clears). DELETE stays allowed; the one
unflagged UPDATE is the privacy erasure's ``set_by_user_id -> NULL``. Synthetic shops only.
The limit, recorded by a test: a session that sets the flag itself passes (a superuser or a
``--disable-triggers`` restore also bypasses a plain trigger).
"""

from __future__ import annotations

import importlib.util
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.services.ops import audit
from juli_backend.services.ops.audit import Actor
from juli_backend.services.ops.staff import StaffMember
from juli_backend.services.shop_rules import rules
from tests.support.postgres import juli_app_async_sessionmaker, requires_postgres

pytestmark = [requires_postgres]

REPO = Path(__file__).resolve().parents[2]
MIGRATION = (
    REPO / "backend/src/juli_backend/database/migrations/versions/174_b5_engine_switch_trigger.py"
)
KEY = "bottleneck_engine"
FLAG = "juli.bottleneck_engine_writer"
TRIGGER = "shop_rules_guard_bottleneck_engine"
OPERATOR = StaffMember(
    id=uuid.uuid4(), email="operator@example.com", role="operator", active=True, user_id=None
)
INSERT = text(
    "INSERT INTO public.shop_rules (id, shop_id, rule_key, scope_ref, value, set_by, set_at) "
    "VALUES (:id, :s, :k, :scope, CAST(:v AS json), 'team', now())"
)
ON_CONFLICT = text(
    "INSERT INTO public.shop_rules (id, shop_id, rule_key, scope_ref, value, set_by, set_at) "
    "VALUES (:id, :s, :k, '', CAST(:v AS json), 'team', now()) "
    "ON CONFLICT (shop_id, rule_key, scope_ref) DO UPDATE SET value = EXCLUDED.value"
)
FLAG_ON = text("SELECT set_config('juli.bottleneck_engine_writer', 'on', true)")
ACTOR = Actor(staff_id=None, email="operator@example.com")
FLAG_NOW = text("SELECT current_setting('juli.bottleneck_engine_writer', true)")


def _module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _shop(owner_engine) -> tuple[uuid.UUID, uuid.UUID]:
    user_id, shop_id = uuid.uuid4(), uuid.uuid4()
    with owner_engine.begin() as conn:
        conn.execute(
            text("INSERT INTO public.users (id, phone) VALUES (:id, NULL)"), {"id": user_id}
        )
        conn.execute(
            text(
                "INSERT INTO public.shops (id, user_id, shop_name, platform, kind) "
                "VALUES (:id, :u, :n, 'shopee', 'real')"
            ),
            {"id": shop_id, "u": user_id, "n": f"b5 synthetic {shop_id.hex[:6]}"},
        )
    return shop_id, user_id


def _seed(owner_engine, shop_id, *, key=KEY, value="true", scope="", user_id=None) -> uuid.UUID:
    """A rule row written by the owner with the flag on (set-up, not the thing under test)."""
    row_id = uuid.uuid4()
    with owner_engine.begin() as conn:
        conn.execute(FLAG_ON)
        conn.execute(INSERT, {"id": row_id, "s": shop_id, "k": key, "scope": scope, "v": value})
        if user_id is not None:
            conn.execute(
                text("UPDATE public.shop_rules SET set_by_user_id = :u WHERE id = :i"),
                {"u": user_id, "i": row_id},
            )
    return row_id


def _row(owner_engine, shop_id, key=KEY):
    with owner_engine.connect() as conn:
        return conn.execute(
            text(
                "SELECT value::text, set_by_user_id FROM public.shop_rules "
                "WHERE shop_id = :s AND rule_key = :k AND scope_ref = ''"
            ),
            {"s": shop_id, "k": key},
        ).one_or_none()


def _refused(excinfo) -> bool:
    orig = excinfo.value.orig
    code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    return code == "42501" and KEY in str(excinfo.value)


def _state(conn) -> tuple:
    fn = conn.execute(
        text("SELECT count(*) FROM pg_proc WHERE proname = :f"), {"f": TRIGGER}
    ).scalar_one()
    trig = conn.execute(
        text(
            "SELECT tgtype, tgenabled FROM pg_trigger "
            "WHERE tgname = :t AND tgrelid = 'public.shop_rules'::regclass"
        ),
        {"t": TRIGGER},
    ).all()
    return fn, [tuple(r) for r in trig]


# tgtype bits: 1 row, 2 before, 4 insert, 16 update; 'O' = enabled (origin, not ALWAYS)
WANT = (1, [(1 | 2 | 4 | 16, "O")])


def test_174_upgrades_downgrades_and_upgrades(owner_engine):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    mod = _module(MIGRATION, "m174_db")
    assert mod.down_revision == "173_i2_category_capture"
    assert mod.FLAG == FLAG == rules.BOTTLENECK_ENGINE_WRITER_GUC
    with owner_engine.connect() as conn:
        outer = conn.begin()
        try:
            assert _state(conn) == WANT
            with Operations.context(MigrationContext.configure(conn)):
                mod.downgrade()
            assert _state(conn) == (0, [])
            with Operations.context(MigrationContext.configure(conn)):
                mod.upgrade()
            assert _state(conn) == WANT
        finally:
            outer.rollback()
    with owner_engine.connect() as conn:
        assert _state(conn) == WANT


async def test_the_ops_writer_succeeds_and_the_audit_row_shares_its_transaction(owner_engine):
    from tests.integration.test_ops_console_db import app_session

    shop_id, _ = _shop(owner_engine)
    async with app_session() as session, with_shop_scope(session, shop_id):
        for on, want in ((True, (False, True)), (False, (True, False)), (True, (False, True))):
            got = await rules.set_bottleneck_engine(
                session, shop_id, on=on, by=OPERATOR, user_id=None
            )  # INSERT in a savepoint, then UPDATE, then UPDATE
            assert got == want
        assert (await session.execute(FLAG_NOW)).scalar_one() in ("", None)
        entry = await audit.record(
            session, ACTOR, "bottleneck_engine_set", shop_id=shop_id,
            before={"on": False}, after={"on": True},
        )  # fmt: skip
        assert entry is not None
        await session.commit()
    assert _row(owner_engine, shop_id)[0] == "true"
    with owner_engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM public.ops_audit_log WHERE shop_id = :s"), {"s": shop_id}
            ).scalar_one()
            == 1
        )


async def _raw(factory, shop_id, stmt, params):
    async with factory() as session, with_shop_scope(session, shop_id):
        await session.execute(stmt, params)
        await session.commit()


async def test_a_raw_insert_is_refused_as_juli_app_and_as_the_owner(owner_engine):
    shop_id, _ = _shop(owner_engine)
    args = {"id": uuid.uuid4(), "s": shop_id, "k": KEY, "scope": "", "v": "true"}
    async with juli_app_async_sessionmaker() as factory:
        with pytest.raises(DBAPIError) as excinfo:
            await _raw(factory, shop_id, INSERT, args)
        assert _refused(excinfo)
    with pytest.raises(DBAPIError) as excinfo, owner_engine.begin() as conn:
        conn.execute(INSERT, args)
    assert _refused(excinfo)
    assert _row(owner_engine, shop_id) is None


async def test_a_raw_update_is_refused_both_ways(owner_engine):
    shop_id, _ = _shop(owner_engine)
    _seed(owner_engine, shop_id, value="true")
    update = text("UPDATE public.shop_rules SET value = CAST(:v AS json) WHERE shop_id = :s")
    async with juli_app_async_sessionmaker() as factory:
        with pytest.raises(DBAPIError) as excinfo:
            await _raw(factory, shop_id, update, {"v": "false", "s": shop_id})
        assert _refused(excinfo)
    assert _row(owner_engine, shop_id)[0] == "true"
    off = _seed(owner_engine, (other := _shop(owner_engine)[0]), value="false")
    with pytest.raises(DBAPIError) as excinfo, owner_engine.begin() as conn:
        conn.execute(update, {"v": "true", "s": other})
    assert _refused(excinfo)
    assert off and _row(owner_engine, other)[0] == "false"


def test_insert_on_conflict_do_update_is_refused_on_both_paths(owner_engine):
    shop_id, _ = _shop(owner_engine)
    args = {"id": uuid.uuid4(), "s": shop_id, "k": KEY, "v": "true"}
    with pytest.raises(DBAPIError) as excinfo, owner_engine.begin() as conn:
        conn.execute(ON_CONFLICT, args)  # no conflict: the BEFORE INSERT event fires
    assert _refused(excinfo)
    assert _row(owner_engine, shop_id) is None
    _seed(owner_engine, shop_id, value="false")
    with pytest.raises(DBAPIError) as excinfo, owner_engine.begin() as conn:
        conn.execute(ON_CONFLICT, args)  # conflict: refused before conflict resolution
    assert _refused(excinfo)
    assert _row(owner_engine, shop_id)[0] == "false"


def test_an_update_that_changes_rule_key_into_the_switch_is_refused(owner_engine):
    shop_id, _ = _shop(owner_engine)
    _seed(owner_engine, shop_id, key="reorder_days", value="3", scope="a")
    with pytest.raises(DBAPIError) as excinfo, owner_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE public.shop_rules SET rule_key = :k, scope_ref = '' "
                "WHERE shop_id = :s AND scope_ref = 'a'"
            ),
            {"k": KEY, "s": shop_id},
        )
    assert _refused(excinfo)
    assert _row(owner_engine, shop_id) is None


def test_other_rule_keys_are_unaffected(owner_engine):
    shop_id, _ = _shop(owner_engine)
    args = {"id": uuid.uuid4(), "s": shop_id, "k": "reorder_days", "scope": "", "v": "3"}
    with owner_engine.begin() as conn:
        conn.execute(INSERT, args)
        conn.execute(
            text("UPDATE public.shop_rules SET value = CAST('4' AS json) WHERE id = :i"),
            {"i": args["id"]},
        )
        conn.execute(ON_CONFLICT, {**args, "id": uuid.uuid4(), "v": "5"})
    assert _row(owner_engine, shop_id, "reorder_days")[0] == "5"


async def test_the_flag_does_not_leak_after_the_writer_commit_or_rollback(owner_engine):
    shop_id, _ = _shop(owner_engine)
    update = text("UPDATE public.shop_rules SET value = CAST('false' AS json) WHERE shop_id = :s")
    async with juli_app_async_sessionmaker() as factory:
        async with factory() as session, with_shop_scope(session, shop_id):
            await rules.set_bottleneck_engine(session, shop_id, on=True, by=OPERATOR, user_id=None)
            with pytest.raises(DBAPIError) as excinfo:  # same transaction, after the writer
                await session.execute(update, {"s": shop_id})
            assert _refused(excinfo)
            await session.rollback()
        # after ROLLBACK the row never existed; write it for real, then check after COMMIT
        async with factory() as session, with_shop_scope(session, shop_id):
            await rules.set_bottleneck_engine(session, shop_id, on=True, by=OPERATOR, user_id=None)
            await session.commit()
        async with factory() as session, with_shop_scope(session, shop_id):
            assert (await session.execute(FLAG_NOW)).scalar_one() in ("", None)
            with pytest.raises(DBAPIError) as excinfo:
                await session.execute(update, {"s": shop_id})
            assert _refused(excinfo)
            await session.rollback()
        async with factory() as session, with_shop_scope(session, shop_id):
            await rules.set_bottleneck_engine(session, shop_id, on=False, by=OPERATOR, user_id=None)
            await session.rollback()
            assert (await session.execute(FLAG_NOW)).scalar_one() in ("", None)
    assert _row(owner_engine, shop_id)[0] == "true"


async def test_two_first_writes_at_once_end_consistent_and_the_flag_is_clear(owner_engine):
    """The loser's savepoint rolls back on the unique key; it re-reads and ends consistent."""
    shop_id, _ = _shop(owner_engine)
    async with juli_app_async_sessionmaker() as factory:
        async with factory() as a, with_shop_scope(a, shop_id):
            await rules.set_bottleneck_engine(a, shop_id, on=True, by=OPERATOR, user_id=None)
            async with factory() as b, with_shop_scope(b, shop_id):
                await a.commit()
                got = await rules.set_bottleneck_engine(
                    b, shop_id, on=False, by=OPERATOR, user_id=None
                )
                assert got == (True, False)
                assert (await b.execute(FLAG_NOW)).scalar_one() in ("", None)
                await b.commit()
    assert _row(owner_engine, shop_id)[0] == "false"


def test_a_session_that_sets_the_flag_itself_passes_the_documented_limit(owner_engine):
    shop_id, _ = _shop(owner_engine)
    with owner_engine.begin() as conn:
        conn.execute(FLAG_ON)
        conn.execute(INSERT, {"id": uuid.uuid4(), "s": shop_id, "k": KEY, "scope": "", "v": "true"})
    assert _row(owner_engine, shop_id)[0] == "true"


def test_erasure_setting_only_set_by_user_id_null_is_allowed(owner_engine):
    shop_id, user_id = _shop(owner_engine)
    _seed(owner_engine, shop_id, user_id=user_id)
    with owner_engine.begin() as conn:  # no flag: the 094 step 4 shape
        conn.execute(
            text("UPDATE public.shop_rules SET set_by_user_id = NULL WHERE set_by_user_id = :u"),
            {"u": user_id},
        )
    assert _row(owner_engine, shop_id) == ("true", None)


@pytest.mark.parametrize(
    "extra",
    ["value = CAST('false' AS json)", "set_by = 'seller'", "scope_ref = 'x'", "set_at = now()"],
)
def test_erasure_that_also_touches_another_column_is_refused(owner_engine, extra):
    shop_id, user_id = _shop(owner_engine)
    _seed(owner_engine, shop_id, user_id=user_id)
    with pytest.raises(DBAPIError) as excinfo, owner_engine.begin() as conn:
        conn.execute(
            text(
                f"UPDATE public.shop_rules SET set_by_user_id = NULL, {extra} "  # nosec B608
                "WHERE set_by_user_id = :u"
            ),
            {"u": user_id},
        )
    assert _refused(excinfo)
    assert _row(owner_engine, shop_id) == ("true", user_id)


def test_delete_and_a_shop_wipe_are_allowed_without_the_flag(owner_engine):
    shop_id, _ = _shop(owner_engine)
    _seed(owner_engine, shop_id)
    _seed(owner_engine, shop_id, key="reorder_days", value="3", scope="a")
    with owner_engine.begin() as conn:
        conn.execute(
            text("DELETE FROM public.shop_rules WHERE shop_id = :s AND rule_key = :k"),
            {"s": shop_id, "k": KEY},
        )
    assert _row(owner_engine, shop_id) is None
    _seed(owner_engine, shop_id)
    with owner_engine.begin() as conn:  # the sample-shop full wipe: DELETE by shop
        conn.execute(text("DELETE FROM public.shop_rules WHERE shop_id = :s"), {"s": shop_id})
    with owner_engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM public.shop_rules WHERE shop_id = :s"), {"s": shop_id}
            ).scalar_one()
            == 0
        )
