"""ETL-R5 A1 on Postgres: migration 169, RLS as juli_app and the D690 key (Q271).

- at head the three tables exist with RLS on, SELECT / INSERT / UPDATE tenant policies and the
  same juli_app grants (no DELETE); the downgrade drops them and the upgrade restores them (one
  owner transaction, rolled back: the database stays at head);
- D714: the partial unique index keeps ONE open ``key_enforced`` card per (shop, platform,
  level, item, metric) -- a shop-level card (item NULL) included -- and never blocks an
  unenforced card (the backfilled and queued reco-engine cards, manual, Chat), a closed card, a
  finished one or a card with no metric; only an engine card with a metric may be enforced;
- under one shop's scope juli_app reads none of another shop's cards, and cannot insert one.
Synthetic shops only.
"""

from __future__ import annotations

import importlib.util
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.support.postgres import requires_postgres

# alembic upgrade in module setup; the 30 s default fails under load
pytestmark = [requires_postgres, pytest.mark.timeout(300)]

REPO = Path(__file__).resolve().parents[2]
MIGRATION = REPO / "backend/src/juli_backend/database/migrations/versions/169_r5_decision_cards.py"
TABLES = ("decision_cards", "decision_plans", "decision_plan_cards")
SWITCH = "decision_read_switches"
CLAUSE = "(shop_id = app_current_shop_id())"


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
            {"id": shop_id, "u": user_id, "n": f"r5 synthetic {shop_id.hex[:6]}"},
        )
    return shop_id


_INSERT = text(
    "INSERT INTO public.decision_cards (id, shop_id, platform, level, item_id, metric, origin, "
    "status, cycle, kind, subject_type, subject_label, change_after, reason, closed_at, "
    "key_enforced) VALUES (:id, :s, 'shopee', :level, :item, :metric, :origin, :status, "
    "'2026-12', 'price', :subject, 'synthetic', '{}'::jsonb, 'synthetic', :closed, :enforced)"
)


def _card(conn, shop_id, **over) -> uuid.UUID:
    cid = uuid.uuid4()
    row = {
        "id": cid,
        "s": shop_id,
        "level": "product",
        "item": "item-1",
        "metric": "gmv",
        "origin": "engine",
        "status": "sent",
        "subject": "item",
        "closed": None,
        "enforced": False,
    }
    row.update(over)
    if row["level"] == "shop":
        row["subject"] = "shop"
    conn.execute(_INSERT, row)
    return cid


def _state(conn) -> dict[str, tuple]:
    out: dict[str, tuple] = {}
    for table in (*TABLES, SWITCH):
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


def test_head_has_the_three_tables_with_rls_and_the_round_trip_works(owner_engine):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    want = (
        True,
        True,
        {"SELECT": CLAUSE, "INSERT": CLAUSE, "UPDATE": CLAUSE},
        (True, True, True, False),  # SELECT, INSERT, UPDATE; no DELETE
    )
    switch = (  # the read switch: inserted once, never updated or deleted by the app
        True,
        True,
        {"SELECT": CLAUSE, "INSERT": CLAUSE},
        (True, True, False, False),
    )
    mod = _module(MIGRATION, "m169_db")
    with owner_engine.connect() as conn:
        outer = conn.begin()
        try:
            assert _state(conn) == {**dict.fromkeys(TABLES, want), SWITCH: switch}
            with Operations.context(MigrationContext.configure(conn)):
                mod.downgrade()
            assert _state(conn) == dict.fromkeys((*TABLES, SWITCH), (False,))
            with Operations.context(MigrationContext.configure(conn)):
                mod.upgrade()
            assert _state(conn) == {**dict.fromkeys(TABLES, want), SWITCH: switch}
        finally:
            outer.rollback()
    with owner_engine.connect() as conn:
        assert _state(conn) == {**dict.fromkeys(TABLES, want), SWITCH: switch}


@pytest.mark.parametrize(
    "key",
    [
        {"level": "product", "item": "item-1"},
        {"level": "shop", "item": None},  # COALESCE: NULL items collide too
    ],
)
def test_a_second_open_enforced_card_on_one_key_is_refused(owner_engine, key):
    """D714 proof 3."""
    shop_id = _shop(owner_engine)
    with owner_engine.begin() as conn:
        _card(conn, shop_id, **key, enforced=True)
    with pytest.raises(IntegrityError) as excinfo, owner_engine.begin() as conn:
        _card(conn, shop_id, **key, status="approved", enforced=True)
    assert "uq_decision_cards_open_engine_key" in str(excinfo.value)


def test_queued_unenforced_engine_cards_on_one_key_all_stand(owner_engine):
    """The live shape (D714): several open engine cards on one key, backfilled unenforced, plus
    one enforced card on the same key -- none refused."""
    shop_id = _shop(owner_engine)
    with owner_engine.begin() as conn:
        for status in ("sent", "sent", "approved"):
            _card(conn, shop_id, status=status)
        _card(conn, shop_id, enforced=True)
        stood = conn.execute(
            text(
                "SELECT status, key_enforced FROM public.decision_cards WHERE shop_id = :s"
                " ORDER BY status, key_enforced"
            ),
            {"s": str(shop_id)},
        ).all()
    assert [tuple(r) for r in stood] == [
        ("approved", False),
        ("sent", False),
        ("sent", False),
        ("sent", True),
    ]


@pytest.mark.parametrize("over", [{"origin": "manual"}, {"origin": "chat"}, {"metric": None}])
def test_only_an_engine_card_with_a_metric_may_be_enforced(owner_engine, over):
    shop_id = _shop(owner_engine)
    with pytest.raises(IntegrityError) as excinfo, owner_engine.begin() as conn:
        _card(conn, shop_id, **over, enforced=True)
    assert "ck_decision_cards_key_enforced" in str(excinfo.value)


@pytest.mark.parametrize(
    "other",
    [
        {"origin": "manual"},
        {"origin": "chat"},
        {"metric": None},
        {"metric": "orders"},
        {"item": "item-2"},
        {"status": "measured"},
        {"status": "withdrawn"},
        {"status": "superseded"},
        {"closed": "2026-12-20 00:00:00"},
    ],
)
def test_the_key_never_blocks_other_cards(owner_engine, other):
    shop_id = _shop(owner_engine)
    with owner_engine.begin() as conn:
        _card(conn, shop_id, enforced=True)
        _card(conn, shop_id, **other)  # no IntegrityError
        if other.get("origin") in ("manual", "chat"):
            _card(conn, shop_id, **other)  # two of the same manual/Chat key are fine too
        n = conn.execute(
            text("SELECT count(*) FROM public.decision_cards WHERE shop_id = :s"),
            {"s": str(shop_id)},
        ).scalar_one()
    assert n == (3 if other.get("origin") in ("manual", "chat") else 2)


def test_rls_scopes_juli_app_to_its_shop(owner_engine):
    from tests.support.postgres import juli_app_sync_sessionmaker

    mine, theirs = _shop(owner_engine), _shop(owner_engine)
    with owner_engine.begin() as conn:
        _card(conn, mine)
        _card(conn, theirs)
    with juli_app_sync_sessionmaker() as factory, factory() as s:
        s.execute(text("SELECT set_config('app.current_shop_id', :s, true)"), {"s": str(mine)})
        seen = set(s.execute(text("SELECT shop_id FROM public.decision_cards")).scalars())
        assert seen == {mine}
        with pytest.raises(Exception) as excinfo:
            _card(s.connection(), theirs)
        assert "row-level security" in str(excinfo.value)
        s.rollback()
