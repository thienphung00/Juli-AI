"""SAPI-C1 A2 / S4 on a REAL Postgres (``fasttrack/bin/pg-test.sh`` only; the ``session``
fixture is SQLite and has no advisory locks, RLS or SECURITY DEFINER).

A2: two workers racing a refresh of one grant make ONE vendor call; exactly one refresh token
is stored (Shopee's is single use) and both workers hold a valid access token. An invalid grant
ends ``needs_reauth`` and the beat cycle does not raise.

S4: migration 159 as deployed: RLS keeps shop B out of shop A's grant (as ``juli_app``),
tokens are ciphertext at rest, ``enumerate_shopee_grants()`` lists active grants only and has
no token column, ``juli_app`` has no DELETE.
"""

from __future__ import annotations

import asyncio
import os
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from juli_backend.core.config.runtime import async_database_url
from juli_backend.core.security.credential_refresh import RefreshStatus
from juli_backend.core.security.shopee_credential_refresh import refresh_shopee_grant
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.integrations.shopee.errors import ShopeeAuthError
from juli_backend.models.models import Shop, User
from juli_backend.repositories.shopee_credentials import ShopeeCredentialRepo
from juli_backend.workers.tasks.shopee_credential_refresh import run_shopee_refresh_cycle
from tests.support.postgres import (
    database_url,
    juli_app_async_sessionmaker,
    owner_sync_engine,
    requires_postgres,
)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pytestmark = [pytest.mark.asyncio, requires_postgres]


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@pytest.fixture(scope="module", autouse=True)
def _migrated():
    os.environ.setdefault("TIKTOK_TOKEN_ENCRYPTION_KEY", "pg-test-token-key")
    cfg = Config(os.path.join(REPO_ROOT, "alembic.ini"))
    cfg.set_main_option(
        "script_location", os.path.join(REPO_ROOT, "backend/src/juli_backend/database/migrations")
    )
    command.upgrade(cfg, "head")
    yield


@pytest_asyncio.fixture
async def factory():
    engines = []

    def _make():
        engine = create_async_engine(async_database_url(database_url()), poolclass=NullPool)
        engines.append(engine)
        return async_sessionmaker(engine, expire_on_commit=False)

    yield _make
    for engine in engines:
        await engine.dispose()


async def _seed(make, *, app="erp", access_in=timedelta(minutes=10)):
    async with make()() as session:
        user = User(id=uuid.uuid4(), phone=f"+8491{uuid.uuid4().int % 10_000_000:07d}")
        session.add(user)
        await session.flush()
        shop = Shop(id=uuid.uuid4(), user_id=user.id, shop_name="Shopee PG test shop")
        session.add(shop)
        await session.flush()
        grant = await ShopeeCredentialRepo(session).save_grant(
            shop.id,
            app=app,
            environment="sandbox",
            shopee_shop_id=2000002,
            access_token="OLD-ACC",
            refresh_token="OLD-REF",
            access_expires_at=_now() + access_in,
        )
        await session.commit()
        return shop.id, grant.id


class SlowRefresher:
    """Holds the vendor call long enough for the second worker to contend for the lock."""

    def __init__(self, delay: float = 0.5, error: Exception | None = None) -> None:
        self._delay = delay
        self._error = error
        self._lock = threading.Lock()
        self.calls: list[str] = []

    def refresh_access_token(self, refresh_token: str, shopee_shop_id: int) -> dict:
        with self._lock:
            self.calls.append(refresh_token)
        time.sleep(self._delay)
        if self._error is not None:
            raise self._error
        n = uuid.uuid4().hex[:8]
        return {"access_token": f"ACC-{n}", "refresh_token": f"REF-{n}", "expire_in": 14400}


async def test_a2_two_racing_workers_one_vendor_call_one_stored_refresh_token(factory):
    make = factory
    shop_id, grant_id = await _seed(make)
    refresher = SlowRefresher()

    async def worker(delay: float):
        await asyncio.sleep(delay)
        async with make()() as session:
            async with with_shop_scope(session, shop_id):
                return await refresh_shopee_grant(
                    session, grant_id, auth_for_app=lambda a, e: refresher, force=True
                )

    a, b = await asyncio.gather(worker(0), worker(0.1))
    assert refresher.calls == ["OLD-REF"], "the single-use refresh token was spent once"
    assert {a.status, b.status} <= {RefreshStatus.REFRESHED, RefreshStatus.LOCKED}
    assert RefreshStatus.REFRESHED in {a.status, b.status}
    with owner_sync_engine() as engine, engine.connect() as conn:
        stored = conn.execute(
            text("SELECT refresh_token, access_expires_at FROM shopee_credentials WHERE id = :i"),
            {"i": grant_id},
        ).one()
    assert stored[0].startswith("enc:v1:")
    async with make()() as session:
        async with with_shop_scope(session, shop_id):
            current = await ShopeeCredentialRepo(session).active(shop_id, "erp", "sandbox")
    assert current.refresh_token.startswith("REF-") and current.access_token.startswith("ACC-")
    # both workers hold the stored (valid) access token
    assert a.grant.access_token == current.access_token == b.grant.access_token


