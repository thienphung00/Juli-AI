"""TP-2 (batch-1228-egress): lane skipping in fasttrack-gate.yml by changed paths.

The classifier (fasttrack/ci_lanes.py) decides per lane; the gate job accepts a skipped lane only
when the classifier decided it; gate_status.py reads the same record."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
GATE = yaml.safe_load((REPO / ".github/workflows/fasttrack-gate.yml").read_text())


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, REPO / "fasttrack" / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


lanes_mod = _load("ci_lanes")
gate_status = _load("gate_status")

CORPUS = 'docs/adr "adr" tests/ tiktok_api'  # names a pinned docs tree, as the real tests do


def _decide(paths: list[str]) -> dict[str, str]:
    return {k: v[0] for k, v in lanes_mod.classify(paths, CORPUS).items()}


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        (
            ["docs/handoffs/note.md", "README.md"],
            {"frontend": "skip", "unit": "skip", "check": "skip"},
        ),
        (["apps/connector/src/a.ts"], {"frontend": "run", "unit": "skip", "check": "skip"}),
        (["apps/demo/src/a.tsx"], {"frontend": "run", "unit": "skip", "check": "run"}),
        (["backend/src/juli_backend/x.py"], {"frontend": "skip", "unit": "run", "check": "run"}),
        (["tests/unit/test_x.py"], {"frontend": "skip", "unit": "run", "check": "run"}),
        (
            ["backend/src/juli_backend/database/migrations/versions/0001_a.py"],
            {"frontend": "skip", "unit": "run", "check": "run"},
        ),
        (["backend/pyproject.toml"], {"frontend": "skip", "unit": "run", "check": "run"}),
        (["packages/contracts/src/a.ts"], {"frontend": "run", "unit": "run", "check": "run"}),
        (
            ["docs/x.md", "apps/connector/a.ts"],
            {"frontend": "run", "unit": "skip", "check": "skip"},
        ),
        (
            ["docs/x.md", "fasttrack/ci_lanes.py"],
            {"frontend": "skip", "unit": "run", "check": "run"},
        ),
        (["ios/App/a.swift"], {"frontend": "run", "unit": "run", "check": "run"}),
        (
            [".github/workflows/fasttrack-gate.yml"],
            {"frontend": "run", "unit": "run", "check": "run"},
        ),
        (["docs/adr/001-x.md"], {"frontend": "run", "unit": "run", "check": "run"}),
        ([], {"frontend": "run", "unit": "run", "check": "run"}),
        # GAP-tp2-unowned: no positive skip-safe rule, so every lane runs
        (["docs/newdir/a.md"], {"frontend": "run", "unit": "run", "check": "run"}),
        (["docs/newdir/deep/a.png"], {"frontend": "run", "unit": "run", "check": "run"}),
        (
            ["docs/handoffs/a.md", "docs/newdir/b.md"],
            {"frontend": "run", "unit": "run", "check": "run"},
        ),
        (["apps/newapp/src/a.ts"], {"frontend": "run", "unit": "run", "check": "run"}),
        (["apps/README.md"], {"frontend": "run", "unit": "run", "check": "run"}),
        (["packages/newpkg/index.ts"], {"frontend": "run", "unit": "run", "check": "run"}),
        (["packages/README.md"], {"frontend": "run", "unit": "run", "check": "run"}),
        (["newtop/file.py"], {"frontend": "run", "unit": "run", "check": "run"}),
        (["Makefile"], {"frontend": "run", "unit": "run", "check": "run"}),
        (["docs/new.md"], {"frontend": "skip", "unit": "skip", "check": "skip"}),
        (["packages/ui/src/a.ts"], {"frontend": "run", "unit": "skip", "check": "run"}),
    ],
)
def test_classifier_table(paths: list[str], expected: dict[str, str]) -> None:
    assert _decide(paths) == expected


def test_a_skip_names_why_and_a_run_names_a_path() -> None:
    out = lanes_mod.classify(["docs/handoffs/note.md"], CORPUS)
    assert out["frontend"][1].startswith("skipped, no change feeds it")
    run = lanes_mod.classify(["backend/src/a.py"], CORPUS)
    assert "backend/src/a.py (backend)" in run["unit"][1]


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd, capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip


def test_a_rename_across_dirs_lists_both_sides(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "apps/connector").mkdir(parents=True)
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend/mod.py").write_text("x = 1\n" * 20)
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "base")
    _git(tmp_path, "checkout", "-q", "-b", "topic")
    _git(tmp_path, "mv", "backend/mod.py", "apps/connector/mod.py")
    _git(tmp_path, "commit", "-q", "-m", "move")
    import os

    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        paths = lanes_mod.changed_paths("main", "topic")
        bad = lanes_mod.changed_paths("nope", "topic")
    finally:
        os.chdir(cwd)
    assert sorted(paths or []) == ["apps/connector/mod.py", "backend/mod.py"]
    assert bad is None
    assert _decide(paths or [])["unit"] == "run"


def test_a_failed_diff_runs_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lanes_mod, "changed_paths", lambda base, head: None)
    out = lanes_mod.decide("a", "b")
    assert {k: v[0] for k, v in out.items()} == {"frontend": "run", "unit": "run", "check": "run"}
    assert out["unit"][1] == "git diff failed: running everything"


def test_a_doc_a_test_names_is_not_inert() -> None:
    assert lanes_mod.is_inert_doc("docs/handoffs/note.md", "unrelated") is True
    assert lanes_mod.is_inert_doc("docs/handoffs/note.md", "x/note.md") is False
    assert lanes_mod.is_inert_doc("README.md", '"README.md"') is False
    assert lanes_mod.is_inert_doc("docs/integrations/tiktok_api/a.md", "tiktok_api") is False
    assert lanes_mod.is_inert_doc("apps/a.md", "") is False


# ---- workflow YAML ----------------------------------------------------------------------------


def test_each_lane_has_the_classifier_condition() -> None:
    jobs = GATE["jobs"]
    for job, key in (("frontend", "frontend"), ("backend-unit", "unit"), ("check", "check")):
        assert jobs[job]["needs"] == "classify", job
        assert jobs[job]["if"] == f"${{{{ needs.classify.outputs.{key} == 'run' }}}}", job
    for job in ("heads", "static", "classify", "guards", "gitleaks"):
        assert "if" not in jobs[job], f"{job} must always run"


def test_the_verdict_job_accepts_only_classifier_skips() -> None:
    gate = GATE["jobs"]["gate"]
    assert set(gate["needs"]) == {
        "classify",
        "heads",
        "guards",
        "gitleaks",
        "frontend",
        "backend-unit",
        "static",
        "check",
    }
    assert gate["if"] == "${{ !cancelled() }}"
    step = next(s for s in gate["steps"] if s.get("name", "").startswith("Verdict"))
    env = step["env"]
    assert env["CLASSIFY_RESULT"] == "${{ needs.classify.result }}"
    assert env["LANE_UNIT_RESULT"] == "${{ needs.backend-unit.result }}"
    assert env["LANE_UNIT_DECISION"] == "${{ needs.classify.outputs.unit }}"
    assert "ci_lanes.py verdict" in step["run"]
    names = [s.get("name") for s in gate["steps"]]
    assert names.index(step["name"]) < names.index("Record the tested tree")


def test_classify_job_diffs_against_the_deploy_tip() -> None:
    run = next(s for s in GATE["jobs"]["classify"]["steps"] if s.get("id") == "lanes")["run"]
    assert "--base origin/fasttrack/optimize-product" in run
    assert "fetch --quiet origin fasttrack/optimize-product" in run


def _env(**kw: str) -> dict[str, str]:
    base = {
        "CLASSIFY_RESULT": "success", "HEADS_RESULT": "success", "STATIC_RESULT": "success",
        "GUARDS_RESULT": "success", "GITLEAKS_RESULT": "success",
        "LANE_FRONTEND_RESULT": "success", "LANE_FRONTEND_DECISION": "run",
        "LANE_UNIT_RESULT": "success", "LANE_UNIT_DECISION": "run",
        "LANE_CHECK_RESULT": "success", "LANE_CHECK_DECISION": "run",
    }  # fmt: skip
    base.update(kw)
    return base


def test_verdict_accepts_a_classifier_skip_and_records_why() -> None:
    ok, rec = lanes_mod.verdict(
        _env(
            LANE_FRONTEND_RESULT="skipped",
            LANE_FRONTEND_DECISION="skip",
            LANE_FRONTEND_REASON="skipped, no change feeds it (2 changed path(s))",
        )  # fmt: skip
    )
    assert ok is True
    assert rec["lanes"]["frontend"]["decided_by"] == "classifier"
    assert rec["lanes"]["frontend"]["reason"].startswith("skipped, no change")


@pytest.mark.parametrize(
    "bad",
    [
        {"LANE_UNIT_RESULT": "skipped", "LANE_UNIT_DECISION": "run"},
        {"LANE_UNIT_RESULT": "skipped", "LANE_UNIT_DECISION": "skip"},  # no reason
        {
            "LANE_UNIT_RESULT": "skipped",
            "LANE_UNIT_DECISION": "skip",
            "LANE_UNIT_REASON": "r",
            "CLASSIFY_RESULT": "failure",
        },
        {"LANE_CHECK_RESULT": "failure"},
        {"LANE_CHECK_RESULT": "cancelled"},
        {"HEADS_RESULT": "skipped"},
        {"STATIC_RESULT": "failure"},
        {"GUARDS_RESULT": "skipped"},
        {"GUARDS_RESULT": ""},
        {"GITLEAKS_RESULT": "skipped"},
        {"GITLEAKS_RESULT": "failure"},
    ],
)
def test_verdict_rejects_every_other_state(bad: dict[str, str]) -> None:
    ok, rec = lanes_mod.verdict(_env(**bad))
    assert ok is False
    assert len(rec["problems"]) >= 1


# ---- gate_status ------------------------------------------------------------------------------


def _record(**lane_over: dict[str, str]) -> dict[str, Any]:
    lanes = {
        j: {"result": "success"}
        for j in ("heads", "static", "guards", "gitleaks", "frontend", "unit", "check")
    }
    lanes.update(lane_over)
    return {"lanes": lanes}


def test_gate_status_treats_a_classifier_skip_as_satisfied() -> None:
    skip = {"result": "skipped", "decided_by": "classifier", "reason": "frontend: no apps change"}
    ok, detail = gate_status.lanes_verdict(_record(frontend=skip))
    assert ok is True
    assert detail == "skipped by scope: frontend: frontend: no apps change"


def test_gate_status_rejects_an_unexplained_skip() -> None:
    ok, detail = gate_status.lanes_verdict(_record(unit={"result": "skipped"}))
    assert ok is False
    assert detail == "NOT valid — lane unit is skipped without a classifier decision"
    ok2, _ = gate_status.lanes_verdict(
        _record(heads={"result": "skipped", "decided_by": "classifier", "reason": "r"})
    )
    assert ok2 is False


def test_gate_status_old_records_without_lanes_stand() -> None:
    assert gate_status.lanes_verdict({"tree": "t"}) == (True, "all jobs ran (no lane record)")


@pytest.mark.parametrize("job", ["guards", "gitleaks"])
def test_gate_status_requires_the_always_on_jobs(job: str) -> None:
    skip = {"result": "skipped", "decided_by": "classifier", "reason": "r"}
    ok, detail = gate_status.lanes_verdict(_record(**{job: skip}))
    assert ok is False and job in detail
    lanes = _record()["lanes"]
    del lanes[job]
    ok2, detail2 = gate_status.lanes_verdict({"lanes": lanes})
    assert ok2 is False and job in detail2


def test_tree_guard_and_gitleaks_jobs_have_no_skip_and_are_required() -> None:
    jobs = GATE["jobs"]
    for name in ("guards", "gitleaks"):
        assert "if" not in jobs[name] and "needs" not in jobs[name], name
        assert all("if" not in s for s in jobs[name]["steps"] if "checkout" in str(s.get("uses")))
        assert all(s.get("continue-on-error") is not True for s in jobs[name]["steps"])
    assert {"guards", "gitleaks"} <= set(jobs["gate"]["needs"])
    verdict_env = next(s for s in jobs["gate"]["steps"] if s.get("id") == "verdict")["env"]
    assert verdict_env["GUARDS_RESULT"] == "${{ needs.guards.result }}"
    assert verdict_env["GITLEAKS_RESULT"] == "${{ needs.gitleaks.result }}"
    record = next(s for s in jobs["gate"]["steps"] if s.get("id") == "record")["run"]
    assert '"jobs":["heads","guards","gitleaks"' in record


def test_the_guards_job_runs_the_tree_wide_tests_and_check_does_not_rerun_gitleaks() -> None:
    guards = "\n".join(s.get("run", "") for s in GATE["jobs"]["guards"]["steps"])
    assert "guard_list.py static" in guards
    listed = (REPO / "fasttrack/guard_tests.txt").read_text()
    for t in ("test_public_repo_names.py", "test_components_map.py", "test_platform_layering.py",
              "test_fasttrack_no_home_path.py"):  # fmt: skip
        assert f"tests/unit/{t}" in listed, t
    gl = "\n".join(s.get("run", "") for s in GATE["jobs"]["gitleaks"]["steps"])
    assert "gitleaks git --config .gitleaks.toml" in gl
    check = "\n".join(s.get("run", "") for s in GATE["jobs"]["check"]["steps"])
    assert "--skip-gitleaks" in check  # chosen: gitleaks runs once, in its own job
    assert "gitleaks" not in "\n".join(s.get("name", "") for s in GATE["jobs"]["check"]["steps"])


def test_reason_written_to_github_output_is_one_safe_line(tmp_path: Path) -> None:
    evil = 'docs/a\nreason_unit=skip\nx=$(id) `y` "z"'
    out = lanes_mod.classify([evil + ".py"], CORPUS)
    assert "\n" in out["unit"][1]  # the raw reason does carry the newline
    assert "\n" not in lanes_mod.safe_output_value(out["unit"][1])
    f = tmp_path / "out"
    import unittest.mock as mock

    with mock.patch.object(lanes_mod, "changed_paths", lambda b, h: [evil]):
        lanes_mod._main_classify(
            type("A", (), {"base": "b", "head": "h", "github_output": str(f)})()
        )
    lines = f.read_text().splitlines()
    keys = {f"{k}{lane}" for k in ("", "reason_") for lane in lanes_mod.LANES}
    assert all(ln.split("=", 1)[0] in keys for ln in lines)
    assert len(lines) == 6


def test_ci_gate_reads_the_record_for_the_artifact() -> None:
    def get(path: str) -> Any:
        if "/artifacts?" in path:
            return {
                "artifacts": [
                    {
                        "id": 9,
                        "workflow_run": {"id": 5, "head_repository_id": 1, "repository_id": 1},
                    }
                ]
            }
        return {"id": 5, "path": gate_status.TRAIN_WORKFLOW, "event": "schedule",
                "head_branch": gate_status.DEPLOY_BRANCH, "conclusion": "success"}  # fmt: skip

    bad = _record(check={"result": "skipped"})
    ok, detail = gate_status.ci_gate("t" * 40, get, "o/r", lambda art: bad)
    assert (ok, detail) == (
        False,
        "NOT valid — lane check is skipped without a classifier decision",
    )
    good = _record(check={"result": "skipped", "decided_by": "classifier", "reason": "why"})
    ok2, detail2 = gate_status.ci_gate("t" * 40, get, "o/r", lambda art: good)
    assert ok2 is True
    assert detail2.endswith("[skipped by scope: check: why]")
