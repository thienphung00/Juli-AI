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

import pytest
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

#: GAP-fast-check-misses-gate-tests (#2486 passed the fast check and failed the train's gate).
#: Listed: AST-scans every feature component of the web apps for a platform name.
TREE_GUARDS_ADDED_2026_12_26 = {"tests/unit/test_platform_layering.py"}
#: Not a tree-wide guard, so not listed. test_migrations needs the database at head: check.sh
#: selects it for a PR that changes a migration. test_real_shop_gaps is a consumer test of
#: the code a PR changes; only the full gate runs every consumer.
SELECTED_BY_CHECK_SH_2026_12_26 = "tests/integration/test_migrations.py"
LEFT_TO_THE_FULL_GATE_2026_12_26 = {"tests/unit/analytics_agent/bank/test_real_shop_gaps.py"}

#: The guard step tolerates exactly this skip reason (test_dryrun_job's DB cases), via grep -v.
SKIP_TOLERANCE = "DATABASE_URL is not set"
DRYRUN_SKIP_REASON = "DATABASE_URL is not set to a Postgres instance"


#: B15 re-verify F9: the migration 171 Postgres round trip skips (requires_postgres) when it has
#: no database, and check.sh's lenient runner passes a skip. Listed, so the guard step (DATABASE_URL
#: set, skips fail unless the reason starts with SKIP_TOLERANCE) fails if it does not run.
PG_ROUND_TRIPS_ADDED_2026_12_28 = {"tests/integration/test_b15_write_targets_db.py"}
PG_SKIP_REASON = "DATABASE_URL does not point at a Postgres database"


def _listed() -> list[str]:
    return [ln.strip() for ln in LIST.read_text(encoding="utf-8").splitlines() if ln.strip()]


def test_list_is_sorted_unique_and_names_the_2467_guards() -> None:
    listed = _listed()
    assert listed == sorted(set(listed))
    assert NAMED_BY_2467 <= set(listed)
    # a DB-behaviour test belongs to the full gate, not to this tree-wide list
    assert "tests/unit/test_tba_business_tables_migration.py" not in listed


@pytest.mark.timeout(
    180
)  # a nested collection of every listed file: 18 s alone, over 30 s under load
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


def test_the_2486_gate_failures_each_have_a_decision() -> None:
    listed = set(_listed())
    assert TREE_GUARDS_ADDED_2026_12_26 <= listed
    assert SELECTED_BY_CHECK_SH_2026_12_26 not in listed
    assert not LEFT_TO_THE_FULL_GATE_2026_12_26 & listed


def test_check_sh_runs_the_migration_tests_for_a_changed_migration() -> None:
    check = (REPO / "fasttrack" / "check.sh").read_text(encoding="utf-8")
    rule = check[check.index("GAP-fast-check-misses-gate-tests") :]
    rule = rule[: rule.index("esac")]
    assert "(backend/src/juli_backend/database/migrations/versions/*.py" in rule
    assert f'echo "{SELECTED_BY_CHECK_SH_2026_12_26}"' in rule
    assert (REPO / SELECTED_BY_CHECK_SH_2026_12_26).is_file()
    # the python job gives check.sh a Postgres service, so the selected file does not skip
    job = PR["jobs"]["python"]
    assert "postgres" in job["services"]


def test_the_connector_boundary_test_runs_on_a_connector_pr() -> None:
    steps = PR["jobs"]["frontend"]["steps"]
    step = next(s for s in steps if "core-boundary.test.ts" in s.get("run", ""))
    assert step["if"] == "needs.changes.outputs.connector == 'true'"


def test_a_dispatched_full_gate_names_its_pr_and_replaces_an_older_run_for_it() -> None:
    gate = yaml.safe_load((REPO / ".github/workflows/fasttrack-gate.yml").read_text())
    assert "inputs.pr" in gate["run-name"] and "'Fast-track full gate'" in gate["run-name"]
    conc = gate["concurrency"]
    # per PR when dispatched, and only then is an older run cancelled
    assert "format('pr-{0}', inputs.pr)" in conc["group"]
    assert conc["cancel-in-progress"] == "${{ inputs.pr != '' }}"
    # a train call (no pr input) is keyed by the run AND the gated commit: see the next test
    assert "format('{0}-{1}', github.run_id, inputs.ref)" in conc["group"]


def test_the_trains_parallel_bisect_gates_do_not_share_a_concurrency_group() -> None:
    """gate r1a and r1b run at once in one train run; a called workflow sees the caller's run id,
    so a group keyed by the run alone would let one half of the bisect cancel the other."""
    train = yaml.safe_load((REPO / ".github/workflows/fasttrack-train.yml").read_text())
    calls = {
        name: job
        for name, job in train["jobs"].items()
        if str(job.get("uses", "")).endswith("fasttrack-gate.yml")
    }
    parallel = [
        (a, b) for a in calls for b in calls if a < b and calls[a]["needs"] == calls[b]["needs"]
    ]
    assert len(parallel) >= 1, "the train no longer gates two bisect halves at once"
    for a, b in parallel:
        assert calls[a]["with"]["ref"] != calls[b]["with"]["ref"], (a, b)
    group = yaml.safe_load((REPO / ".github/workflows/fasttrack-gate.yml").read_text())[
        "concurrency"
    ]["group"]
    assert "inputs.ref" in group.split("||")[1]


def test_the_171_round_trip_is_a_guard_whose_skip_fails_the_step() -> None:
    assert PG_ROUND_TRIPS_ADDED_2026_12_28 <= set(_listed())
    support = (REPO / "tests" / "support" / "postgres.py").read_text(encoding="utf-8")
    assert f'reason="{PG_SKIP_REASON}"' in support
    assert not PG_SKIP_REASON.startswith(SKIP_TOLERANCE)  # so the step does not tolerate it