async def test_a2_an_invalid_grant_ends_needs_reauth_and_the_cycle_never_raises(factory):
    make = factory
    shop_id, grant_id = await _seed(make)
    refresher = SlowRefresher(delay=0, error=ShopeeAuthError("error_auth", "invalid", "r"))
    async with make()() as session:
        summary = await run_shopee_refresh_cycle(session, auth_for_app=lambda a, e: refresher)
    assert summary.failed >= 1
    with owner_sync_engine() as engine, engine.connect() as conn:
        status = conn.execute(
            text("SELECT status FROM shopee_credentials WHERE id = :i"), {"i": grant_id}
        ).scalar_one()
    assert status == "needs_reauth"


async def test_s4_rls_keeps_another_shop_out_as_juli_app(factory):
    shop_a, grant_a = await _seed(factory)
    shop_b, _ = await _seed(factory, app="ads")
    async with juli_app_async_sessionmaker() as app_factory:
        async with app_factory() as session:
            async with with_shop_scope(session, shop_b):
                visible = await session.execute(
                    text("SELECT count(*) FROM shopee_credentials WHERE id = :i"), {"i": grant_a}
                )
                assert visible.scalar_one() == 0
                updated = await session.execute(
                    text("UPDATE shopee_credentials SET status = 'revoked' WHERE id = :i"),
                    {"i": grant_a},
                )
                assert updated.rowcount == 0
            await session.rollback()
        async with app_factory() as session:
            async with with_shop_scope(session, shop_a):
                with pytest.raises(Exception) as exc:
                    await session.execute(
                        text("DELETE FROM shopee_credentials WHERE id = :i"), {"i": grant_a}
                    )
                assert "permission denied" in str(exc.value).lower()


async def test_s4_the_enumerator_lists_active_grants_without_tokens(factory):
    shop_id, grant_id = await _seed(factory)
    async with factory()() as session:
        async with with_shop_scope(session, shop_id):
            await ShopeeCredentialRepo(session).revoke(shop_id, "erp", "sandbox")
            await session.commit()
    shop2, grant2 = await _seed(factory, app="ams")
    async with juli_app_async_sessionmaker() as app_factory:
        async with app_factory() as session:
            result = await session.execute(text("SELECT * FROM public.enumerate_shopee_grants()"))
            columns = list(result.keys())
            ids = {row[0] for row in result.all()}
    assert not any("token" in c for c in columns)
    assert grant2 in ids and grant_id not in ids


def _schema_state() -> tuple[bool, bool, bool]:
    """(table exists, enumerator exists, juli_app may execute the enumerator)."""
    with owner_sync_engine() as engine, engine.connect() as conn:
        table = conn.execute(text("SELECT to_regclass('public.shopee_credentials')")).scalar()
        fn = conn.execute(
            text("SELECT to_regprocedure('public.enumerate_shopee_grants()')")
        ).scalar()
        can_execute = (
            fn is not None
            and conn.execute(
                text(
                    "SELECT has_function_privilege("
                    "'juli_app', 'public.enumerate_shopee_grants()', 'EXECUTE')"
                )
            ).scalar()
        )
    return table is not None, fn is not None, bool(can_execute)


async def test_zz_migration_159_downgrades_and_upgrades_again():
    """Rework 4, last in the module: upgrade -> downgrade to 158 -> upgrade head. The downgrade
    drops the table and the enumerator; the second upgrade restores both and juli_app's grant.
    Alembic runs in a thread: its env must not share this test's event loop."""
    states = await asyncio.to_thread(_round_trip_159)
    present, gone = (True, True, True), (False, False, False)
    assert states == [present, gone, present]


def _round_trip_159() -> list[tuple[bool, bool, bool]]:
    """(table, enumerator, juli_app EXECUTE) after upgrade, downgrade to 158, upgrade again."""
    from juli_backend.core.config.runtime import sync_database_url

    cfg = Config(os.path.join(REPO_ROOT, "alembic.ini"))
    cfg.set_main_option(
        "script_location", os.path.join(REPO_ROOT, "backend/src/juli_backend/database/migrations")
    )
    cfg.set_main_option("sqlalchemy.url", sync_database_url(database_url()))
    command.upgrade(cfg, "head")
    states = [_schema_state()]
    command.downgrade(cfg, "158_b12_tiktok_ads_daily")
    states.append(_schema_state())
    command.upgrade(cfg, "head")
    states.append(_schema_state())
    return states
