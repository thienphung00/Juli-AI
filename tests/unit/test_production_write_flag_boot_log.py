"""B15 ruling 2026-12-28 (3): the production-write flag is logged once at boot, and the
post-deploy check reads it from the journal and fails when it is on.

Boot: ``assert_agent_runtime_config`` (API lifespan and worker boot, where check 7, the RLS boot
check, runs) logs one structured line, event ``production_write_flag`` with ``enabled: bool``.
Post-deploy: ``fasttrack/bin/production_write_flag_check.py`` reads journal text on stdin.
"""

from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path

import pytest

from juli_backend.workers.agent_broker_guard import AGENT_WORKFLOWS_ENABLED_ENV_VAR
from juli_backend.workers.agent_runtime_boot import assert_agent_runtime_config

REPO = Path(__file__).resolve().parents[2]
CHECK = REPO / "fasttrack" / "bin" / "production_write_flag_check.py"


def _check_module():
    spec = importlib.util.spec_from_file_location("production_write_flag_check", CHECK)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["production_write_flag_check"] = module
    spec.loader.exec_module(module)
    return module


def _boot_env(monkeypatch: pytest.MonkeyPatch, flag: str | None) -> None:
    monkeypatch.delenv(AGENT_WORKFLOWS_ENABLED_ENV_VAR, raising=False)
    monkeypatch.setenv("CELERY_BROKER_URL", "redis://localhost:6379/0")
    monkeypatch.setenv("SUPABASE_JWT_SECRET", "test-supabase-jwt-secret")
    monkeypatch.setenv("SUPABASE_URL", "https://test-project.supabase.co")
    if flag is None:
        monkeypatch.delenv("PRODUCTION_WRITE_ENABLED", raising=False)
    else:
        monkeypatch.setenv("PRODUCTION_WRITE_ENABLED", flag)


def _flag_records(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if getattr(r, "event", None) == "production_write_flag"]


@pytest.mark.parametrize("flag", [None, "false", "garbage"])
def test_boot_logs_the_flag_once_as_false(monkeypatch, caplog, flag):
    _boot_env(monkeypatch, flag)
    caplog.set_level(logging.INFO)
    assert_agent_runtime_config()
    (record,) = _flag_records(caplog)
    assert record.enabled is False
    assert record.getMessage() == "production_write_flag enabled=false"


def test_boot_logs_true_when_the_flag_is_on(monkeypatch, caplog):
    from juli_backend.jobs import agent_runtime_boot

    _boot_env(monkeypatch, "true")
    # Check 7 (RLS against the live connection) is not under test here.
    monkeypatch.setattr(
        agent_runtime_boot, "_assert_non_owner_role_rls_preconditions", lambda: None
    )
    caplog.set_level(logging.INFO)
    assert_agent_runtime_config()
    (record,) = _flag_records(caplog)
    assert record.enabled is True
    assert record.getMessage() == "production_write_flag enabled=true"


def test_the_boot_line_carries_the_boolean_and_nothing_else(monkeypatch, caplog):
    _boot_env(monkeypatch, "false")
    caplog.set_level(logging.INFO)
    assert_agent_runtime_config()
    (record,) = _flag_records(caplog)
    standard = set(vars(logging.makeLogRecord({})))
    assert set(vars(record)) - standard - {"message", "asctime"} == {"event", "enabled"}


@pytest.mark.parametrize(
    ("journal", "code"),
    [
        ('{"message": "production_write_flag enabled=false", "enabled": false}\n', 0),
        ("x\nproduction_write_flag enabled=false\n", 0),
        ("production_write_flag enabled=true\n", 1),
        # the LAST boot line decides (a restart after a flip)
        ("production_write_flag enabled=false\nproduction_write_flag enabled=true\n", 1),
        ("production_write_flag enabled=true\nproduction_write_flag enabled=false\n", 0),
        # no line: the check could not run, which is not a pass
        ("nothing here\n", 2),
        ("", 2),
    ],
)
def test_the_post_deploy_check_reads_the_last_boot_line(journal, code, capsys):
    check = _check_module()
    assert check.decide(journal.splitlines()) == code
    assert check.main([], stdin_text=journal) == code
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 1 and out[0].startswith("PRODUCTION_WRITE_FLAG ")


def test_the_deploy_runs_the_check_on_the_vps_after_the_live_api_moved():
    workflow = (REPO / ".github" / "workflows" / "fasttrack-deploy.yml").read_text()
    script = (REPO / "infra" / "scripts" / "production-write-flag-vps.sh").read_text()
    assert "production-write-flag-vps.sh" in workflow
    assert "fasttrack/bin/production_write_flag_check.py" in script
    assert "juli-api-candidate-" in script and "journalctl" in script
