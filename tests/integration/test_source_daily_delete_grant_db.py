"""Batch 1216 t1 (D480 option a): migration 156 and the TikTok day rebuild as ``juli_app``.

- A2: ``materialize.rebuild_days`` on a TikTok day without A-34 blocks, run as ``juli_app``
  under one shop's scope, deletes that shop's stale source rows and writes the day (before 156:
  ``InsufficientPrivilegeError: permission denied for table source_metrics_daily``); a second
  shop's rows stay; a DELETE aimed at the second shop under the first shop's scope removes none.
- A1: at head ``juli_app`` holds DELETE on ``source_metrics_daily`` and a DELETE policy with the
  SELECT policy's clause; the migration's downgrade removes both and its upgrade restores them
  (one owner transaction, rolled back: the shared database is left at head).

Synthetic shops and numbers only.
"""

from __future__ import annotations

import importlib.util
import uuid
from datetime import date, datetime
from pathlib import Path

import pytest
from sqlalchemy import text

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.services.shopee_analytics import materialize
from tests.support.postgres import juli_app_async_sessionmaker, requires_postgres

pytestmark = [requires_postgres]

REPO = Path(__file__).resolve().parents[2]
MIGRATION = (
    REPO / "backend/src/juli_backend/database/migrations/versions/156_source_daily_delete_grant.py"
)
DAY = date(2026, 12, 9)
RESIDUAL = "chenh_lech_nguon"
#: the five sources an earlier build stored with a breakdown (0 đơn), which a day without
#: A-34 blocks no longer writes
STALE = ("the_san_pham_khac", "video", "live", "lien_ket", "trang_shop")
NOW = datetime(2026, 12, 10, 3, 0)


def _shop(owner_engine) -> uuid.UUID:
    user_id, shop_id = uuid.uuid4(), uuid.uuid4()
    with owner_engine.begin() as conn:
        conn.execute(
            text("INSERT INTO public.users (id, phone) VALUES (:id, NULL)"), {"id": user_id}
        )
        conn.execute(
            text(
                "INSERT INTO public.shops (id, user_id, shop_name, platform, kind) "
                "VALUES (:id, :u, :n, 'tiktok', 'real')"
            ),
            {"id": shop_id, "u": user_id, "n": f"t1216 synthetic {shop_id.hex[:6]}"},
        )
    return shop_id


def _seed_stale_sources(owner_engine, shop_id: uuid.UUID) -> None:
    """What an earlier build stored: the five sources at 0 đơn plus the residual."""
    with owner_engine.begin() as conn:
        for source in (*STALE, RESIDUAL):
            conn.execute(
                text(
                    "INSERT INTO public.source_metrics_daily (id, shop_id, day, item_id, source, "
                    "orders, gmv, scaled_to_totals, built_at) "
                    "VALUES (:id, :s, :d, NULL, :src, :o, :g, false, :n)"
                ),
                {
                    "id": uuid.uuid4(),
                    "s": shop_id,
                    "d": DAY,
                    "src": source,
                    "o": 2 if source == RESIDUAL else 0,
                    "g": 100_000 if source == RESIDUAL else 0,
                    "n": NOW,
                },
            )


def _seed_headline_without_blocks(owner_engine, shop_id: uuid.UUID) -> None:
    """The day's shop-grain analytics row (3 đơn, 450.000 ₫) and no product A-34 blocks."""
    with owner_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO public.analytics_performance_intervals (id, shop_id, snapshot_key, "
                "grain, start_date, end_date, hour_index, gmv, orders_count, sku_orders, "
                "items_sold, update_time) "
                "VALUES (:id, :s, :k, 'shop', :d, NULL, NULL, 450000, 3, 3, 3, :n)"
            ),
            {"id": uuid.uuid4(), "s": shop_id, "k": f"t1216-{shop_id.hex[:8]}", "d": DAY, "n": NOW},
        )


def _sources(owner_engine, shop_id: uuid.UUID) -> dict[str, tuple[int, int]]:
    with owner_engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT source, orders, gmv FROM public.source_metrics_daily "
                "WHERE shop_id = :s AND day = :d AND item_id IS NULL"
            ),
            {"s": shop_id, "d": DAY},
        ).all()
    return {r.source: (int(r.orders), int(r.gmv)) for r in rows}


