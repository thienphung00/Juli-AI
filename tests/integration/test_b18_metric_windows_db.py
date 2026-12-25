"""ETL-B18 on Postgres: migration 162, RLS as juli_app, the key lookup and the rebuild command.

- B18-1: at head both tables exist with RLS on, the four tenant policies on the gold clause and
  juli_app SELECT / INSERT / DELETE (no UPDATE); the migration's downgrade drops them and its
  upgrade restores them (one owner transaction, rolled back: the shared database stays at head);
  the partial index keeps one shop row per key;
- B18-6: reading one (shop, window, end day) is one index scan on ``uq_metric_windows_key``
  (EXPLAIN, with sequential scans disabled so the plan names the index the planner can use);
- V-1 (shadow): ``scripts/rebuild_metric_windows.py`` rebuilds a synthetic shop as juli_app's
  owner, a second run gives the same rows, and a dry run writes nothing; under one shop's scope
  juli_app reads none of another shop's windows.
Synthetic shops and figures only.
"""

from __future__ import annotations

import importlib.util
import os
import uuid
from datetime import date, timedelta
from pathlib import Path

import pytest
from sqlalchemy import text

from juli_backend.database.tenant_context import with_shop_scope
from tests.support.postgres import juli_app_async_sessionmaker, requires_postgres

pytestmark = [requires_postgres]

REPO = Path(__file__).resolve().parents[2]
MIGRATION = REPO / "backend/src/juli_backend/database/migrations/versions/162_b18_metric_windows.py"
SCRIPT = REPO / "scripts/rebuild_metric_windows.py"
TABLES = ("metric_windows", "metric_baselines")
CLAUSE = "(shop_id = app_current_shop_id())"
START = date(2026, 9, 1)
DAYS = 40


def _module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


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
            {"id": shop_id, "u": user_id, "n": f"b18 synthetic {shop_id.hex[:6]}"},
        )
    return shop_id


def _seed_gold(owner_engine, shop_id: uuid.UUID) -> None:
    with owner_engine.begin() as conn:
        for i in range(DAYS):
            day = START + timedelta(days=i)
            orders = None if i % 9 == 0 else 2 + i % 3
            conn.execute(
                text(
                    "INSERT INTO public.shop_metrics_daily (id, shop_id, day, order_type, orders, "
                    "gmv, views, product_clicks, net_revenue_known, cogs, packaging, fees, "
                    "shipping_net, sources, detail, complete, built_at) VALUES (:id, :s, :d, "
                    "'confirmed', :o, :g, :v, :c, :nrk, :cogs, 0, :fees, 0, '{}', '{}', true, "
                    "now())"
                ),
                {
                    "id": uuid.uuid4(), "s": shop_id, "d": day, "o": orders,
                    "g": None if orders is None else orders * 100_000,
                    "v": 1_000 + i, "c": 100 + i,
                    "nrk": None if orders is None else orders * 90_000,
                    "cogs": None if orders is None else orders * 40_000,
                    "fees": None if orders is None else orders * 9_000,
                },
            )  # fmt: skip
            for item in ("1001", "__residual__"):
                conn.execute(
                    text(
                        "INSERT INTO public.product_metrics_daily (id, shop_id, day, order_type, "
                        "item_id, gmv, orders, units, views, clicks, line_gmv, line_orders, "
                        "source, scaled_to_totals, built_at) VALUES (:id, :s, :d, 'confirmed', "
                        ":item, :g, :o, :o, :v, :c, :g, :o, 'order_lines', false, now())"
                    ),
                    {
                        "id": uuid.uuid4(), "s": shop_id, "d": day, "item": item,
                        "o": i % 3, "g": (i % 3) * 100_000,
                        "v": None if i % 4 == 0 else 300 + i, "c": None if i % 4 == 0 else 30,
                    },
                )  # fmt: skip


def _rows(owner_engine, table: str, shop_id: uuid.UUID) -> list[tuple]:
    cols = {
        "metric_windows": "window_days, end_day, item_id, days_with_data, views, orders, gmv, "
        "cogs, profit",
        "metric_baselines": "window_days, end_day, item_id, metric, kind, baseline, sigma, "
        "bound, windows_used",
    }[table]
    with owner_engine.connect() as conn:
        return [
            tuple(r)
            for r in conn.execute(
                text(  # nosec B608 - fixed table and column names above
                    "SELECT " + cols + " FROM public." + table + " WHERE shop_id = :s "
                    "ORDER BY window_days, end_day, item_id NULLS FIRST"
                    + (", metric" if table == "metric_baselines" else "")
                ),
                {"s": shop_id},
            )
        ]


