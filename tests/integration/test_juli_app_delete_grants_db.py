"""D481 (batch 1216, A5): migration 156 lets ``juli_app`` delete its own rows of five more tables.

``materialize._clear_days`` (a failed rule-change rebuild removes the stale days of
``shop_metrics_daily``, ``product_metrics_daily`` and ``source_metrics_daily``) and
``tiktok_order_ref_rekey._rekey_table`` (a raw-keyed twin of a hashed row of ``order_lines``,
``order_settlements`` or ``affiliate_lines`` is dropped) run as ``juli_app``; before this,
``juli_app`` held no DELETE on any of them (``InsufficientPrivilegeError``).

- per table: as ``juli_app`` under shop X's scope, a DELETE aimed at X and Y removes X's row
  and none of Y's (the policy is the SELECT policy's own clause);
- per table: at head ``juli_app`` holds DELETE and a FOR DELETE policy with the SELECT clause;
  the migration's downgrade removes both, its upgrade restores them (rolled back);
- ``after_rules_change`` with a failing rebuild falls back to ``_clear_days`` and succeeds as
  ``juli_app``: X's three day rows go, Y's stay.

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
AT = datetime(2026, 12, 9, 10, 0)
CLAUSE = "(shop_id = app_current_shop_id())"

#: one synthetic row per table (owner connection); ``:id`` and ``:s`` are bound per row
SEED = {
    "shop_metrics_daily": (
        "INSERT INTO public.shop_metrics_daily (id, shop_id, day, order_type) "
        "VALUES (:id, :s, :d, 'placed')"
    ),
    "product_metrics_daily": (
        "INSERT INTO public.product_metrics_daily (id, shop_id, day, order_type, item_id, gmv, "
        "line_gmv, source) VALUES (:id, :s, :d, 'placed', 'item-1', 0, 0, 'synthetic')"
    ),
    "source_metrics_daily": (
        "INSERT INTO public.source_metrics_daily (id, shop_id, day, item_id, source, orders, gmv, "
        "scaled_to_totals, built_at) VALUES (:id, :s, :d, NULL, 'video', 0, 0, false, :at)"
    ),
    "order_lines": (
        "INSERT INTO public.order_lines (id, shop_id, platform, order_ref, line_no, ordered_at, "
        "item_id, qty, original_price, deal_price, source, source_version, day) "
        "VALUES (:id, :s, 'tiktok', 'ref-1', 1, :at, 'item-1', 1, 0, 0, 'synthetic', 'v1', :d)"
    ),
    "order_settlements": (
        "INSERT INTO public.order_settlements (id, shop_id, platform, order_ref, source, "
        "source_rank, source_version) VALUES (:id, :s, 'tiktok', 'ref-1', 'synthetic', 1, 'v1')"
    ),
    "affiliate_lines": (
        "INSERT INTO public.affiliate_lines (id, shop_id, platform, order_ref, line_no, item_id, "
        "ordered_at, source, source_version, day) "
        "VALUES (:id, :s, 'tiktok', 'ref-1', 1, 'item-1', :at, 'synthetic', 'v1', :d)"
    ),
}
DELETE = {
    "shop_metrics_daily": "DELETE FROM public.shop_metrics_daily WHERE shop_id IN (:x, :y)",
    "product_metrics_daily": "DELETE FROM public.product_metrics_daily WHERE shop_id IN (:x, :y)",
    "order_lines": "DELETE FROM public.order_lines WHERE shop_id IN (:x, :y)",
    "order_settlements": "DELETE FROM public.order_settlements WHERE shop_id IN (:x, :y)",
    "affiliate_lines": "DELETE FROM public.affiliate_lines WHERE shop_id IN (:x, :y)",
}
COUNT = {
    "shop_metrics_daily": "SELECT count(*) FROM public.shop_metrics_daily WHERE shop_id = :s",
    "product_metrics_daily": "SELECT count(*) FROM public.product_metrics_daily WHERE shop_id = :s",
    "source_metrics_daily": "SELECT count(*) FROM public.source_metrics_daily WHERE shop_id = :s",
    "order_lines": "SELECT count(*) FROM public.order_lines WHERE shop_id = :s",
    "order_settlements": "SELECT count(*) FROM public.order_settlements WHERE shop_id = :s",
    "affiliate_lines": "SELECT count(*) FROM public.affiliate_lines WHERE shop_id = :s",
}
NEW_TABLES = tuple(DELETE)
CLEARED = ("shop_metrics_daily", "product_metrics_daily", "source_metrics_daily")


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
            {"id": shop_id, "u": user_id, "n": f"d481 synthetic {shop_id.hex[:6]}"},
        )
    return shop_id


def _seed(owner_engine, table: str, shop_id: uuid.UUID) -> None:
    with owner_engine.begin() as conn:
        conn.execute(text(SEED[table]), {"id": uuid.uuid4(), "s": shop_id, "d": DAY, "at": AT})


def _count(owner_engine, table: str, shop_id: uuid.UUID) -> int:
    with owner_engine.connect() as conn:
        return int(conn.execute(text(COUNT[table]), {"s": shop_id}).scalar_one())


async def _delete_as_app(table: str, scope: uuid.UUID, other: uuid.UUID) -> int:
    async with juli_app_async_sessionmaker() as factory, factory() as session:
        async with with_shop_scope(session, scope):
            done = await session.execute(text(DELETE[table]), {"x": scope, "y": other})
            await session.commit()
        return done.rowcount


@pytest.mark.parametrize("table", NEW_TABLES)
async def test_a5_juli_app_deletes_its_own_rows_and_none_of_another_shop(owner_engine, table):
    mine, other = _shop(owner_engine), _shop(owner_engine)
    for shop_id in (mine, other):
        _seed(owner_engine, table, shop_id)

    assert await _delete_as_app(table, mine, other) == 1

    assert _count(owner_engine, table, mine) == 0
    assert _count(owner_engine, table, other) == 1


async def test_a5_a_failed_rule_rebuild_clears_the_days_as_juli_app(owner_engine, monkeypatch):
    """The ``after_rules_change`` fallback (``_clear_days``) runs as ``juli_app``."""
    mine, other = _shop(owner_engine), _shop(owner_engine)
    for table in CLEARED:
        for shop_id in (mine, other):
            _seed(owner_engine, table, shop_id)

    async def _days(session, shop_id):
        return [DAY]

    async def _broken(session, shop_id, days):
        raise ValueError("synthetic rebuild failure")

    monkeypatch.setattr(materialize, "data_days", _days)
    monkeypatch.setattr(materialize, "rebuild_days", _broken)
    rule_key = sorted(materialize.PROFIT_RULE_KEYS)[0]

    async with juli_app_async_sessionmaker() as factory, factory() as session:
        async with with_shop_scope(session, mine):
            result = await materialize.after_rules_change(session, mine, [rule_key])
            await session.commit()

    assert result.cleared == 1
    assert {t: _count(owner_engine, t, mine) for t in CLEARED} == dict.fromkeys(CLEARED, 0)
    assert {t: _count(owner_engine, t, other) for t in CLEARED} == dict.fromkeys(CLEARED, 1)


# ------------------------------------------------------------------------- head and round trip


def _module():
    spec = importlib.util.spec_from_file_location("m156_d481", MIGRATION)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _state(conn, table: str) -> tuple[bool, str | None, str | None, str | None]:
    """(juli_app holds DELETE, DELETE clause, SELECT clause, DELETE policy roles)."""
    held = conn.execute(
        text("SELECT has_table_privilege('juli_app', :t, 'DELETE')"), {"t": f"public.{table}"}
    ).scalar_one()
    rows = conn.execute(
        text(
            "SELECT cmd, qual, roles::text FROM pg_policies "
            "WHERE schemaname = 'public' AND tablename = :t AND cmd IN ('DELETE', 'SELECT')"
        ),
        {"t": table},
    ).all()
    by_cmd = {r[0]: (r[1], r[2]) for r in rows}
    delete = by_cmd.get("DELETE", (None, None))
    return bool(held), delete[0], by_cmd.get("SELECT", (None, None))[0], delete[1]


def test_a5_head_grants_delete_with_the_select_clause_and_the_round_trip_is_clean(owner_engine):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    tables = ("source_metrics_daily", *NEW_TABLES)
    mod = _module()
    with owner_engine.connect() as conn:
        outer = conn.begin()
        try:
            for table in tables:
                assert _state(conn, table) == (True, CLAUSE, CLAUSE, "{public}"), table
            with Operations.context(MigrationContext.configure(conn)):
                mod.downgrade()
            for table in tables:
                assert _state(conn, table) == (False, None, CLAUSE, None), table
            with Operations.context(MigrationContext.configure(conn)):
                mod.upgrade()
            for table in tables:
                assert _state(conn, table) == (True, CLAUSE, CLAUSE, "{public}"), table
        finally:
            outer.rollback()
