"""ETL-G4 on Postgres: migration 170, RLS as juli_app, and the tables equal a direct SQL.

- G4-A1: at head the five tables exist with RLS on, the SELECT / INSERT / DELETE policies on
  the tenant clause and juli_app SELECT, INSERT, DELETE (no UPDATE); the downgrade drops them and
  the upgrade restores them (one owner transaction, rolled back); a partial index keeps one shop
  row per key;
- G4-A3: after ``scripts/rebuild_agent_tables.py`` a Shopee shop and a TikTok shop (E19) hold, per
  day, the figures a direct SQL over ``order_lines`` gives on the product basis (paid, qty > 0,
  not cancelled / refunded / returned; a NULL status counts);
- G4-A10: a second run gives the same rows, a dry run writes nothing and prints no id;
- juli_app under one shop's scope reads none of another shop's rows.
Synthetic shops and figures only.
"""

from __future__ import annotations

import importlib.util
import os
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import text

from juli_backend.database.tenant_context import with_shop_scope
from tests.support.postgres import juli_app_async_sessionmaker, requires_postgres

pytestmark = [requires_postgres]

REPO = Path(__file__).resolve().parents[2]
MIGRATION = REPO / "backend/src/juli_backend/database/migrations/versions/170_g4_agent_tables.py"
SCRIPT = REPO / "scripts/rebuild_agent_tables.py"
TABLES = (
    "basket_mix_daily",
    "order_value_bands_daily",
    "product_pairs_daily",
    "sales_by_hour_daily",
    "pack_prices_daily",
)
CLAUSE = "(shop_id = app_current_shop_id())"
D1 = date(2026, 9, 1)
D2 = date(2026, 9, 2)
VN = "Asia/Ho_Chi_Minh"
#: the product basis as plain SQL (the direct read the tables must equal)
BASIS = (
    "paid_at IS NOT NULL AND qty > 0 AND (status IS NULL OR status NOT IN "
    "('cancelled', 'returned', 'refunded_accepted', 'refunded_not_received'))"
)


def _module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _shop(owner_engine, platform: str = "shopee") -> uuid.UUID:
    user_id, shop_id = uuid.uuid4(), uuid.uuid4()
    with owner_engine.begin() as conn:
        conn.execute(
            text("INSERT INTO public.users (id, phone) VALUES (:id, NULL)"), {"id": user_id}
        )
        conn.execute(
            text(
                "INSERT INTO public.shops (id, user_id, shop_name, platform, kind) "
                "VALUES (:id, :u, :n, :p, 'real')"
            ),
            {"id": shop_id, "u": user_id, "n": f"g4 synthetic {shop_id.hex[:6]}", "p": platform},
        )
    return shop_id


# (order, line, day, hour, item, variation, name, qty, deal price, status, paid, affiliate)
LINES = (
    ("o1", 0, D1, 9, "100", "v3", "Combo 3 hộp", 2, 30_000, "delivered", True, False),
    ("o1", 1, D1, 9, "200", "", "Màu đỏ", 1, 20_000, "delivered", True, True),
    ("o2", 0, D1, 21, "300", "x2", "Hộp x2", 1, 80_000, "in_transit", True, False),
    ("o2", 1, D1, 21, "100", "v3", "Combo 3 hộp", 1, 30_000, "pending", True, False),
    ("o3", 0, D1, 22, "100", "v3", "Combo 3 hộp", 1, 30_000, "cancelled", True, False),
    ("o4", 0, D1, 22, "200", "", "Màu đỏ", 1, 20_000, "delivered", False, False),
    ("o5", 0, D1, 23, "400", "b", None, 1, 0, None, True, False),
    ("o6", 0, D2, 0, "400", "b", "Thùng", 3, 120_000, "returned", True, False),
    ("o7", 0, D2, 8, "200", "", "Màu đỏ", 4, 20_000, "confirmed", True, True),
    ("o7", 1, D2, 8, "300", "x2", "Hộp x2", 1, 80_000, "confirmed", True, True),
)