# ---- B18-1 ----------------------------------------------------------------------------------
def _state(conn) -> dict[str, tuple]:
    out = {}
    for table in TABLES:
        exists = conn.execute(
            text("SELECT to_regclass(:t) IS NOT NULL"), {"t": f"public.{table}"}
        ).scalar_one()
        if not exists:
            out[table] = (False,)
            continue
        rls = conn.execute(
            text("SELECT relrowsecurity FROM pg_class WHERE oid = to_regclass(:t)"),
            {"t": f"public.{table}"},
        ).scalar_one()
        policies = dict(
            conn.execute(
                text(
                    "SELECT cmd, coalesce(qual, with_check) FROM pg_policies "
                    "WHERE schemaname = 'public' AND tablename = :t"
                ),
                {"t": table},
            ).all()
        )
        grants = tuple(
            conn.execute(
                text("SELECT has_table_privilege('juli_app', :t, :v)"),
                {"t": f"public.{table}", "v": verb},
            ).scalar_one()
            for verb in ("SELECT", "INSERT", "UPDATE", "DELETE")
        )
        out[table] = (True, rls, policies, grants)
    return out


def test_b18_1_head_has_both_tables_with_gold_rls_and_the_round_trip_works(owner_engine):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    want = (
        True,
        True,
        {"SELECT": CLAUSE, "INSERT": CLAUSE, "DELETE": CLAUSE},
        (True, True, False, True),  # SELECT, INSERT, UPDATE, DELETE: no UPDATE
    )
    mod = _module(MIGRATION, "m162_db")
    with owner_engine.connect() as conn:
        outer = conn.begin()
        try:
            assert _state(conn) == dict.fromkeys(TABLES, want)
            with Operations.context(MigrationContext.configure(conn)):
                mod.downgrade()
            assert _state(conn) == dict.fromkeys(TABLES, (False,))
            with Operations.context(MigrationContext.configure(conn)):
                mod.upgrade()
            assert _state(conn) == dict.fromkeys(TABLES, want)
        finally:
            outer.rollback()
    with owner_engine.connect() as conn:  # the rollback left head as it was
        assert _state(conn) == dict.fromkeys(TABLES, want)


def test_b18_1_the_partial_index_keeps_one_shop_row_per_key(owner_engine):
    from sqlalchemy.exc import IntegrityError

    shop_id = _shop(owner_engine)
    insert = text(
        "INSERT INTO public.metric_windows (id, shop_id, item_id, window_days, end_day) "
        "VALUES (:id, :s, NULL, 7, :d)"
    )
    with owner_engine.begin() as conn:
        conn.execute(insert, {"id": uuid.uuid4(), "s": shop_id, "d": START})
    with pytest.raises(IntegrityError) as excinfo, owner_engine.begin() as conn:
        conn.execute(insert, {"id": uuid.uuid4(), "s": shop_id, "d": START})
    assert "duplicate key" in str(excinfo.value)


# ---- B18-6 ----------------------------------------------------------------------------------
def test_b18_6_reading_one_key_is_one_index_scan(owner_engine):
    shop_id = _shop(owner_engine)
    with owner_engine.connect() as conn:
        conn.execute(text("SET enable_seqscan = off"))
        plan = "\n".join(
            r[0]
            for r in conn.execute(
                text(
                    "EXPLAIN SELECT * FROM public.metric_windows WHERE shop_id = :s "
                    "AND window_days = 7 AND end_day = :d"
                ),
                {"s": shop_id, "d": START},
            )
        )
    print(plan)  # evidence for the report
    assert "uq_metric_windows_key" in plan and "Seq Scan" not in plan


# ---- V-1: the rebuild command, shadow -------------------------------------------------------
def _script_main():
    return _module(SCRIPT, "rebuild_metric_windows_script").main


def _url() -> str:
    return os.environ.get("DATABASE_URL", "postgresql://localhost/juli_test")


def test_v1_rebuild_twice_gives_the_same_rows_and_a_dry_run_writes_nothing(owner_engine, capsys):
    shop_id = _shop(owner_engine)
    _seed_gold(owner_engine, shop_id)
    main = _script_main()
    base = ["--shop", str(shop_id), "--platform", "shopee", "--database-url", _url()]
    assert main([*base, "--dry-run"]) == 0
    assert _rows(owner_engine, "metric_windows", shop_id) == []
    dry = capsys.readouterr().out
    assert "would write" in dry and str(shop_id) not in dry
    assert main(base) == 0
    first = {t: _rows(owner_engine, t, shop_id) for t in TABLES}
    assert first["metric_windows"] and first["metric_baselines"]
    assert all(r[2] != "__residual__" for r in first["metric_baselines"])
    assert main(base) == 0
    assert {t: _rows(owner_engine, t, shop_id) for t in TABLES} == first
    out = capsys.readouterr().out
    assert dry.split(";")[0].replace("would write", "wrote") in out


async def test_v1_juli_app_reads_only_its_own_shops_windows(owner_engine):
    mine, other = _shop(owner_engine), _shop(owner_engine)
    with owner_engine.begin() as conn:
        for shop_id in (mine, other):
            conn.execute(
                text(
                    "INSERT INTO public.metric_windows (id, shop_id, item_id, window_days, "
                    "end_day, orders) VALUES (:id, :s, NULL, 7, :d, 3)"
                ),
                {"id": uuid.uuid4(), "s": shop_id, "d": START},
            )
    async with juli_app_async_sessionmaker() as factory, factory() as session:
        async with with_shop_scope(session, mine):
            seen = (
                (await session.execute(text("SELECT shop_id FROM public.metric_windows")))
                .scalars()
                .all()
            )
    assert set(seen) == {mine}
