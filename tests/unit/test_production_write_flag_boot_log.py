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


ON = "production_write_flag enabled=true\n"
OFF = "x\nproduction_write_flag enabled=false\n"


@pytest.mark.parametrize(
    ("expected", "journal", "code"),
    [
        pytest.param(None, OFF, 0, id="unset+off=pass"),
        pytest.param("", OFF, 0, id="empty+off=pass"),
        pytest.param("false", OFF, 0, id="false+off=pass"),
        pytest.param("true", ON, 0, id="true+on=pass"),
        pytest.param("YES", ON, 0, id="yes+on=pass"),
        pytest.param("1", ON, 0, id="1+on=pass"),
        pytest.param("false", ON, 1, id="false+on=fail"),
        pytest.param(None, ON, 1, id="unset+on=fail"),
        pytest.param("true", OFF, 1, id="true+off=fail"),
        pytest.param("garbage", ON, 1, id="garbage-is-false+on=fail"),
        # the LAST boot line decides (a restart after a flip)
        pytest.param("false", OFF + ON, 1, id="last-line-on"),
        pytest.param("false", ON + OFF, 0, id="last-line-off"),
        # no boot line: the check could not run, which is not a pass
        pytest.param("false", "nothing here\n", 2, id="no-line"),
        pytest.param("true", "", 2, id="empty-journal"),
    ],
)
def test_the_check_compares_the_boot_line_with_the_expected_value(
    expected, journal, code, capsys, monkeypatch
):
    check = _check_module()
    argv = ["check"] if expected is None else ["check", "--expect", expected]
    assert check.main(argv, stdin_text=journal) == code
    (line,) = capsys.readouterr().out.strip().splitlines()
    assert line.startswith("PRODUCTION_WRITE_FLAG ")
    if code == 1:
        want = "true" if (expected or "").lower() in ("true", "1", "yes") else "false"
        got = "false" if want == "true" else "true"
        assert f"expected {want}, boot line says {got}" in line


JSON_OFF = (
    '{"timestamp": "2026-12-29T18:20:00+0000", "level": "INFO", '
    '"logger": "juli_backend.jobs.agent_runtime_boot", '
    '"event": "production_write_flag", "enabled": false}\n'
)
JSON_ON = JSON_OFF.replace('"enabled": false', '"enabled": true')


@pytest.mark.parametrize(
    ("expected", "journal", "code"),
    [
        # GAP-flag-boot-line-not-found: the API's journal carries the JSON form only
        pytest.param("false", JSON_OFF, 0, id="json-off=pass"),
        pytest.param("true", JSON_ON, 0, id="json-on=pass"),
        pytest.param("false", JSON_ON, 1, id="json-on-unexpected=fail"),
        pytest.param("false", JSON_ON + OFF, 0, id="plain-after-json-decides"),
        pytest.param("false", OFF + JSON_ON, 1, id="json-after-plain-decides"),
        # the boolean must be a real one, and the event must be this one
        pytest.param(
            "true", JSON_ON.replace('"enabled": true', '"enabled": "true"'), 2, id="string-bool"
        ),
        pytest.param("false", JSON_OFF.replace(', "enabled": false', ""), 2, id="no-enabled"),
        pytest.param(
            "false", JSON_OFF.replace('"production_write_flag"', '"other"'), 2, id="other-event"
        ),
        pytest.param("false", "{not json production_write_flag\n", 2, id="broken-json"),
    ],
)
def test_the_check_reads_the_json_boot_line(expected, journal, code, capsys):
    check = _check_module()
    assert check.main(["check", "--expect", expected], stdin_text=journal) == code
    (line,) = capsys.readouterr().out.strip().splitlines()
    assert line.startswith("PRODUCTION_WRITE_FLAG ")


@pytest.mark.parametrize(("flag", "expected"), [(None, "false"), ("true", "true")])
def test_the_real_boot_line_through_the_api_formatter_passes_the_check(
    monkeypatch, capsys, flag, expected
):
    """Producer to consumer: the line the API actually writes, rendered by the API's own
    JsonFormatter, is what the deploy check reads. The 2026-12-29 deploy failed with
    no-boot-line because every other test fed the check a hand-written line."""
    import io

    from juli_backend.core.observability.logging import JsonFormatter
    from juli_backend.jobs import agent_runtime_boot

    _boot_env(monkeypatch, flag)
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    boot_logger = logging.getLogger(agent_runtime_boot.logger.name)
    monkeypatch.setattr(boot_logger, "level", logging.INFO)
    boot_logger.addHandler(handler)
    try:
        agent_runtime_boot.log_production_write_flag()
    finally:
        boot_logger.removeHandler(handler)
    journal = stream.getvalue()
    assert journal.count("\n") == 1
    check = _check_module()
    assert check.main(["check", "--expect", expected], stdin_text=journal) == 0
    assert capsys.readouterr().out.strip() == (
        f"PRODUCTION_WRITE_FLAG enabled={expected} expected={expected}"
    )


def test_the_expected_value_parses_like_runtime(monkeypatch):
    from juli_backend.core.config import is_production_write_enabled

    check = _check_module()
    for raw in ["", "true", "TRUE", " yes ", "1", "0", "no", "false", "on", "garbage"]:
        monkeypatch.setenv("PRODUCTION_WRITE_ENABLED", raw)
        assert check.parse_expected(raw) is is_production_write_enabled(), raw


