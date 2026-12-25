"""SCA-B1 on a REAL Postgres (``fasttrack/bin/pg-test.sh`` only; the ``session`` fixture is SQLite
and has no RLS, roles or grants).

The gateway runs as the route runs it: a ``juli_app`` login, the shop's scope
(``with_shop_scope``), ``services.ingest.ingest`` -> ``sc_advisor`` -> ``repositories/sc_advisor``
(the tenant tables as ``juli_app``, the two shared tables inside ``ops_role``). Checked:

- a Top Từ Khóa post and a Cạnh Tranh post (5 / 1 / empty, SCA-P0 fixtures) land as ``juli_app``;
  a same-week Cạnh Tranh re-read replaces the week's matches (DELETE grant + policy) and a
  same-week keyword re-read updates in place (UPDATE grant + policy);
- shop B's scope sees none of shop A's keyword, match or log rows;
- ``juli_app`` has no direct grant on the shared tables; ``juli_ops`` has exactly its verbs;
  the read log is append-only for ``juli_app``;
- 165 downgrades to exactly 163's state (no ``sc_*`` table) and upgrades again (S2 DATAJOB:
  the migration writes nothing outside the five tables; a rerun of ``upgrade head`` is a no-op).
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from juli_backend.core.config.runtime import async_database_url
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.models.models import Shop, User
from juli_backend.services import ingest as svc
from tests.support.consent import grant_service_consent
from tests.support.postgres import (
    database_url,
    juli_app_async_sessionmaker,
    owner_sync_engine,
    requires_postgres,
)
from tests.unit.test_sca_b1_ingest import (
    _all_competing,
    _body,
    _fixture,
    keyword_rows,
)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
#: asyncio_mode = auto (pytest.ini) runs the async tests; the sync ones carry no asyncio mark
pytestmark = [requires_postgres]
REV_165 = "165_sca_b1_ingest"
BEFORE_165 = "163_etl_i2_pins_update"
TENANT = ("sc_keyword_snapshots", "sc_competitor_matches", "sc_read_log")
SHARED = ("sc_competitor_products", "sc_competitor_facts")
NOW = datetime(2026, 12, 22, 5, 0)


@pytest.fixture(autouse=True)
def _no_minimum(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MIN_VERSION", "0.0.0")


def _cfg() -> Config:
    cfg = Config(os.path.join(REPO_ROOT, "alembic.ini"))
    cfg.set_main_option(
        "script_location", os.path.join(REPO_ROOT, "backend/src/juli_backend/database/migrations")
    )
    return cfg


@pytest.fixture(scope="module", autouse=True)
def _migrated():
    command.upgrade(_cfg(), "head")
    yield


@pytest_asyncio.fixture
async def owner_factory():
    engine = create_async_engine(async_database_url(database_url()), poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _shop(make) -> uuid.UUID:
    async with make() as session:
        user = User(id=uuid.uuid4(), phone=f"+8494{uuid.uuid4().int % 10_000_000:07d}")
        session.add(user)
        await session.flush()
        shop = Shop(
            id=uuid.uuid4(), user_id=user.id, shop_name="SCA PG test shop", platform="shopee"
        )
        session.add(shop)
        await session.flush()
        await grant_service_consent(session, shop.id)
        await session.commit()
        return shop.id


async def _post(app_factory, shop_id, dataset, body, now=NOW):
    async with app_factory() as session:
        async with with_shop_scope(session, shop_id):
            result = await svc.ingest(
                session,
                shop_id=shop_id,
                platform="shopee",
                dataset=dataset,
                body=svc.IngestBody.model_validate(body),
                token_id=None,
                now=now,
            )
        await session.commit()
    return result


def _owner_count(table: str, shop_id: uuid.UUID | None = None) -> int:
    with owner_sync_engine() as engine, engine.connect() as conn:
        if shop_id is None:
            return conn.execute(text("SELECT count(*) FROM public." + table)).scalar_one()  # nosec B608
        return conn.execute(
            text("SELECT count(*) FROM public." + table + " WHERE shop_id = :s"),  # nosec B608
            {"s": shop_id},
        ).scalar_one()


async def test_posts_land_as_juli_app_and_same_week_rereads_replace_or_update(owner_factory):
    shop = await _shop(owner_factory)
    facts_before = _owner_count("sc_competitor_facts")
    async with juli_app_async_sessionmaker() as app_factory:
        await _post(
            app_factory,
            shop,
            "sc_top_keywords",
            _body(keyword_rows(_fixture("top_keywords_3x30.json"))),
        )
        await _post(app_factory, shop, "sc_competing_products", _body(_all_competing()))
        assert _owner_count("sc_keyword_snapshots", shop) == 90
        assert _owner_count("sc_competitor_matches", shop) == 6
        assert _owner_count("sc_read_log", shop) == 4
        assert _owner_count("sc_competitor_facts") >= facts_before  # shared: other tests add too
        # the next day, same ISO week: the keyword set is replaced per category (a different set:
        # one keyword renamed in each category, so no category passes 30), matches are replaced
        renamed = [
            {**r, "keyword": r["keyword"] + " moi"} if r["rank"] == 30 else r
            for r in keyword_rows(_fixture("top_keywords_3x30.json"))
        ]
        later = _body(renamed)
        later["captured_at"] = "2026-12-23T02:00:00+00:00"
        later["period"] = {"start": "2026-12-23", "end": "2026-12-23", "granularity": "period"}
        await _post(app_factory, shop, "sc_top_keywords", later, now=datetime(2026, 12, 23, 5, 0))
        rows = _all_competing()
        again = _body(rows[:2])  # own item 1 now has 2 matches
        again["captured_at"] = "2026-12-23T02:00:00+00:00"
        again["period"] = {"start": "2026-12-23", "end": "2026-12-23", "granularity": "period"}
        await _post(
            app_factory, shop, "sc_competing_products", again, now=datetime(2026, 12, 23, 5, 0)
        )
    assert _owner_count("sc_keyword_snapshots", shop) == 90  # DELETE grant + policy at work
    assert _owner_count("sc_competitor_matches", shop) == 3  # 2 (replaced) + 1 untouched


async def test_another_shops_scope_sees_none_of_the_rows(owner_factory):
    shop_a = await _shop(owner_factory)
    shop_b = await _shop(owner_factory)
    async with juli_app_async_sessionmaker() as app_factory:
        await _post(app_factory, shop_a, "sc_competing_products", _body(_all_competing()))
        async with app_factory() as session:
            async with with_shop_scope(session, shop_b):
                seen = {
                    t: (
                        await session.execute(
                            text("SELECT count(*) FROM public." + t + " WHERE shop_id = :s"),  # nosec B608
                            {"s": shop_a},
                        )
                    ).scalar_one()
                    for t in TENANT
                }
            await session.rollback()
    assert seen == {t: 0 for t in TENANT}
    assert _owner_count("sc_competitor_matches", shop_a) == 6


def _privilege(conn, role: str, table: str, verb: str) -> bool:
    return conn.execute(
        text("SELECT has_table_privilege(:r, :t, :v)"),
        {"r": role, "t": "public." + table, "v": verb},
    ).scalar_one()


def test_grants_follow_the_lanes():
    want_app = {
        "sc_keyword_snapshots": {"SELECT", "INSERT", "UPDATE", "DELETE"},
        "sc_competitor_matches": {"SELECT", "INSERT", "DELETE"},
        "sc_read_log": {"SELECT", "INSERT"},
        "sc_competitor_products": set(),
        "sc_competitor_facts": set(),
    }
    want_ops = {"sc_competitor_products": {"SELECT", "INSERT", "UPDATE"},
                "sc_competitor_facts": {"SELECT", "INSERT"}}  # fmt: skip
    verbs = ("SELECT", "INSERT", "UPDATE", "DELETE")
    with owner_sync_engine() as engine, engine.connect() as conn:
        for table, allowed in want_app.items():
            got = {v for v in verbs if _privilege(conn, "juli_app", table, v)}
            assert got == allowed, (table, got)
        for table, allowed in want_ops.items():
            got = {v for v in verbs if _privilege(conn, "juli_ops", table, v)}
            assert got == allowed, (table, got)
        rls = dict(
            conn.execute(
                text(
                    "SELECT relname, relrowsecurity FROM pg_class "
                    "WHERE relname IN ('sc_keyword_snapshots', 'sc_competitor_matches', "
                    "'sc_read_log', 'sc_competitor_products', 'sc_competitor_facts')"
                )
            ).all()
        )
    assert rls == {t: True for t in (*TENANT, *SHARED)}


def test_zz_165_downgrades_to_163_exactly_and_upgrades_again():
    """Relative to 165: first down to 165 itself (a later migration's tables are not 165's), then
    165 -> 163 must remove exactly the five tables."""

    def tables(conn) -> set[str]:
        return {
            r
            for (r,) in conn.execute(
                text(
                    "SELECT tablename FROM pg_tables "
                    "WHERE schemaname = 'public' AND tablename LIKE 'sc\\_%'"
                )
            ).all()
        }

    with owner_sync_engine() as engine:
        command.downgrade(_cfg(), REV_165)
        with engine.connect() as conn:
            before_all = {
                r
                for (r,) in conn.execute(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                )
            }
        command.downgrade(_cfg(), BEFORE_165)
        try:
            with engine.connect() as conn:
                assert tables(conn) == set()
                after_down = {
                    r
                    for (r,) in conn.execute(
                        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                    )
                }
            assert before_all - after_down == {*TENANT, *SHARED}
        finally:
            command.upgrade(_cfg(), "head")
        command.upgrade(_cfg(), "head")  # a rerun is a no-op
        with engine.connect() as conn:
            assert tables(conn) == {*TENANT, *SHARED}
