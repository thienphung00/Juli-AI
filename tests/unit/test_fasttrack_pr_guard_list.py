"""GAP-pr-check-misses-guard-tests: the fast PR check runs the tree-wide guard tests.

#2467 passed the fast check and failed the full gate on tests that scan the whole tree
(components map, celery/beat registry, dry-run jobs, web paths, ratchets, additive migration
gate). `fasttrack/guard_tests.txt` names them and `fasttrack-pr.yml` runs that list.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
LIST = REPO / "fasttrack" / "guard_tests.txt"
PR_TEXT = (REPO / ".github" / "workflows" / "fasttrack-pr.yml").read_text(encoding="utf-8")
PR = yaml.safe_load(PR_TEXT)

NAMED_BY_2467 = {
    "tests/unit/test_backend_no_web_reads.py",
    "tests/unit/test_components_map.py",
    "tests/unit/test_dryrun_job.py",
    "tests/unit/test_jobs_move.py",
    "tests/unit/test_migration_additive_gate.py",
    "tests/unit/test_ratchets.py",
    "tests/unit/test_test_quality.py",
    "tests/unit/test_workflow_run_reaper.py",
}


#: GAP-guard-list-gaps-w2: three files the gate failed on after the fast check passed.
#: Listed: they read the whole tree (or fixed paths anywhere in it), so any change can break them.
TREE_GUARDS_ADDED_2026_12_24 = {
    "tests/unit/test_card_reactivation.py",  # AST-scans every backend module for approved_at = None
    "tests/web_owned/test_phase_2_5_deployment_docs.py",  # fixed README/doc paths across the tree
}
#: Left out on purpose: reads two named files (api/main.py, jobs/celery_app.py) for a boot call
#: and tests the env report's behaviour; no tree scan, so the full gate owns it.
LEFT_OUT_2026_12_24 = {"tests/unit/test_runtime_env_report.py"}

#: The guard step tolerates exactly this skip reason (test_dryrun_job's DB cases), via grep -v.
SKIP_TOLERANCE = "DATABASE_URL is not set"
DRYRUN_SKIP_REASON = "DATABASE_URL is not set to a Postgres instance"


def _listed() -> list[str]:
    return [ln.strip() for ln in LIST.read_text(encoding="utf-8").splitlines() if ln.strip()]


def test_list_is_sorted_unique_and_names_the_2467_guards() -> None:
    listed = _listed()
    assert listed == sorted(set(listed))
    assert NAMED_BY_2467 <= set(listed)
    # a DB-behaviour test belongs to the full gate, not to this tree-wide list
    assert "tests/unit/test_tba_business_tables_migration.py" not in listed


def test_every_listed_file_exists_and_collects_tests() -> None:
    listed = _listed()
    missing = [p for p in listed if not (REPO / p).is_file()]
    assert missing == []
    env = {**os.environ, "PYTHONPATH": f"{REPO / 'backend' / 'src'}{os.pathsep}{REPO}"}
    out = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", *listed],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert out.returncode == 0, out.stdout[-800:] + out.stderr[-800:]
    for path in listed:
        collected = [ln for ln in out.stdout.splitlines() if ln.startswith(f"{path}::")]
        assert len(collected) > 0, f"{path} collects 0 tests"


def test_pr_python_job_runs_the_list_in_shard_one_and_fails_on_a_skip() -> None:
    steps = PR["jobs"]["python"]["steps"]
    step = next(s for s in steps if "guard_tests.txt" in s.get("run", ""))
    assert step["if"] == "matrix.shard == 1"
    assert "pytest" in step["run"]
    assert "skipped" in step["run"]  # a skipped guard (no merge base) is a failure, not a pass
    assert PR["jobs"]["python"]["steps"][0]["with"]["fetch-depth"] == 0 or any(
        s.get("with", {}).get("fetch-depth") == 0 for s in steps
    )


def test_guard_step_also_fires_for_fasttrack_and_workflow_only_changes() -> None:
    assert "^fasttrack/" in PR_TEXT
    assert r"^\.github/" in PR_TEXT


def test_the_three_gate_failure_files_each_have_a_decision() -> None:
    listed = set(_listed())
    assert TREE_GUARDS_ADDED_2026_12_24 <= listed
    assert not LEFT_OUT_2026_12_24 & listed


def test_the_database_url_skip_tolerance_matches_the_skip_message() -> None:
    steps = PR["jobs"]["python"]["steps"]
    run = next(s for s in steps if "guard_tests.txt" in s.get("run", ""))["run"]
    assert f"grep -v '{SKIP_TOLERANCE}'" in run
    dryrun = (REPO / "tests" / "unit" / "test_dryrun_job.py").read_text(encoding="utf-8")
    assert f'reason="{DRYRUN_SKIP_REASON}"' in dryrun
    assert DRYRUN_SKIP_REASON.startswith(SKIP_TOLERANCE)
