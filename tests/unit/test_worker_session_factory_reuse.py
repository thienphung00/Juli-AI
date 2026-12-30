"""Worker session factories must be created once per process (#813).

Every worker task calls `_ensure_session_factory()` on each invocation. Before this
fix each call built a fresh `create_async_engine`, opening a new connection pool and
leaving the previous one undisposed. Against the Supabase pooler's 15-client ceiling
that exhausts connections, which is what broke the deploy for 703f693a:

    FATAL: (EMAXCONNSESSION) max clients reached in session mode
"""

from __future__ import annotations

import importlib

import pytest

WORKER_TASK_MODULES = [
    "juli_backend.workers.tasks.material_analytics_precompute",
    "juli_backend.workers.tasks.action_card_refresh",
    "juli_backend.workers.tasks.tool_execution",
]

TEST_URL = "postgresql+asyncpg://u:p@localhost:5432/testdb"


@pytest.fixture(autouse=True)
def _clear_factory_cache():
    from juli_backend.database import database as db

    db._worker_factories.clear()
    yield
    db._worker_factories.clear()


def test_repeated_calls_return_the_same_factory():
    from juli_backend.database.database import ensure_worker_session_factory

    first = ensure_worker_session_factory(TEST_URL)
    second = ensure_worker_session_factory(TEST_URL)
    assert first is second, "each call must reuse the process-wide factory"


def test_repeated_calls_create_only_one_engine(monkeypatch):
    """The regression that broke the deploy: one engine per call, never disposed."""
    from juli_backend.database import database as db

    created: list[str] = []
    real_create = db.create_async_engine

    def counting_create(url, **kwargs):
        created.append(url)
        return real_create(url, **kwargs)

    monkeypatch.setattr(db, "create_async_engine", counting_create)

    for _ in range(5):
        db.ensure_worker_session_factory(TEST_URL)

    assert len(created) == 1, (
        f"expected exactly 1 engine for 5 calls, got {len(created)} — "
        "each extra engine opens another connection pool"
    )


def test_distinct_urls_get_distinct_factories():
    """Caching must key on the URL, not collapse different databases together."""
    from juli_backend.database.database import ensure_worker_session_factory

    a = ensure_worker_session_factory(TEST_URL)
    b = ensure_worker_session_factory(TEST_URL.replace("testdb", "otherdb"))
    assert a is not b


def test_first_call_publishes_the_global_session_factory():
    """get_session() depends on the global being set; that behaviour is preserved."""
    from juli_backend.database import database as db

    db._session_factory = None
    factory = db.ensure_worker_session_factory(TEST_URL)
    assert db._session_factory is factory


@pytest.mark.parametrize("module_name", WORKER_TASK_MODULES)
def test_worker_tasks_do_not_build_their_own_engine(module_name: str):
    """Every listed task must route through the shared helper.

    Five independent copies of the same lifecycle bug is why it reached production;
    this keeps them converged.
    """
    module = importlib.import_module(module_name)
    source = importlib.import_module(module.__name__).__loader__.get_source(module.__name__)
    assert "ensure_worker_session_factory" in source, (
        f"{module_name} must use the shared cached factory"
    )
    assert "create_async_engine" not in source, f"{module_name} must not construct its own engine"


# -- the API's pooled factory survives the worker helper (route-pool, 2026-12-29) ------------------
# The SSE stream (agent_runs.get_run_events_session_factory) and /ask (juli_agent.
# get_run_session_factory) call ensure_worker_session_factory inside the API process. It used to
# publish its NullPool factory as the global unconditionally, so after the first chat request every
# route's get_session opened a fresh connection instead of a pooled one.


@pytest.fixture
def api_factory(monkeypatch):
    """The API startup's pooled factory as the global (api/main.py), restored afterwards."""
    from juli_backend.database import database as db

    monkeypatch.setenv("DATABASE_URL", TEST_URL)
    factory = db.create_session_factory(db.create_api_engine(TEST_URL))
    monkeypatch.setattr(db, "_session_factory", factory)
    return factory


def _pool_name(factory) -> str:
    return type(factory.kw["bind"].pool).__name__


def test_worker_helper_keeps_the_api_pooled_factory(api_factory):
    from juli_backend.database import database as db

    worker = db.ensure_worker_session_factory(TEST_URL)

    assert _pool_name(worker) == "NullPool"  # the stream's own sessions stay unpooled
    assert db._session_factory is api_factory
    assert _pool_name(db._session_factory) == "AsyncAdaptedQueuePool"


@pytest.mark.parametrize(
    ("module_name", "dependency"),
    [
        ("juli_backend.api.routes.agent_runs", "get_run_events_session_factory"),
        ("juli_backend.api.routes.juli_agent", "get_run_session_factory"),
    ],
)
async def test_chat_route_dependency_leaves_get_session_pooled(
    api_factory, module_name, dependency
):
    """The first SSE or /ask request must not switch every later route to NullPool."""
    from juli_backend.database import database as db

    module = importlib.import_module(module_name)
    await getattr(module, dependency)()

    assert db._session_factory is api_factory
    assert _pool_name(db._session_factory) == "AsyncAdaptedQueuePool"
