"""R1-S1 (D470, D487): migration 157 and the sale calendar on real Postgres.

- at head ``juli_app`` may read ``sale_calendar`` and nothing more; ``juli_ops`` may read, insert
  and update (no DELETE); RLS is on with the two reference policies of 112;
- the daily check's seed (``facts.calendar.ensure_base_rows``) runs from a ``juli_app`` session
  through ``ops_role`` exactly as the worker does, fills an empty (platform, year) once, and the
  reader then answers from the rows as ``juli_app``;
- the migration's downgrade drops the table and its upgrade restores the same grants (one owner
  transaction, rolled back: the shared database is left at head).

Synthetic years only (2091), removed by the owner afterwards.
"""

from __future__ import annotations

import importlib.util
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from juli_backend.facts import calendar
from tests.support.postgres import juli_app_async_sessionmaker, requires_postgres

pytestmark = [requires_postgres]

REPO = Path(__file__).resolve().parents[2]
MIGRATION = REPO / "backend/src/juli_backend/database/migrations/versions/157_r1_sale_calendar.py"
YEAR = 2091
TABLE = "public.sale_calendar"


def _module():
    spec = importlib.util.spec_from_file_location("m157_db", MIGRATION)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _grants(conn) -> dict[str, tuple[bool, ...]]:
    out = {}
    for role in ("juli_app", "juli_ops"):
        out[role] = tuple(
            bool(
                conn.execute(
                    text("SELECT has_table_privilege(:r, 'public.sale_calendar', :v)"),
                    {"r": role, "v": verb},
                ).scalar_one()
            )
            for verb in ("SELECT", "INSERT", "UPDATE", "DELETE")
        )
    return out


def _policies(conn) -> list[tuple[str, str]]:
    return [
        (r.policyname, r.cmd)
        for r in conn.execute(
            text(
                "SELECT policyname, cmd FROM pg_policies "
                "WHERE schemaname = 'public' AND tablename = 'sale_calendar' ORDER BY policyname"
            )
        )
    ]


HEAD_GRANTS = {"juli_app": (True, False, False, False), "juli_ops": (True, True, True, False)}
HEAD_POLICIES = [("sale_calendar_app_select", "SELECT"), ("sale_calendar_ops_all", "ALL")]


@pytest.fixture
def _cleanup(owner_engine):
    yield
    with owner_engine.begin() as conn:
        conn.execute(
            text("DELETE FROM public.sale_calendar WHERE start_day BETWEEN :a AND :b"),
            {"a": date(YEAR, 1, 1), "b": date(YEAR, 12, 31)},
        )
    calendar.reset()


def test_head_grants_and_policies(owner_engine):
    with owner_engine.connect() as conn:
        assert _grants(conn) == HEAD_GRANTS
        assert _policies(conn) == HEAD_POLICIES
        assert conn.execute(
            text("SELECT relrowsecurity FROM pg_class WHERE oid = 'public.sale_calendar'::regclass")
        ).scalar_one()


async def test_seed_through_ops_role_and_read_as_juli_app(owner_engine, _cleanup):
    async with juli_app_async_sessionmaker() as factory:
        async with factory() as session:
            with pytest.raises(DBAPIError) as denied:
                await session.execute(
                    text(
                        "INSERT INTO public.sale_calendar (platform, name, kind, start_day, "
                        "end_day, source) VALUES ('shopee', 'x', 'other', :d, :d, 'test')"
                    ),
                    {"d": date(YEAR, 6, 1)},
                )
            assert "permission denied" in str(denied.value)
        async with factory() as session:
            added = await calendar.ensure_base_rows(session, [YEAR])
            await session.commit()
        async with factory() as session:
            again = await calendar.ensure_base_rows(session, [YEAR])
            await session.commit()
            snapshot = await calendar.load(session)
    assert (added, again) == (72, 0)
    assert all(
        snapshot.manages(p, YEAR, k)
        for p in ("shopee", "tiktok")
        for k in ("mega", "mid-month", "payday")
    )
    assert [d.day for d in snapshot.sale_days("shopee", date(YEAR, 3, 1), date(YEAR, 3, 31))] == [
        3,
        15,
        25,
    ]
    with owner_engine.connect() as conn:
        sources = conn.execute(
            text("SELECT DISTINCT source FROM public.sale_calendar WHERE start_day >= :a"),
            {"a": date(YEAR, 1, 1)},
        ).scalars()
        assert set(sources) == {calendar.BASE_RULE_SOURCE}


def test_round_trip_drops_then_restores_the_table(owner_engine):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    mod = _module()
    with owner_engine.connect() as conn:
        outer = conn.begin()
        try:
            with Operations.context(MigrationContext.configure(conn)):
                mod.downgrade()
            assert conn.execute(text("SELECT to_regclass(:t)"), {"t": TABLE}).scalar_one() is None
            with Operations.context(MigrationContext.configure(conn)):
                mod.upgrade()
            assert _grants(conn) == HEAD_GRANTS
            assert _policies(conn) == HEAD_POLICIES
        finally:
            outer.rollback()
    with owner_engine.connect() as conn:
        assert conn.execute(text("SELECT to_regclass(:t)"), {"t": TABLE}).scalar_one() is not None
