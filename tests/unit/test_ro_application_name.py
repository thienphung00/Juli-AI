"""Every read-only tool labels its Postgres session "ro:<tool>" (EG-1)."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

BIN = Path(__file__).resolve().parents[2] / "fasttrack" / "bin"
URL = "postgresql://u:p@localhost:6543/db"


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, BIN / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(name, mod)
    spec.loader.exec_module(mod)
    return mod


smoke = _load("smoke_deploy")
dryrun = _load("dryrun_job")
shape = _load("shape_probe")


class _Stop(Exception):
    pass


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    def spy(url: str, **kw: Any) -> Any:
        seen.update(kw)
        raise _Stop

    monkeypatch.setattr("sqlalchemy.ext.asyncio.create_async_engine", spy)
    return seen


def test_smoke_ro_engine_carries_the_tool_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, captured: dict[str, Any]
) -> None:
    dsn = tmp_path / "ro.dsn"
    dsn.write_text(URL)
    monkeypatch.setattr(smoke, "DSN_FILE", dsn)
    monkeypatch.setattr(smoke, "APPLICATION_NAME", "ro:live_check")
    with pytest.raises(_Stop):
        smoke.ro_engine()
    settings = captured["connect_args"]["server_settings"]
    assert settings["application_name"] == "ro:live_check"
    assert settings["default_transaction_read_only"] == "on"


def test_dryrun_engine_is_named(captured: dict[str, Any]) -> None:
    job = next(iter(dryrun.JOBS.values()))
    out = asyncio.run(dryrun.run(URL, job, shop=None, limit_seconds=5))
    assert out.code == 1
    assert captured["connect_args"] == {"server_settings": {"application_name": "ro:dryrun_job"}}


def test_shape_probe_engine_is_named(captured: dict[str, Any]) -> None:
    async def go() -> None:
        async with shape.open_ro(URL, limit_seconds=5):
            pass

    with pytest.raises(_Stop):
        asyncio.run(go())
    assert captured["connect_args"] == {"server_settings": {"application_name": "ro:shape_probe"}}


@pytest.mark.parametrize(
    ("script", "name"),
    [
        ("live_check.py", "ro:live_check"),
        ("metric_diff.py", "ro:metric_diff"),
        ("freeze_check.py", "ro:freeze_check"),
    ],
)
def test_each_tool_sets_its_name_right_before_ro_engine(script: str, name: str) -> None:
    lines = (BIN / script).read_text().splitlines()
    at = next(i for i, ln in enumerate(lines) if ln.strip() == "eng = smoke.ro_engine()")
    assert lines[at - 1].strip() == f'smoke.APPLICATION_NAME = "{name}"'