def _seed_lines(owner_engine, shop_id: uuid.UUID, platform: str) -> None:
    with owner_engine.begin() as conn:
        for order, no, day, hour, item, var, name, qty, price, status, paid, aff in LINES:
            at = datetime(day.year, day.month, day.day, hour, 15, tzinfo=UTC) - timedelta(hours=7)
            conn.execute(
                text(
                    "INSERT INTO public.order_lines (id, shop_id, platform, order_ref, line_no, "
                    "ordered_at, day, status, item_id, variation_id, variation_name, qty, "
                    "original_price, deal_price, paid_at, affiliate, source, source_version) "
                    "VALUES (:id, :s, :p, :o, :n, :at, :d, :st, :i, :v, :vn, :q, :pr, :pr, "
                    ":paid, :aff, :src, 'test-1')"
                ),
                {
                    "id": uuid.uuid4(), "s": shop_id, "p": platform, "o": order, "n": no,
                    "at": at, "d": day, "st": status, "i": item, "v": var, "vn": name, "q": qty,
                    "pr": price, "paid": at + timedelta(minutes=2) if paid else None,
                    "aff": aff and platform == "shopee",
                    "src": "extension" if platform == "shopee" else "api",
                },
            )  # fmt: skip


def _url() -> str:
    return os.environ.get("DATABASE_URL", "postgresql://localhost/juli_test")


def _main():
    return _module(SCRIPT, "rebuild_agent_tables_script").main


def _q(owner_engine, sql: str, shop_id: uuid.UUID) -> set[tuple]:
    with owner_engine.connect() as conn:
        return {
            tuple(Decimal(v) if isinstance(v, int | Decimal) else v for v in r)
            for r in conn.execute(text(sql), {"s": shop_id})  # nosec B608 - fixed SQL below
        }


# ---- G4-A1 ------------------------------------------------------------------------------------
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


def test_g4_a1_head_has_the_five_tables_with_rls_and_the_round_trip_works(owner_engine):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    want = (
        True,
        True,
        {"SELECT": CLAUSE, "INSERT": CLAUSE, "DELETE": CLAUSE},
        (True, True, False, True),  # SELECT, INSERT, UPDATE, DELETE: no UPDATE
    )
    mod = _module(MIGRATION, "m170_db")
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
    with owner_engine.connect() as conn:
        assert _state(conn) == dict.fromkeys(TABLES, want)


def test_g4_a1_the_partial_index_keeps_one_shop_band_per_key(owner_engine):
    from sqlalchemy.exc import IntegrityError

    shop_id = _shop(owner_engine)
    insert = text(
        "INSERT INTO public.order_value_bands_daily (id, shop_id, platform, day, item_id, "
        "band_floor, orders, multi_product_orders, gmv) "
        "VALUES (:id, :s, 'shopee', :d, NULL, 0, 1, 0, 0)"
    )
    with owner_engine.begin() as conn:
        conn.execute(insert, {"id": uuid.uuid4(), "s": shop_id, "d": D1})
    with pytest.raises(IntegrityError) as excinfo, owner_engine.begin() as conn:
        conn.execute(insert, {"id": uuid.uuid4(), "s": shop_id, "d": D1})
    assert "duplicate key" in str(excinfo.value)


# ---- G4-A3: the tables equal a direct SQL over order_lines, both platforms ---------------------
_LINES = "SELECT * FROM public.order_lines WHERE shop_id = :s AND " + BASIS
_ORDERS = (
    "SELECT day, order_ref, sum(deal_price * qty) AS v, count(DISTINCT item_id) AS n "
    "FROM (" + _LINES + ") l GROUP BY day, order_ref"
)
DIRECT = {
    "shop bands": (
        "SELECT day, floor(v / 50000) * 50000, count(*), count(*) FILTER (WHERE n >= 2), sum(v) "
        "FROM (" + _ORDERS + ") o GROUP BY 1, 2",
        "SELECT day, band_floor, orders, multi_product_orders, gmv "
        "FROM public.order_value_bands_daily WHERE shop_id = :s AND item_id IS NULL",
    ),
    "shop hours": (
        "SELECT day, extract(hour FROM ordered_at AT TIME ZONE '" + VN + "'), "
        "count(DISTINCT order_ref), sum(qty), sum(deal_price * qty) FROM (" + _LINES + ") l "
        "GROUP BY 1, 2",
        "SELECT day, hour, sum(orders), sum(units), sum(gmv) FROM public.sales_by_hour_daily "
        "WHERE shop_id = :s AND item_id IS NULL GROUP BY 1, 2",
    ),
    "pairs": (
        "SELECT a.day, a.item_id, b.item_id, count(DISTINCT a.order_ref) "
        "FROM (" + _LINES + ") a JOIN (" + _LINES + ") b "
        "ON a.order_ref = b.order_ref AND a.item_id < b.item_id GROUP BY 1, 2, 3",
        "SELECT day, item_a, item_b, orders FROM public.product_pairs_daily WHERE shop_id = :s",
    ),
    "packs": (
        "SELECT day, item_id, variation_id, count(DISTINCT order_ref), sum(qty), "
        "sum(deal_price * qty) FROM (" + _LINES + ") l GROUP BY 1, 2, 3",
        "SELECT day, item_id, variation_id, orders, units, gmv FROM public.pack_prices_daily "
        "WHERE shop_id = :s",
    ),
    "baskets": (
        "SELECT day, count(*), sum(v) FROM (" + _ORDERS + ") o GROUP BY 1",
        "SELECT day, sum(orders), sum(gmv) FROM public.basket_mix_daily WHERE shop_id = :s "
        "GROUP BY 1",
    ),
}


