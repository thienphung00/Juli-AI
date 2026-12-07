"""W50 t2: deploy skips the test jobs on a VALID tree (A9) and duration-balanced shards (A10)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


gate_status = _load("gate_status_w50", REPO / "fasttrack" / "gate_status.py")
ci_shard = _load("ci_shard_w50", REPO / "fasttrack" / "ci_shard.py")
update_durations = _load(
    "update_test_durations_w50", REPO / "fasttrack" / "bin" / "update_test_durations.py"
)

DEPLOY = yaml.safe_load((REPO / ".github/workflows/fasttrack-deploy.yml").read_text())
# W52 T2: the full gate (8+8 shards) moved from fasttrack-pr.yml to fasttrack-gate.yml.
PR = yaml.safe_load((REPO / ".github/workflows/fasttrack-gate.yml").read_text())
TEST_JOBS = ("frontend", "backend-unit", "static", "check")


# ---- A9: the decision ------------------------------------------------------------------


def _art(run_id: int) -> dict:
    return {
        "expired": False,
        "workflow_run": {"id": run_id, "repository_id": 1, "head_repository_id": 1},
    }


def _run(run_id: int, **over) -> dict:
    run = {
        "id": run_id,
        "path": gate_status.PR_WORKFLOW,
        "event": "pull_request",
        "conclusion": "success",
        "pull_requests": [{"number": 7}],
        "html_url": "https://example.invalid/r",
        "updated_at": "2026-12-07T00:00:00Z",
    }
    run.update(over)
    return run


def _get(artifacts: list[dict], runs: dict[int, dict]):
    def get(path: str):
        if "/actions/artifacts?" in path:
            return {"artifacts": artifacts}
        return runs[int(path.rsplit("/", 1)[1])]

    return get


def test_a_valid_tree_skips_the_tests():
    mode, detail = gate_status.deploy_gate_mode("t" * 40, _get([_art(5)], {5: _run(5)}), "o/r")
    assert mode == "valid"
    assert "run 5" in detail


def test_a_tree_with_no_pr_artifact_runs_the_full_gate():
    # A hotfix tagged straight from a batch branch has no fasttrack-pr.yml run for its tree.
    mode, detail = gate_status.deploy_gate_mode("t" * 40, _get([], {}), "o/r")
    assert mode == "none"
    assert "MISSING" in detail


def test_a_failed_or_foreign_run_runs_the_full_gate():
    failed = gate_status.deploy_gate_mode(
        "t" * 40, _get([_art(5)], {5: _run(5, conclusion="failure")}), "o/r"
    )
    wrong_wf = gate_status.deploy_gate_mode(
        "t" * 40, _get([_art(5)], {5: _run(5, path=".github/workflows/other.yml")}), "o/r"
    )
    assert failed[0] == "none" and wrong_wf[0] == "none"


def _fork_art(run_id: int) -> dict:
    art = _art(run_id)
    art["workflow_run"]["head_repository_id"] = 2
    return art


def _expired_art(run_id: int) -> dict:
    return {**_art(run_id), "expired": True}


def test_an_artifact_that_does_not_qualify_never_makes_the_gate_valid():
    cases = {
        "fork": ([_fork_art(5)], {5: _run(5)}),
        "expired": ([_expired_art(5)], {5: _run(5)}),
        "not a pull_request event": ([_art(5)], {5: _run(5, event="push")}),
        "not fasttrack-pr.yml": ([_art(5)], {5: _run(5, path=".github/workflows/pr.yml")}),
    }
    got = {
        name: gate_status.deploy_gate_mode("t" * 40, _get(arts, runs), "o/r")[0]
        for name, (arts, runs) in cases.items()
    }
    assert got == {name: "none" for name in cases}


def test_a_disqualified_newer_artifact_does_not_hide_a_valid_older_one():
    # The API lists newest first. A newer artifact from a fork says nothing about the tests
    # of this tree, so the older same-repo pull_request run still counts.
    arts = [_fork_art(9), _art(5)]
    mode, detail = gate_status.deploy_gate_mode(
        "t" * 40, _get(arts, {9: _run(9), 5: _run(5)}), "o/r"
    )
    assert (mode, "run 5" in detail) == ("valid", True)


def test_the_latest_run_for_the_tree_decides_so_an_older_pass_is_not_valid_after_a_newer_failure():
    # Artifacts are listed newest first. Run 9 (newer) concluded failure (e.g. a re-run
    # failed after the gate artifact was uploaded); run 5 (older) passed. Same tree: the
    # latest verdict wins, so the full gate runs. Failing closed costs one slow deploy.
    arts = [_art(9), _art(5)]
    runs = {9: _run(9, conclusion="failure"), 5: _run(5)}
    mode, detail = gate_status.deploy_gate_mode("t" * 40, _get(arts, runs), "o/r")
    assert mode == "none"
    assert "run 9 concluded failure" in detail


def test_any_doubt_runs_the_full_gate():
    def boom(path: str):
        raise RuntimeError("api unreachable")

    mode, detail = gate_status.deploy_gate_mode("t" * 40, boom, "o/r")
    assert mode == "none"
    assert "api unreachable" in detail


def test_github_output_lines_carry_the_mode_and_tree(tmp_path):
    out = tmp_path / "out"
    gate_status.write_github_output(out, "valid", "t" * 40)
    assert out.read_text().splitlines() == ["gate=valid", "tree=" + "t" * 40]


# ---- A9: the workflow ------------------------------------------------------------------


def test_deploy_validate_decides_and_logs_the_gate():
    validate = DEPLOY["jobs"]["validate"]
    assert validate["outputs"]["gate"] == "${{ steps.gate.outputs.gate }}"
    step = next(s for s in validate["steps"] if s.get("id") == "gate")
    assert "gate_status.py" in step["run"] and "--github-output" in step["run"]
    assert step["env"]["GITHUB_TOKEN"] == "${{ github.token }}"
    assert DEPLOY["permissions"] == {"contents": "read", "actions": "read"}


def test_the_test_jobs_are_skipped_only_when_the_gate_is_valid():
    for name in TEST_JOBS:
        cond = DEPLOY["jobs"][name]["if"]
        assert "needs.validate.outputs.gate != 'valid'" in cond, name
        assert "validate" in DEPLOY["jobs"][name]["needs"] or name == "check"


def test_migration_safety_and_build_are_never_skipped_by_the_gate():
    for name in ("validate", "build", "plan", "backup", "deploy"):
        job = DEPLOY["jobs"][name]
        assert "gate != 'valid'" not in str(job.get("if", "")), name
    assert "needs.plan.outputs.backup == 'true'" in DEPLOY["jobs"]["backup"]["if"]


def test_a_skipped_test_job_counts_only_for_a_valid_gate():
    for name in ("backup", "deploy"):
        cond = DEPLOY["jobs"][name]["if"]
        assert "!cancelled()" in cond and "needs.validate.result == 'success'" in cond
        for job in TEST_JOBS:
            ok = f"needs.{job}.result == 'success'"
            skip = f"needs.{job}.result == 'skipped' && needs.validate.outputs.gate == 'valid'"
            assert ok in cond and skip in cond, (name, job)
        assert "validate" in DEPLOY["jobs"][name]["needs"]


# ---- A10: duration-balanced shards -------------------------------------------------------


def test_the_gate_runs_eight_shards_in_both_workflows():
    for wf in (PR, DEPLOY):
        for job in ("backend-unit", "check"):
            assert wf["jobs"][job]["strategy"]["matrix"]["shard"] == list(range(1, 9)), job
            runs = "\n".join(s.get("run", "") for s in wf["jobs"][job]["steps"])
            assert " 8" in runs or "/8" in runs
            assert " 4 <" not in runs and "/4" not in runs
    for job in ("backend-unit", "check"):
        assert PR["jobs"][job]["strategy"] == DEPLOY["jobs"][job]["strategy"]


def test_the_shard_script_uses_the_durations_file_in_ci():
    for wf in (PR, DEPLOY):
        runs = "\n".join(s.get("run", "") for s in wf["jobs"]["backend-unit"]["steps"])
        assert "ci_shard.py" in runs
    text = (REPO / "fasttrack" / "ci_shard.py").read_text()
    assert "test-durations.json" in text


def _synthetic(n: int) -> dict[str, float]:
    return {f"tests/unit/test_f{i:03d}.py": float((i * 37) % 90 + 1) for i in range(n)}


def test_packing_puts_every_file_in_exactly_one_shard_deterministically():
    durations = _synthetic(120)
    files = sorted(durations)
    a = ci_shard.shards_by_duration(files, 8, durations)
    b = ci_shard.shards_by_duration(list(reversed(files)), 8, durations)
    assert a == b
    flat = [p for shard in a for p in shard]
    assert sorted(flat) == files and len(flat) == len(set(flat))


def test_packing_balances_a_synthetic_set_within_1_3x():
    durations = _synthetic(200)
    packed = ci_shard.shards_by_duration(sorted(durations), 8, durations)
    loads = [sum(durations[p] for p in shard) for shard in packed]
    assert max(loads) <= 1.3 * min(loads)


def test_unknown_files_get_the_median_duration():
    durations = {"a.py": 10.0, "b.py": 30.0, "c.py": 20.0}
    assert ci_shard.median_duration(durations) == 20.0
    packed = ci_shard.shards_by_duration(["a.py", "new1.py", "new2.py"], 2, durations)
    assert sorted(p for s in packed for p in s) == ["a.py", "new1.py", "new2.py"]
    # a=10 and the two unknowns at 20 each: the unknowns do not share a shard with each other
    assert any(p == "new1.py" for p in packed[0]) != any(p == "new2.py" for p in packed[0])


def test_a_missing_or_empty_durations_file_falls_back_to_size_packing(tmp_path):
    f = tmp_path / "t.py"
    f.write_text("x = 1\n")
    packed = ci_shard.shards([str(f)], 2, durations_path=tmp_path / "nope.json")
    assert [p for s in packed for p in s] == [str(f)]


def test_main_prints_one_shards_files(tmp_path, monkeypatch, capsys):
    dur = tmp_path / "d.json"
    dur.write_text(json.dumps({"files": {"a.py": 5, "b.py": 5, "c.py": 5}}))
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO("a.py\nb.py\nc.py\n"))
    assert ci_shard.main(["ci_shard.py", "1", "2", "--durations", str(dur)]) == 0
    first = capsys.readouterr().out.split()
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO("a.py\nb.py\nc.py\n"))
    assert ci_shard.main(["ci_shard.py", "2", "2", "--durations", str(dur)]) == 0
    second = capsys.readouterr().out.split()
    assert sorted(first + second) == ["a.py", "b.py", "c.py"]


def test_the_committed_durations_file_is_well_formed():
    data = json.loads((REPO / "fasttrack" / "ci" / "test-durations.json").read_text())
    assert data["source"] and data["files"]
    assert all(isinstance(v, (int, float)) and v >= 0 for v in data["files"].values())
    assert any(k.startswith("tests/unit/") for k in data["files"])


def test_update_durations_reads_junit_and_sums_per_file(tmp_path):
    xml = tmp_path / "j.xml"
    xml.write_text(
        "<testsuites><testsuite>"
        '<testcase classname="tests.unit.test_a" name="t1" time="1.5"/>'
        '<testcase classname="tests.unit.test_a.TestX" name="t2" time="0.5"/>'
        '<testcase classname="tests.unit.test_b" name="t1" time="3"/>'
        "</testsuite></testsuites>"
    )
    got = update_durations.durations_from_junit(
        [xml], known_files=["tests/unit/test_a.py", "tests/unit/test_b.py", "tests/unit/test_c.py"]
    )
    assert got == {"tests/unit/test_a.py": 2.0, "tests/unit/test_b.py": 3.0}
