"""GAP-pr-check-misses-guard-tests: the fast PR check runs the tree-wide guard tests.

#2467 passed the fast check and failed the full gate on tests that scan the whole tree
(components map, celery/beat registry, dry-run jobs, web paths, ratchets, additive migration
gate). `fasttrack/guard_tests.txt` names them and `fasttrack-pr.yml` runs that list.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]


def _load_guard_list():
    """fasttrack/guard_list.py, the one reader of the list (not an importable package)."""
    spec = importlib.util.spec_from_file_location(
        "guard_list_under_test", REPO / "fasttrack" / "guard_list.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


guard_list = _load_guard_list()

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


def _listed() -> list[str]:
    static, db = guard_list.read(LIST)
    return static + db


def _static() -> list[str]:
    return guard_list.read(LIST)[0]


#: The only entries that need Postgres. The db section cannot grow (or shrink) without this
#: test changing: every other entry must run in the unconditional `guards` job.
DB_ENTRIES = [
    "tests/unit/test_alembic_autogenerate_guard.py",
    "tests/unit/test_dryrun_job.py",
]


def test_list_is_sorted_unique_and_names_the_2467_guards() -> None:
    static, db = guard_list.read(LIST)
    listed = static + db
    assert static == sorted(set(static)) and db == sorted(set(db))
    assert not set(static) & set(db)
    assert NAMED_BY_2467 - set(DB_ENTRIES) <= set(static)
    assert db == DB_ENTRIES
    # a DB-behaviour test belongs to the full gate, not to this tree-wide list
    assert "tests/unit/test_tba_business_tables_migration.py" not in listed


@pytest.mark.timeout(
    180
)  # a nested collection of every listed file: 18 s alone, over 30 s under load
def test_every_listed_file_exists_and_collects_tests() -> None:
    listed = _listed()
    missing = [p for p in listed if not (REPO / p.split("::")[0]).is_file()]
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
        # a node id (file::test) collects as itself; a file collects as file::test lines
        prefix = path if "::" in path else f"{path}::"
        collected = [ln for ln in out.stdout.splitlines() if ln.startswith(prefix)]
        assert len(collected) > 0, f"{path} collects 0 tests"


def test_pr_python_job_runs_the_list_in_shard_one_and_fails_on_a_skip() -> None:
    steps = PR["jobs"]["python"]["steps"]
    step = next(s for s in steps if "guard_list.py db" in s.get("run", ""))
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
    listed = set(_static())
    assert TREE_GUARDS_ADDED_2026_12_24 <= listed
    assert not LEFT_OUT_2026_12_24 & listed


def test_the_database_url_skip_tolerance_matches_the_skip_message() -> None:
    steps = PR["jobs"]["python"]["steps"]
    run = next(s for s in steps if "guard_list.py db" in s.get("run", ""))["run"]
    assert f"grep -v '{SKIP_TOLERANCE}'" in run
    dryrun = (REPO / "tests" / "unit" / "test_dryrun_job.py").read_text(encoding="utf-8")
    assert f'reason="{DRYRUN_SKIP_REASON}"' in dryrun
    assert DRYRUN_SKIP_REASON.startswith(SKIP_TOLERANCE)


def test_the_2486_gate_failures_each_have_a_decision() -> None:
    listed = set(_static())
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


#: GAP-fast-check-skips-ratchets-r1: static guards (no database, cheap) the full gate failed on
#: after the fast check passed, because check.sh runs only the tests a PR touches. Rule: a static
#: guard runs on every PR, so each is named here and must be in the one list.
STATIC_GUARDS_2026_12_27 = {
    "tests/unit/analytics_agent/bank/test_bank_ratchet.py",
    "tests/unit/test_architecture_ownership.py",  # committed architecture.json / index.html fresh
    "tests/unit/test_forbidden_import_contracts.py",
    "tests/unit/test_platform_layering.py",
    "tests/unit/test_r3_import_linter_wrapper.py",  # the L0-L6 layers contract (lint-imports)
    "tests/unit/test_r3_layers_ratchet.py",
    "tests/unit/test_shopee_platform_literal_ratchet.py",
    "tests/unit/test_test_quality.py",  # merge-base mode: the step sets GITHUB_BASE_REF
    # the module's DB cases skip without DATABASE_URL; only the classification test is static
    "tests/integration/test_jobs_run_as_app_role.py::test_every_registered_job_is_classified",
}
#: Left out on purpose (recorded earlier decisions): test_runtime_env_report, test_real_shop_gaps
#: (see LEFT_OUT_2026_12_24 and LEFT_TO_THE_FULL_GATE_2026_12_26), and every database-only case.
#: test_forbidden_import_contracts is IN: its two heavy tests need the guards job's --timeout=120.
LEFT_OUT_2026_12_27 = {"tests/unit/test_runtime_env_report.py"}
#: A static guard whose file is not named *ratchet* is added to the set above by hand; a ratchet
#: is found by name below, so a new one cannot be forgotten.


def test_every_ratchet_test_file_is_in_the_one_list() -> None:
    listed = {entry.split("::")[0] for entry in _static()}
    ratchets = {
        str(p.relative_to(REPO)) for p in (REPO / "tests").rglob("test_*ratchet*.py") if p.is_file()
    }
    assert ratchets, "found no ratchet test files: the glob is wrong"
    assert sorted(ratchets - listed) == []


def test_the_named_static_guards_are_in_the_one_list() -> None:
    assert sorted(STATIC_GUARDS_2026_12_27 - set(_static())) == []
    assert guard_list.read(LIST)[1] == DB_ENTRIES


def test_a_left_out_guard_stays_out_on_purpose() -> None:
    assert LEFT_OUT_2026_12_27 & set(_listed()) == set()


def _job(name: str) -> dict:
    return PR["jobs"][name]


def test_the_guards_job_runs_on_every_pr_with_no_database() -> None:
    job = _job("guards")
    assert "if" not in job and "needs" not in job  # nothing can skip it or hold it back
    assert "services" not in job  # no Postgres
    assert all("DATABASE_URL" not in str(step.get("env", {})) for step in job["steps"])
    assert any(s.get("with", {}).get("fetch-depth") == 0 for s in job["steps"])  # merge base
    trigger = PR.get("on", PR.get(True))  # YAML 1.1 reads the key `on` as True
    assert not [k for k in trigger["pull_request"] if k in ("paths", "paths-ignore")]
    # a deletion-only or any-path PR still reaches it: it is not behind the changes job
    assert PR["jobs"]["python"]["needs"] == "changes"


def test_the_guards_job_runs_every_static_entry_in_some_shard_and_fails_on_a_skip() -> None:
    job = _job("guards")
    shards = job["strategy"]["matrix"]["shard"]
    step = next(s for s in job["steps"] if "guard_list.py static" in s.get("run", ""))
    assert f'static "${{SHARD}}" {len(shards)}' in step["run"]
    assert "--timeout=120" in step["run"]  # a runner-sized per-test timeout, not pytest.ini's 30 s
    assert "grep '^SKIPPED'" in step["run"] and "exit 1" in step["run"]
    static, _db = guard_list.read(LIST)
    got = [e for n in shards for e in guard_list.static_shards(static, len(shards))[n - 1]]
    assert sorted(got) == sorted(static)  # every static entry in exactly one shard


def test_every_entry_of_the_list_runs_in_at_least_one_job() -> None:
    static, db = guard_list.read(LIST)
    guards_run = "\n".join(s.get("run", "") for s in _job("guards")["steps"])
    python_run = "\n".join(s.get("run", "") for s in _job("python")["steps"])
    assert "guard_list.py static" in guards_run
    assert "guard_list.py db" in python_run
    assert static and db and not set(static) & set(db)
    assert "guard_list.py static" not in python_run  # no static entry runs only behind the filter


def test_the_verdict_requires_the_guards_job_to_succeed() -> None:
    fast = _job("fast")
    assert fast["needs"].count("guards") == 1
    assert len(fast["needs"]) == len(set(fast["needs"]))
    env = next(s for s in fast["steps"] if "Verdict" in s.get("name", ""))
    assert env["env"]["GUARDS_RESULT"] == "${{ needs.guards.result }}"
    run = env["run"]
    assert '[ "${GUARDS_RESULT}" = success ]' in run  # skipped, cancelled or empty fail


def test_the_python_job_is_still_behind_the_changed_area_filter() -> None:
    job = _job("python")
    assert job["if"] == "needs.changes.outputs.python == 'true'"


def test_the_local_fast_loop_stays_quick_and_the_guards_flag_is_opt_in() -> None:
    pre = (REPO / "fasttrack" / "predeploy.sh").read_text(encoding="utf-8")
    job = pre[pre.index("job_unit_fast()") :]
    job = job[: job.index("\n}\n")]
    assert 'if [ "${GUARDS}" = 1 ]' in job and "guard_list.py static" in job
    assert "--guards" in pre.split("set -")[0]  # named in the header
    assert "GUARDS=0" in pre


def test_a_reader_failure_or_an_empty_list_fails_the_step_not_runs_everything() -> None:
    steps = [
        next(s for s in _job("guards")["steps"] if "guard_list.py static" in s.get("run", "")),
        next(s for s in _job("python")["steps"] if "guard_list.py db" in s.get("run", "")),
    ]
    for step in steps:
        run = step["run"]
        # `mapfile < <(cmd)` hides cmd's exit status from `set -e`: it must not be used
        assert "< <(" not in run
        assert 'GUARDS_OUT="$(python fasttrack/guard_list.py' in run
        assert '[ -n "${GUARDS_OUT}" ] ||' in run and "exit 1" in run
        assert 'mapfile -t GUARDS <<<"${GUARDS_OUT}"' in run
        assert "set -euo pipefail" in run
    pre = (REPO / "fasttrack" / "predeploy.sh").read_text(encoding="utf-8")
    job = pre[pre.index("job_unit_fast()") :]
    job = job[: job.index("\n}\n")]
    assert 'out="$("${PYTHON}" fasttrack/guard_list.py static)" || return 1' in job
    assert '[ -n "${out}" ]' in job


def test_the_verdict_runs_even_when_a_job_failed_and_bandit_is_in_guards() -> None:
    assert _job("fast")["if"] in ("${{ !cancelled() }}", "${{ always() }}")
    bandit = next(s for s in _job("guards")["steps"] if "bandit" in s.get("run", ""))
    assert bandit["run"].strip() == "bandit -r backend/src/juli_backend -ll"
    assert bandit["if"] == "matrix.shard == 2"


def _write_list(tmp_path, text: str):
    (tmp_path / "t.py").write_text("", encoding="utf-8")
    lst = tmp_path / "list.txt"
    lst.write_text(text, encoding="utf-8")
    return lst


def test_guard_list_reader_splits_at_the_marker(tmp_path) -> None:
    lst = _write_list(tmp_path, "# c\nt.py\nt.py::a\n# [db]\nt.py::b\n")
    assert guard_list.read(lst, tmp_path) == (["t.py", "t.py::a"], ["t.py::b"])


def test_guard_list_reader_rejects_a_second_marker(tmp_path) -> None:
    lst = _write_list(tmp_path, "t.py\n# [db]\n# [db]\n")
    with pytest.raises(ValueError, match="second") as excinfo:
        guard_list.read(lst, tmp_path)
    assert "'# [db]' marker" in str(excinfo.value)


def test_guard_list_reader_rejects_a_missing_file_and_whitespace(tmp_path) -> None:
    with pytest.raises(ValueError, match="does not exist") as missing:
        guard_list.read(_write_list(tmp_path, "gone.py\n"), tmp_path)
    assert "gone.py" in str(missing.value)
    with pytest.raises(ValueError, match="whitespace") as spaced:
        guard_list.read(_write_list(tmp_path, "t.py::a b\n"), tmp_path)
    assert "t.py::a b" in str(spaced.value)