@pytest.mark.parametrize("platform", ["shopee", "tiktok"])
def test_g4_a3_every_table_equals_the_direct_sql(owner_engine, platform):
    shop_id = _shop(owner_engine, platform)
    _seed_lines(owner_engine, shop_id, platform)
    assert _main()(["--shop", str(shop_id), "--database-url", _url()]) == 0
    for name, (direct, stored) in DIRECT.items():
        want = _q(owner_engine, direct, shop_id)
        assert want, name
        assert _q(owner_engine, stored, shop_id) == want, name
    channels = _q(
        owner_engine,
        "SELECT DISTINCT channel FROM public.sales_by_hour_daily WHERE shop_id = :s",
        shop_id,
    )
    assert channels == ({("ttlk",), ("other",)} if platform == "shopee" else {("unknown",)})


# ---- G4-A10 -----------------------------------------------------------------------------------
def _all(owner_engine, shop_id: uuid.UUID) -> dict[str, set[tuple]]:
    return {
        t: _q(
            owner_engine,
            "SELECT * FROM public." + t + " WHERE shop_id = :s",  # nosec B608 - fixed names
            shop_id,
        )
        for t in TABLES
    }


def test_g4_a10_rerun_same_rows_and_dry_run_writes_nothing(owner_engine, capsys):
    shop_id = _shop(owner_engine)
    _seed_lines(owner_engine, shop_id, "shopee")
    base = ["--shop", str(shop_id), "--database-url", _url()]
    assert _main()([*base, "--dry-run"]) == 0
    dry = capsys.readouterr().out
    assert "would write" in dry and str(shop_id) not in dry
    assert all(not rows for rows in _all(owner_engine, shop_id).values())
    assert _main()(base) == 0
    first = _all(owner_engine, shop_id)
    assert all(first.values())
    assert _main()(base) == 0
    again = _all(owner_engine, shop_id)
    # every figure but id / built_at is the same (columns 1.. without the trailing built_at)
    assert {t: {r[1:-1] for r in rows} for t, rows in again.items()} == {
        t: {r[1:-1] for r in rows} for t, rows in first.items()
    }


async def test_juli_app_reads_only_its_own_shops_rows(owner_engine):
    mine, other = _shop(owner_engine), _shop(owner_engine)
    with owner_engine.begin() as conn:
        for shop_id in (mine, other):
            conn.execute(
                text(
                    "INSERT INTO public.pack_prices_daily (id, shop_id, platform, day, item_id, "
                    "variation_id, orders, units, pack_source, gmv) "
                    "VALUES (:id, :s, 'shopee', :d, '1', '', 1, 1, 'single', 0)"
                ),
                {"id": uuid.uuid4(), "s": shop_id, "d": D1},
            )
    async with juli_app_async_sessionmaker() as factory, factory() as session:
        async with with_shop_scope(session, mine):
            seen = (
                (await session.execute(text("SELECT shop_id FROM public.pack_prices_daily")))
                .scalars()
                .all()
            )
    assert set(seen) == {mine}
