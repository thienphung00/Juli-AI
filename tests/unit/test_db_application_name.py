"""Every prod connection carries a Postgres application_name (EG-1)."""

from __future__ import annotations

import pytest

from juli_backend.database import database as db

PG_URL = "postgresql+asyncpg://u:p@localhost:5432/testdb"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("DB_APPLICATION_NAME", raising=False)
    db._worker_factories.clear()
    yield
    db._worker_factories.clear()


def test_api_engine_is_named_api(monkeypatch):
    captured: dict = {}
    real = db.create_async_engine

    def spy(url, **kw):
        captured.update(kw)
        return real(url, **kw)

    monkeypatch.setattr(db, "create_async_engine", spy)
    db.create_api_engine(PG_URL)
    assert captured["connect_args"]["server_settings"] == {"application_name": "api"}


def test_worker_engine_is_named_worker(monkeypatch):
    captured: dict = {}
    real = db.create_async_engine

    def spy(url, **kw):
        captured.update(kw)
        return real(url, **kw)

    monkeypatch.setattr(db, "create_async_engine", spy)
    db.ensure_worker_session_factory(PG_URL)
    assert captured["connect_args"]["server_settings"] == {"application_name": "worker"}
    assert captured["hide_parameters"] is True


def test_env_overrides_the_name(monkeypatch):
    monkeypatch.setenv("DB_APPLICATION_NAME", "api-canary")
    out = db._with_application_name(PG_URL, "api", {})
    assert out["connect_args"]["server_settings"]["application_name"] == "api-canary"


def test_caller_connect_args_are_kept():
    kwargs = {"connect_args": {"ssl": "require", "server_settings": {"jit": "off"}}}
    out = db._with_application_name(PG_URL, "worker", kwargs)
    assert out["connect_args"] == {
        "ssl": "require",
        "server_settings": {"jit": "off", "application_name": "worker"},
    }


def test_non_postgres_url_is_untouched():
    assert db._with_application_name("sqlite+aiosqlite://", "api", {}) == {}


class _FakeDbapi:
    def __init__(self) -> None:
        self.log: list[str] = []

    def cursor(self):
        log = self.log

        class Cur:
            def execute(self, sql: str) -> None:
                log.append(sql)

            def close(self) -> None:
                log.append("close")

        return Cur()

    def commit(self) -> None:
        self.log.append("commit")


@pytest.mark.parametrize(("make", "name"), [("api", "api"), ("worker", "worker")])
def test_a_new_connection_runs_set_application_name_and_commits(make, name):
    # Supavisor replaces the startup application_name, so the SET after connect is what counts.
    if make == "api":
        engine = db.create_api_engine(PG_URL)
    else:
        db.ensure_worker_session_factory(PG_URL)
        engine = next(iter(db._worker_factories.values())).kw["bind"]
    fake = _FakeDbapi()
    for fn in engine.sync_engine.pool.dispatch.connect:
        if fn.__name__ == "_set_name":
            fn(fake, None)
    assert fake.log == [f"SET application_name = '{name}'", "close", "commit"]


def test_an_unsafe_name_installs_no_listener(monkeypatch):
    monkeypatch.setenv("DB_APPLICATION_NAME", "x'; drop table t; --")
    engine = db.create_api_engine(PG_URL)
    names = [fn.__name__ for fn in engine.sync_engine.pool.dispatch.connect]
    assert "_set_name" not in names


@pytest.mark.parametrize(("port", "installed"), [(5432, True), (6543, False)])
def test_set_is_skipped_on_the_transaction_pooler_port(port, installed):
    engine = db.create_api_engine(f"postgresql+asyncpg://u:p@localhost:{port}/testdb")
    names = [fn.__name__ for fn in engine.sync_engine.pool.dispatch.connect]
    assert ("_set_name" in names) is installed


def test_an_invalid_name_logs_a_warning_without_the_url(monkeypatch, caplog):
    monkeypatch.setenv("DB_APPLICATION_NAME", "bad name!")
    with caplog.at_level("WARNING", logger=db.logger.name):
        db.create_api_engine(PG_URL)
    assert [r.getMessage() for r in caplog.records] == ["db_application_name_invalid_skipped"]
