"""Regression probe for the streaming matrix's "connection is closed" flake.

`test_agent_events_streaming_matrix.py::TestRedisLoss::
test_mid_stream_loss_reconnect_via_last_event_id_replays_gaplessly` ran the live
uvicorn SSE server and the event writer on ONE pooled engine. A client
disconnect makes Starlette cancel the stream through an anyio cancel scope. If a
statement is in flight at that moment, SQLAlchemy invalidates the connection,
but the cancel scope (level-triggered) also cancels the terminate it awaits; the
pool record keeps the force-closed asyncpg connection and the session's close
checks it back in. The writer's next-but-one checkout gets it and fails at
`_check_open` with ``connection is closed``.

The first test pins that mechanism against a pooled engine (it documents why the
fixture change is needed); the second proves the fixture the streaming test now
gives the SSE server is a NullPool engine and that the same cancel there hands
no closed connection to anyone. Skipped without a reachable Postgres.
"""

# ruff: noqa: F401, F811 -- fixtures are imported verbatim from the streaming
# module (pytest resolves a fixture by its module-global name; see the sibling
# `test_agent_events_lifecycle.py` for the same pattern): the dependency-only
# ones look unused, and the used ones look redefined by the test parameters.

from __future__ import annotations

import asyncio

import anyio
import sqlalchemy
from sqlalchemy import text
from sqlalchemy.exc import InterfaceError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.pool import NullPool

from juli_backend.api.routes.agent_runs import get_run_events_session_factory
from tests.integration.test_agent_events_streaming_matrix import (
    _disposable_postgres_url,
    _postgres_schema_ready,
    build_app,
    pg_engine,
    pg_request_session_factory,
    pg_server_engine,
    pg_server_session_factory,
    pg_session_factory,
)
from tests.support.postgres import requires_postgres

pytestmark = requires_postgres

_CHECKOUTS = 3


async def _warm(factory: async_sessionmaker[AsyncSession]) -> None:
    """Two connections in the pool, like a writer that has emitted before."""
    first, second = factory(), factory()
    await first.execute(text("select 1"))
    await second.execute(text("select 1"))
    await first.close()
    await second.close()


async def _cancel_in_flight_query(factory: async_sessionmaker[AsyncSession]) -> None:
    """An anyio cancel scope cancels a running statement, as Starlette's
    StreamingResponse does on client disconnect; then the session closes."""
    victim = factory()
    await victim.execute(text("select 1"))
    with anyio.CancelScope() as scope:

        async def _cancel_soon() -> None:
            await asyncio.sleep(0.05)
            scope.cancel()

        canceller = asyncio.create_task(_cancel_soon())
        await victim.execute(text("select pg_sleep(2)"))
    await canceller
    assert scope.cancelled_caught, "the statement must have been cancelled in flight"
    await victim.close()


async def _checkouts(factory: async_sessionmaker[AsyncSession]) -> list[str]:
    """N sequential sessions run a trivial statement and commit, like the sink's
    emits; returns ``ok`` or ``closed`` per checkout."""
    results: list[str] = []
    for _ in range(_CHECKOUTS):
        session = factory()
        try:
            await session.execute(text("select 1"))
            await session.commit()
            results.append("ok")
        except InterfaceError as exc:
            assert "connection is closed" in str(exc), exc
            results.append("closed")
        finally:
            await session.close()
    return results


class TestCancelledQueryOnPooledEngine:
    async def test_shared_pooled_engine_hands_the_writer_a_closed_connection(
        self, pg_session_factory
    ):
        # The pre-fix wiring: server and writer on one pooled engine.
        await _warm(pg_session_factory)
        await _cancel_in_flight_query(pg_session_factory)

        assert "closed" in await _checkouts(pg_session_factory), (
            f"SQLAlchemy {sqlalchemy.__version__}: no closed connection came back from the "
            "pool after an anyio-cancelled statement. If this went red after a SQLAlchemy "
            "bump, the upstream defect (a cancel during cleanup returns a closed connection "
            "to the pool) may be fixed; re-check whether the server/writer engine split in "
            "the streaming matrix is still needed, and update this pin."
        )


class TestStreamingServerFactory:
    async def test_server_factory_is_nullpool_and_hands_out_no_closed_connection(
        self, pg_session_factory, pg_server_session_factory
    ):
        server_engine = pg_server_session_factory.kw["bind"]
        assert isinstance(server_engine.sync_engine.pool, NullPool), (
            "the live SSE server must read through its own NullPool engine, "
            "as production's ensure_worker_session_factory does"
        )
        assert server_engine is not pg_session_factory.kw["bind"], (
            "the SSE server must not share the event writer's engine"
        )

        await _warm(pg_session_factory)
        await _cancel_in_flight_query(pg_server_session_factory)

        assert await _checkouts(pg_session_factory) == ["ok"] * _CHECKOUTS
        assert await _checkouts(pg_server_session_factory) == ["ok"] * _CHECKOUTS


class TestStreamingMatrixWiring:
    async def test_built_app_streams_on_a_nullpool_engine_apart_from_the_writer(
        self, pg_session_factory, pg_request_session_factory, pg_server_session_factory
    ):
        app = build_app(
            pg_request_session_factory,
            subscriber=None,
            stream_session_factory=pg_server_session_factory,
        )
        stream_factory = await app.dependency_overrides[get_run_events_session_factory]()
        stream_engine = stream_factory.kw["bind"]

        assert isinstance(stream_engine.sync_engine.pool, NullPool), (
            "the app's stream sessions must be NullPool, as ensure_worker_session_factory"
        )
        assert stream_engine is not pg_session_factory.kw["bind"], (
            "the app's stream sessions must not share the event writer's engine"
        )