UPSTREAM = """# Generated by infra/scripts/deploy.sh. Do not edit.
upstream juli_api {
    server 127.0.0.1:8020;
    keepalive 16;
}
"""


def _upstream(port: str) -> str:
    return UPSTREAM.replace("8020", port)


BOTH = ["juli-api-candidate-8000.service", "juli-api-candidate-8020.service"]


@pytest.mark.parametrize(
    ("port", "active", "unit"),
    [
        # two candidates active (the old slot did not stop): nginx decides, not the sort order
        pytest.param("8020", BOTH, "juli-api-candidate-8020.service", id="both-up-8020"),
        pytest.param("8000", BOTH, "juli-api-candidate-8000.service", id="both-up-8000"),
        # the other candidate is stopped
        pytest.param(
            "8020",
            ["juli-api-candidate-8020.service"],
            "juli-api-candidate-8020.service",
            id="other-stopped",
        ),
        # after a reboot: transient candidates are gone, the durable unit serves
        pytest.param("8020", ["juli-api.service"], "juli-api.service", id="reboot-durable"),
        pytest.param(
            "8020",
            ["juli-api-candidate-8000.service", "juli-api.service"],
            "juli-api.service",
            id="candidate-inactive-durable-up",
        ),
        # unit names without the suffix are the same units
        pytest.param(
            "8020", ["juli-api-candidate-8020"], "juli-api-candidate-8020.service", id="no-suffix"
        ),
    ],
)
def test_the_live_unit_is_the_one_nginx_points_at(port, active, unit):
    check = _check_module()
    assert check.select_live_unit(_upstream(port), active) == unit


@pytest.mark.parametrize(
    ("upstream", "active", "reason"),
    [
        # nginx points at 8020, only 8000 is up and the durable unit is down: never guess 8000
        (UPSTREAM, ["juli-api-candidate-8000.service"], "live-unit-not-active"),
        (UPSTREAM, [], "live-unit-not-active"),
        ("upstream juli_api {\n}\n", BOTH, "no-live-port"),
        ("", ["juli-api.service"], "no-live-port"),
    ],
)
def test_no_live_unit_is_an_error_not_a_guess(upstream, active, reason):
    check = _check_module()
    with pytest.raises(LookupError) as raised:
        check.select_live_unit(upstream, active)
    assert raised.value.args[0] == reason


def test_select_prints_the_unit_or_fails_with_exit_2(tmp_path, capsys):
    check = _check_module()
    conf = tmp_path / "api-upstream.conf"
    conf.write_text(UPSTREAM)
    both = "juli-api-candidate-8000.service juli-api-candidate-8020.service"
    assert check.main(["select", "--upstream", str(conf), "--active", both]) == 0
    assert capsys.readouterr().out.strip() == "juli-api-candidate-8020.service"
    assert check.main(["select", "--upstream", str(conf), "--active", ""]) == 2
    assert capsys.readouterr().out.strip() == "PRODUCTION_WRITE_FLAG error=live-unit-not-active"
    missing = str(tmp_path / "absent.conf")
    assert check.main(["select", "--upstream", missing, "--active", both]) == 2
    assert capsys.readouterr().out.strip() == "PRODUCTION_WRITE_FLAG error=no-api-upstream"


def test_the_deploy_passes_the_expected_value_and_reads_the_live_unit():
    workflow = (REPO / ".github" / "workflows" / "fasttrack-deploy.yml").read_text()
    script = (REPO / "infra" / "scripts" / "production-write-flag-vps.sh").read_text()
    assert "production-write-flag-vps.sh" in workflow
    assert "${{ vars.EXPECT_PRODUCTION_WRITE_ENABLED }}" in workflow
    assert "secrets.EXPECT_PRODUCTION_WRITE_ENABLED" not in workflow
    assert "envs: EXPECT_PRODUCTION_WRITE_ENABLED" in workflow
    assert "fasttrack/bin/production_write_flag_check.py" in script
    assert "/etc/nginx/juli/api-upstream.conf" in script  # the deploy's own source of truth
    assert '--expect "${EXPECT_PRODUCTION_WRITE_ENABLED:-}"' in script
    assert "journalctl" in script


def test_the_flag_check_is_its_own_gating_job_after_the_deploy():
    """A failed flag check must fail the deploy run: deploy_watch records the tag's result from
    the run's conclusion, so neither the job nor its step may continue on error."""
    import yaml

    wf = yaml.safe_load((REPO / ".github" / "workflows" / "fasttrack-deploy.yml").read_text())
    job = wf["jobs"]["production-write-flag"]
    assert job["needs"] == ["validate", "deploy"]
    assert job["if"] == "${{ !cancelled() && needs.deploy.result == 'success' }}"
    assert job["environment"] == "production"
    assert "continue-on-error" not in job
    [step] = job["steps"]
    assert "continue-on-error" not in step
    assert step["uses"] == "appleboy/ssh-action@v1.2.5"
    assert step["with"]["envs"] == "EXPECT_PRODUCTION_WRITE_ENABLED"
    assert "production-write-flag-vps.sh" in step["with"]["script"]
    assert "run" not in step  # nothing runs on the runner
    live = [s.get("with", {}).get("script", "") for s in wf["jobs"]["live-check"]["steps"]]
    assert not any("production-write-flag" in s for s in live)
