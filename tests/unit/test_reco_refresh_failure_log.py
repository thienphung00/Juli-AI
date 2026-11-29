"""The nightly refresh's failure line says, in its message, the error type, the failing step and
where it failed (package frames), never the exception's text: a formatter may drop ``extra`` and
an exception message can carry client values (owner rule: type only)."""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from juli_backend.core.observability import describe_error as describe
from juli_backend.services import shopee_reco_refresh as refresh

SECRET = "secret 123"
SHOP = uuid.UUID("00000000-0000-0000-0000-0000000000a1")


class _Session:
    async def commit(self) -> None:
        return None


@asynccontextmanager
async def _factory() -> Any:
    yield _Session()


@asynccontextmanager
async def _scope(session: Any, shop_id: uuid.UUID, **_: Any) -> Any:
    yield None


def _boom_in_package() -> None:
    raise ValueError(SECRET)


def test_describe_names_type_and_package_frames_never_the_message() -> None:
    try:
        _boom_in_package()
    except ValueError as exc:
        text = describe(exc)
    # this test file is outside juli_backend: only the type remains, never the text
    assert text == "type=ValueError" and SECRET not in text


async def test_a_failing_step_logs_type_step_and_frames_not_the_message(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def shops(_: Any) -> list[Any]:
        return [SimpleNamespace(shop_id=SHOP, platform="shopee")]

    async def backfill(*_: Any, **__: Any) -> dict[str, int]:
        return {"executed": 0}

    async def env(*_: Any, **__: Any) -> object:
        return object()

    async def marked(*_: Any, **__: Any) -> dict[str, int]:
        return {"flagged": 0}

    async def rerun(*_: Any, **__: Any) -> dict[str, int]:
        raise ValueError(SECRET)

    async def no_placeholder(*_: Any, **__: Any) -> dict[str, int]:
        return {"withdrawn_placeholder": 0, "failed_cards": 0}

    import juli_backend.services.planned_changes as planned

    monkeypatch.setattr(refresh, "list_shops", shops)
    monkeypatch.setattr(refresh, "with_shop_scope", _scope)
    monkeypatch.setattr(planned, "backfill_executed", backfill)
    monkeypatch.setattr(refresh, "load_env", env)
    monkeypatch.setattr(refresh.stale, "mark_stale_by_freshness", marked)
    monkeypatch.setattr(refresh.stale, "rerun_stale", rerun)
    monkeypatch.setattr(refresh.stale, "withdraw_placeholder_cards", no_placeholder)

    with caplog.at_level(logging.ERROR, logger=refresh.__name__):
        summary = await refresh.run_refresh_all(_factory, "test")

    assert summary.shops == 1 and summary.failed == 1
    [line] = [r.getMessage() for r in caplog.records if "shop_failed" in r.getMessage()]
    assert line.startswith("shopee_reco_refresh_shop_failed type=ValueError step=rerun_stale at ")
    assert "services/shopee_reco_refresh.py:" in line and " in refresh_shop" in line
    assert SECRET not in line and "secret" not in line
