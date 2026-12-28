"""ETL-B4 on Postgres: migration 172, ``bottleneck_signals``.

- at head the table exists with RLS on, the three tenant policies on the gold clause (SELECT,
  INSERT, DELETE; no UPDATE policy) and juli_app SELECT / INSERT / DELETE (no UPDATE);
- a real upgrade -> downgrade -> upgrade of 172 (one owner transaction, rolled back: the shared
  database stays at head);
- the key keeps one row per (shop, window, end day, level, item, metric);
- as juli_app under one shop's scope, the repository's DELETE + INSERT works and another shop's
  rows are invisible.
Synthetic shops and figures only.
"""

from __future__ import annotations

import importlib.util
import uuid
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import text

from juli_backend.database.tenant_context import with_shop_scope
from tests.support.postgres import juli_app_async_sessionmaker, requires_postgres

pytestmark = [requires_postgres]

REPO = Path(__file__).resolve().parents[2]
MIGRATION = (
    REPO / "backend/src/juli_backend/database/migrations/versions/172_b4_bottleneck_signals.py"
)
TABLE = "bottleneck_signals"
CLAUSE = "(shop_id = app_current_shop_id())"
END = date(2026, 12, 20)
WANT = (
    True,
    True,
    {"SELECT": CLAUSE, "INSERT": CLAUSE, "DELETE": CLAUSE},
    (True, True, False, True),  # SELECT, INSERT, UPDATE, DELETE: no UPDATE
)


def _module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _state(conn) -> tuple:
    exists = conn.execute(
        text("SELECT to_regclass(:t) IS NOT NULL"), {"t": f"public.{TABLE}"}
    ).scalar_one()
    if not exists:
        return (False,)
    rls = conn.execute(
        text("SELECT relrowsecurity FROM pg_class WHERE oid = to_regclass(:t)"),
        {"t": f"public.{TABLE}"},
    ).scalar_one()
    policies = dict(
        conn.execute(
            text(
                "SELECT cmd, coalesce(qual, with_check) FROM pg_policies "
                "WHERE schemaname = 'public' AND tablename = :t"
            ),
            {"t": TABLE},
        ).all()
    )
    grants = tuple(
        conn.execute(
            text("SELECT has_table_privilege('juli_app', :t, :v)"),
            {"t": f"public.{TABLE}", "v": verb},
        ).scalar_one()
        for verb in ("SELECT", "INSERT", "UPDATE", "DELETE")
    )
    return (True, rls, policies, grants)


def _shop(owner_engine) -> uuid.UUID:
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
            {"id": shop_id, "u": user_id, "n": f"b4 synthetic {shop_id.hex[:6]}"},
        )
    return shop_id


def test_head_has_the_table_with_rls_and_172_upgrades_downgrades_and_upgrades(owner_engine):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    mod = _module(MIGRATION, "m172_db")
    with owner_engine.connect() as conn:
        outer = conn.begin()
        try:
            assert _state(conn) == WANT
            with Operations.context(MigrationContext.configure(conn)):
                mod.downgrade()
            assert _state(conn) == (False,)
            with Operations.context(MigrationContext.configure(conn)):
                mod.upgrade()
            assert _state(conn) == WANT
        finally:
            outer.rollback()
    with owner_engine.connect() as conn:  # the rollback left head as it was
        assert _state(conn) == WANT


def test_the_key_keeps_one_row_per_signal_key(owner_engine):
    from sqlalchemy.exc import IntegrityError

    shop_id = _shop(owner_engine)
    insert = text(
        "INSERT INTO public.bottleneck_signals (id, shop_id, platform, window_days, end_day, "
        "level, item_id, metric, status, engine_version) "
        "VALUES (:id, :s, 'shopee', 7, :d, 'shop', '', 'views', 'signal', 'test')"
    )
    with owner_engine.begin() as conn:
        conn.execute(insert, {"id": uuid.uuid4(), "s": shop_id, "d": END})
    with pytest.raises(IntegrityError) as excinfo, owner_engine.begin() as conn:
        conn.execute(insert, {"id": uuid.uuid4(), "s": shop_id, "d": END})
    assert "duplicate key" in str(excinfo.value)


async def test_the_writer_replaces_rows_as_juli_app_and_another_shop_sees_none(owner_engine):
    from juli_backend.repositories.bottleneck_signals import BottleneckSignalsRepo

    mine, other = _shop(owner_engine), _shop(owner_engine)
    row = {
        "platform": "shopee", "level": "shop", "item_id": "", "metric": "views",
        "status": "signal", "rank": 1, "engine_version": "test", "stale": None,
    }  # fmt: skip
    async with juli_app_async_sessionmaker() as factory:
        for _ in range(2):  # the second run replaces the first (DELETE + INSERT)
            async with factory() as session, with_shop_scope(session, mine):
                await BottleneckSignalsRepo(session).replace(mine, 7, END, [row])
                await session.commit()
        async with factory() as session, with_shop_scope(session, mine):
            assert len(await BottleneckSignalsRepo(session).rows(mine, 7, END)) == 1
        async with factory() as session, with_shop_scope(session, other):
            assert await BottleneckSignalsRepo(session).rows(mine, 7, END) == []


