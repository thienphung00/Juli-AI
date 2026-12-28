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