def _shop_day_orders(owner_engine, shop_id: uuid.UUID) -> list[int | None]:
    with owner_engine.connect() as conn:
        return [
            None if r[0] is None else int(r[0])
            for r in conn.execute(
                text(
                    "SELECT orders FROM public.shop_metrics_daily WHERE shop_id = :s AND day = :d"
                ),
                {"s": shop_id, "d": DAY},
            )
        ]


async def _rebuild_as_app(shop_id: uuid.UUID) -> int:
    async with juli_app_async_sessionmaker() as factory, factory() as session:
        async with with_shop_scope(session, shop_id):
            written = await materialize.rebuild_days(session, shop_id, [DAY])
            await session.commit()
        return written


async def _delete_other_shop_as_app(scope: uuid.UUID, target: uuid.UUID) -> int:
    async with juli_app_async_sessionmaker() as factory, factory() as session:
        async with with_shop_scope(session, scope):
            done = await session.execute(
                text("DELETE FROM public.source_metrics_daily WHERE shop_id = :t"), {"t": target}
            )
            await session.commit()
        return done.rowcount


async def test_a2_rebuild_as_juli_app_drops_the_stale_sources_and_writes_the_day(owner_engine):
    mine, other = _shop(owner_engine), _shop(owner_engine)
    for shop_id in (mine, other):
        _seed_stale_sources(owner_engine, shop_id)
        _seed_headline_without_blocks(owner_engine, shop_id)
    before_other = _sources(owner_engine, other)
    assert set(before_other) == {*STALE, RESIDUAL}

    assert await _rebuild_as_app(mine) == 1

    # D490: the headline is the paid order lines, never the analytics row; this day has no order
    # line, so its headline is unknown (NULL) and the residual (NOT NULL columns) carries 0 / 0
    assert _sources(owner_engine, mine) == {RESIDUAL: (0, 0)}
    assert _shop_day_orders(owner_engine, mine) == [None]
    # the other shop is untouched by the rebuild ...
    assert _sources(owner_engine, other) == before_other
    # ... and RLS keeps a DELETE under my scope off its rows
    assert await _delete_other_shop_as_app(mine, other) == 0
    assert _sources(owner_engine, other) == before_other


# ------------------------------------------------------------------------------- A1


def _module():
    spec = importlib.util.spec_from_file_location("m156_db", MIGRATION)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _state(conn) -> tuple[bool, str | None, str | None]:
    """(juli_app holds DELETE, the DELETE policy's clause, the SELECT policy's clause)."""
    held = conn.execute(
        text("SELECT has_table_privilege('juli_app', 'public.source_metrics_daily', 'DELETE')")
    ).scalar_one()
    clauses = dict(
        conn.execute(
            text(
                "SELECT cmd, qual FROM pg_policies "
                "WHERE schemaname = 'public' AND tablename = 'source_metrics_daily' "
                "AND cmd IN ('DELETE', 'SELECT')"
            )
        ).all()
    )
    return bool(held), clauses.get("DELETE"), clauses.get("SELECT")


def test_a1_head_has_the_grant_and_policy_and_the_round_trip_removes_then_restores_them(
    owner_engine,
):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    mod = _module()
    with owner_engine.connect() as conn:
        outer = conn.begin()
        try:
            held, delete_clause, select_clause = _state(conn)
            assert held is True
            assert select_clause == "(shop_id = app_current_shop_id())"
            assert delete_clause == select_clause
            with Operations.context(MigrationContext.configure(conn)):
                mod.downgrade()
            assert _state(conn) == (False, None, select_clause)
            with Operations.context(MigrationContext.configure(conn)):
                mod.upgrade()
            assert _state(conn) == (True, select_clause, select_clause)
        finally:
            outer.rollback()
    with owner_engine.connect() as conn:  # the rollback left head as it was
        assert _state(conn)[:2] == (True, "(shop_id = app_current_shop_id())")


@pytest.mark.parametrize("verb", ["SELECT", "INSERT", "UPDATE"])
def test_a1_the_other_verbs_are_unchanged(owner_engine, verb):
    with owner_engine.connect() as conn:
        granted = conn.execute(
            text("SELECT has_table_privilege('juli_app', 'public.source_metrics_daily', :v)"),
            {"v": verb},
        ).scalar_one()
    assert granted is True
