"""fasttrack/bin/arch_publish.py: stale detection, staging after the name check, record (ETL-V6)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from tests.support import public_repo_names as names

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "arch_publish", ROOT / "fasttrack/bin/arch_publish.py"
)
assert _spec and _spec.loader
ap = importlib.util.module_from_spec(_spec)
sys.modules["arch_publish"] = ap
_spec.loader.exec_module(ap)

REGEN = "a" * 40
OLD = "b" * 40


class FakeRunner:
    """Answers git and state.py calls from canned data and records every call."""

    def __init__(self, *, blob: str = "<html>ok</html>", fact: str | None = None):
        self.blob = blob
        self.fact = fact
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str]) -> str:
        self.calls.append(argv)
        if argv[0] == "git" and argv[1] == "log":
            return REGEN + "\n"
        if argv[0] == "git" and argv[1] == "show":
            assert argv[2] == f"{REGEN}:{ap.PAGE_PATH}"  # a blob, never the working tree
            return self.blob
        if argv[-2:] == ["--json", "show"] or argv[-1] == "show":
            facts = {ap.FACT_KEY: {"value": self.fact}} if self.fact else {}
            return json.dumps({"facts": facts})
        return ""


def test_status_is_stale_when_never_published():
    current, regen, pub = ap.status(runner=FakeRunner())
    assert (current, regen, pub) == (False, REGEN, None)


def test_status_is_stale_when_published_an_older_regen():
    assert ap.status(runner=FakeRunner(fact=f"{OLD} v1"))[0] is False


def test_status_is_current_when_published_matches():
    assert ap.status(runner=FakeRunner(fact=f"{REGEN} v2"))[0] is True


def test_stage_writes_the_deploy_branch_blob(tmp_path):
    out = ap.stage(runner=FakeRunner(blob="<p>hi</p>"), work=tmp_path)
    assert out == tmp_path / REGEN[:12] / "index.html"
    assert out.read_text() == "<p>hi</p>"


def test_stage_refuses_a_listed_name(tmp_path, monkeypatch):
    planted = "zzplantedname"
    digest = hashlib.sha256(planted.encode()).hexdigest()
    monkeypatch.setattr(names, "load_hashes", lambda *a, **k: frozenset({digest}))
    with pytest.raises(ap.PublishError, match="listed client name"):
        ap.stage(runner=FakeRunner(blob=f"<p>{planted}</p>"), work=tmp_path)
    assert list(tmp_path.rglob("index.html")) == []


def test_record_refuses_a_sha_that_is_not_the_regen_sha():
    runner = FakeRunner()
    with pytest.raises(ap.PublishError, match="not the current regen sha"):
        ap.record(OLD, "v1", session="s", runner=runner)
    assert [c for c in runner.calls if "fact" in c] == []


def test_record_stores_sha_and_version():
    runner = FakeRunner()
    ap.record(REGEN, "ver-9", session="s1", runner=runner)
    fact = runner.calls[-1]
    assert fact[2:5] == ["fact", ap.FACT_KEY, f"{REGEN} ver-9"]
    assert fact[-2:] == ["--session", "s1"]


def test_record_then_status_round_trip_through_real_state(tmp_path, monkeypatch):
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(tmp_path / "state"))
    base = FakeRunner()

    def real_state(argv: list[str]) -> str:
        return ap.run_cmd(argv) if "state.py" in " ".join(argv) else base(argv)

    ap.record(REGEN, "ver-1", session="t", runner=real_state)
    assert ap.status(runner=real_state)[0] is True


def test_cli_status_exit_codes_and_json(capsys, monkeypatch):
    monkeypatch.setattr(ap, "run_cmd", FakeRunner())
    monkeypatch.setattr(ap, "regen_sha", lambda *a, **k: REGEN)
    monkeypatch.setattr(ap, "published", lambda *a, **k: None)
    assert ap.main(["--json", "status"]) == 1
    assert json.loads(capsys.readouterr().out)["regen"] == REGEN
    monkeypatch.setattr(ap, "published", lambda *a, **k: (REGEN, "v"))
    assert ap.main(["status"]) == 0
    assert capsys.readouterr().out.strip() == f"CURRENT {REGEN}"