# -- rulings 2026-12-28 ---------------------------------------------------------------------------


def test_money_is_numeric_and_ratios_stay_double_at_head(owner_engine):
    with owner_engine.connect() as conn:
        types = dict(
            (name, (kind, precision, scale))
            for name, kind, precision, scale in conn.execute(
                text(
                    "SELECT column_name, data_type, numeric_precision, numeric_scale "
                    "FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = :t"
                ),
                {"t": TABLE},
            ).all()
        )
    for c in ("delta_gmv", "delta_profit"):
        assert types[c] == ("numeric", 18, 2), c
    for c in ("current", "reference", "bound", "sigma"):
        assert types[c] == ("numeric", None, None), c
    for c in ("drop_pct", "share_of_period_gmv", "explained_share"):
        assert types[c][0] == "double precision", c


def test_the_judged_marker_is_the_only_row_of_its_metric(owner_engine):
    from sqlalchemy.exc import IntegrityError

    shop_id = _shop(owner_engine)
    insert = text(
        "INSERT INTO public.bottleneck_signals (id, shop_id, platform, window_days, end_day, "
        "level, item_id, metric, status, skip_reason, engine_version) "
        "VALUES (:id, :s, 'shopee', 7, :d, :level, :item, :metric, :status, :reason, 'test')"
    )
    ok = {"level": "shop", "item": "", "metric": "__judged__", "status": "judged", "reason": None}
    with owner_engine.begin() as conn:
        conn.execute(insert, {**ok, "id": uuid.uuid4(), "s": shop_id, "d": END})
    for bad in (
        {**ok, "metric": "views"},  # a judged row is the marker key only
        {**ok, "status": "signal"},  # the marker key holds only the marker
        {**ok, "level": "product", "item": "1001"},
        {**ok, "reason": "no_reference"},  # a skip reason only on skipped rows
    ):
        with pytest.raises(IntegrityError) as excinfo, owner_engine.begin() as conn:
            conn.execute(insert, {**bad, "id": uuid.uuid4(), "s": shop_id, "d": date(2026, 1, 1)})
        assert "check constraint" in str(excinfo.value), bad


async def test_two_concurrent_replaces_of_one_key_serialise_on_the_advisory_lock(owner_engine):
    """The first writer holds its transaction open; the second waits on the key's
    ``pg_advisory_xact_lock`` (seen waiting in ``pg_locks``), then deletes the first one's
    committed rows and inserts its own: no unique-key error, one row set. Without the lock the
    second INSERT would wait on the unique index and then fail."""
    import asyncio

    from juli_backend.repositories.bottleneck_signals import LOCK_PREFIX, BottleneckSignalsRepo

    shop = _shop(owner_engine)
    row = {
        "platform": "shopee", "level": "shop", "item_id": "", "metric": "views",
        "status": "signal", "rank": 1, "engine_version": "first", "stale": None,
    }  # fmt: skip

    lock_key = f"{LOCK_PREFIX}{shop}:7:{END.isoformat()}"

    def waiting() -> int:
        """Waiters on THIS key's advisory lock only (verify F11): a one-bigint advisory lock
        shows its high 32 bits as ``classid`` and its low 32 bits as ``objid``, objsubid 1."""
        with owner_engine.connect() as conn:
            return conn.execute(
                text(
                    "WITH k AS (SELECT hashtext(:k)::bigint AS h) "
                    "SELECT count(*) FROM pg_locks, k WHERE locktype = 'advisory' "
                    "AND NOT granted AND objsubid = 1 "
                    "AND classid::bigint = ((k.h >> 32) & 4294967295) "
                    "AND objid::bigint = (k.h & 4294967295)"
                ),
                {"k": lock_key},
            ).scalar_one()

    async with juli_app_async_sessionmaker() as factory:
        async with factory() as first, with_shop_scope(first, shop):
            await BottleneckSignalsRepo(first).replace(shop, 7, END, [row])

            async def second() -> None:
                async with factory() as s2, with_shop_scope(s2, shop):
                    await BottleneckSignalsRepo(s2).replace(
                        shop, 7, END, [{**row, "engine_version": "second"}]
                    )
                    await s2.commit()

            task = asyncio.create_task(second())
            for _ in range(50):  # until the second writer is queued on the lock
                await asyncio.sleep(0.1)
                if await asyncio.to_thread(waiting):
                    break
            assert not task.done() and await asyncio.to_thread(waiting) >= 1
            await first.commit()
        await asyncio.wait_for(task, timeout=10)  # raises if the second writer failed
        async with factory() as session, with_shop_scope(session, shop):
            stored = await BottleneckSignalsRepo(session).rows(shop, 7, END)
    assert [r.engine_version for r in stored] == ["second"]
