"""GAP-pr-check-misses-guard-tests: the fast PR check runs the tree-wide guard tests.

#2467 passed the fast check and failed the full gate on tests that scan the whole tree
(components map, celery/beat registry, dry-run jobs, web paths, ratchets, additive migration
gate). `fasttrack/guard_tests.txt` names the static ones (run by the unconditional `guards` job of
`fasttrack-pr.yml`) and `fasttrack/guard_db_tests.txt` the ones that need Postgres (run in the
python job's shard 1); `fasttrack/guard_list.py` and `fasttrack/bin/prepush.sh` read both.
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
DB_LIST = REPO / "fasttrack" / "guard_db_tests.txt"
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


#: The only entries that need Postgres (guard_db_tests.txt). The db list cannot grow (or
#: shrink) without this test changing: every other entry must run in the unconditional
#: `guards` job.
DB_ENTRIES = [
    "tests/integration/test_b15_write_targets_db.py",  # ETL-B15: 171 up/down/up on Postgres
    "tests/integration/test_b5_switch_trigger_db.py",  # ETL-B5 D861: 174 trigger on Postgres
    "tests/unit/test_alembic_autogenerate_guard.py",
    "tests/unit/test_dryrun_job.py",
]


def _files() -> list[str]:
    """The listed paths without a ``::node`` suffix (a line may name one test of a file)."""
    return sorted({entry.split("::", 1)[0] for entry in _listed()})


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
#: guard runs on every PR, so each is named here and must be in guard_tests.txt.
STATIC_GUARDS_2026_12_27 = {
    "tests/unit/analytics_agent/bank/test_bank_ratchet.py",
    "tests/unit/test_architecture_ownership.py",  # committed architecture.json / index.html fresh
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
#: test_forbidden_import_contracts is OUT: gate-only (GATE_ONLY_PINS_EXCLUDED_2026_12_28).
LEFT_OUT_2026_12_27 = {"tests/unit/test_runtime_env_report.py"}
#: A static guard whose file is not named *ratchet* is added to the set above by hand; a ratchet
#: is found by name below, so a new one cannot be forgotten.


#: batch-1227-harness-3 merge with #2522: each pins a function or workflow another PR may change,
#: and the fast check selects tests by file name only, so it missed them. Static (no database).
CROSS_PR_PINS_2026_12_29 = {
    "tests/unit/test_fasttrack_autotag_moved_items.py",
    "tests/unit/test_fasttrack_autotag_two_prs.py",
    "tests/unit/test_fasttrack_d778_ready_fast.py",
}


#: ETL-B15 ruling 6: 171's Postgres round trip is a db guard, and its skip reason is NOT the
#: tolerated one, so a skipped round trip fails the step instead of passing it.
PG_ROUND_TRIPS_ADDED_2026_12_28 = {"tests/integration/test_b15_write_targets_db.py"}
PG_SKIP_REASON = "DATABASE_URL does not point at a Postgres database"


def test_the_171_round_trip_is_a_db_guard_whose_skip_fails_the_step() -> None:
    assert PG_ROUND_TRIPS_ADDED_2026_12_28 <= set(guard_list.read(LIST)[1])
    support = (REPO / "tests" / "support" / "postgres.py").read_text(encoding="utf-8")
    assert f'reason="{PG_SKIP_REASON}"' in support
    assert not PG_SKIP_REASON.startswith(SKIP_TOLERANCE)  # so the step does not tolerate it


def test_the_cross_pr_pins_are_static_guards() -> None:
    static, db = guard_list.read()
    assert sorted(CROSS_PR_PINS_2026_12_29 - set(static)) == []
    assert not CROSS_PR_PINS_2026_12_29 & set(db)


def test_every_ratchet_test_file_is_in_the_one_list() -> None:
    listed = {entry.split("::")[0] for entry in _static()}
    ratchets = {
        str(p.relative_to(REPO)) for p in (REPO / "tests").rglob("test_*ratchet*.py") if p.is_file()
    }
    assert ratchets, "found no ratchet test files: the glob is wrong"
    assert sorted(ratchets - listed) == []


def test_the_named_static_guards_are_in_the_one_list() -> None:
    assert sorted(STATIC_GUARDS_2026_12_27 - set(_static())) == []
    assert guard_list.read()[1] == DB_ENTRIES  # guard_db_tests.txt, the db list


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


#: CF-2 (batch-1228-egress): pins that failed only in the full gate (ci-failure-causes.md,
#: 14 days to 2026-12-28), cheap, no database. Each is listed, so the fast check runs it.
GATE_ONLY_PINS_LISTED_2026_12_28 = {
    "tests/unit/test_architecture_ownership.py",  # architecture.json fresh (4 gate runs)
    "tests/unit/test_core_money.py",  # kernel shim importers do not grow (2)
    "tests/unit/test_shopee_platform_literal_ratchet.py",  # platform-literal count ratchet
    "tests/unit/test_r3_layers_ratchet.py",  # upward imports never grow
    "tests/unit/analytics_agent/test_chat_numbers_check.py",  # no SQL query tool
    "tests/domains/stock_alert/test_stock_alert_email_split.py",  # email contract pin
    "tests/unit/test_fasttrack_w52_train.py",  # pins the PR workflow job list
    "tests/unit/test_sample_shop_reset.py",  # new tables classified (8 runs)
    "tests/unit/test_ingest_reader_block_clear.py",
    "tests/unit/test_w3_t1_shopee_unchanged.py",
    "tests/unit/test_campaign_metrics_daily_readers.py",  # every module naming the table
    "tests/unit/test_test_durations_paths.py",  # every durations entry names a file
    "tests/unit/test_contract_parity_producers.py",
    "tests/unit/test_shop_chain_market_step.py",
    "tests/unit/test_data_use_consents.py",  # cross-PR deferred-tail pin
    "tests/unit/test_llm_gate.py",
    "tests/unit/test_reviewer_no_write.py",  # every route as reviewer writes nothing
    "tests/web_owned/test_issue_397_demo_workspace_contract.py",  # demo source reads only
}
#: One test of a file whose other cases need a database at head: only the no-DB case is listed.
GATE_ONLY_NODE_PINS_2026_12_28 = {
    "tests/integration/test_jobs_run_as_app_role.py::test_every_registered_job_is_classified"
}
#: Named in the evidence and left out on purpose, each with the reason.
GATE_ONLY_PINS_EXCLUDED_2026_12_28 = {
    "tests/domains/market_forecast/test_shopee_market_search.py": "131 s alone, a connector test",
    "tests/unit/test_reviewer_seller_routes.py": "100 s alone, a consumer test of changed routes",
    "tests/unit/test_forbidden_import_contracts.py": (
        "AST-walks the tree; passes its 30 s timeout only unloaded"
    ),
    "tests/unit/test_tba_business_tables_migration.py": (
        "mixes database cases with its pins; kept in the full gate"
    ),
    "tests/integration/test_two_tenant_isolation_proof.py": (
        "needs the database at head; the DB gate owns it"
    ),
    "tests/integration/test_source_daily_delete_grant_db.py": "database behaviour",
    "tests/integration/test_b10_ingest_captured_at_grant_db.py": "database behaviour",
    "tests/integration/test_change_attribution_db.py": "database behaviour",
    "tests/integration/test_shopee_reco_db.py": "database behaviour",
    "tests/integration/test_agent_events_streaming_matrix.py": "flaky redis-loss timing",
    "tests/unit/test_b10_measure_frontend_a1.py": "consumer test of changed code",
}


def test_every_gate_only_pin_from_the_evidence_is_listed_or_excluded_with_a_reason() -> None:
    listed = set(_listed())
    assert GATE_ONLY_PINS_LISTED_2026_12_28 <= listed
    assert GATE_ONLY_NODE_PINS_2026_12_28 <= listed
    excluded = set(GATE_ONLY_PINS_EXCLUDED_2026_12_28)
    assert not excluded & set(_files())
    assert all(reason.strip() for reason in GATE_ONLY_PINS_EXCLUDED_2026_12_28.values())
    for path in excluded | GATE_ONLY_PINS_LISTED_2026_12_28:
        assert (REPO / path).is_file(), path


def test_a_node_pin_names_a_test_that_exists_and_never_the_whole_database_file() -> None:
    for entry in GATE_ONLY_NODE_PINS_2026_12_28:
        path, name = entry.split("::")
        assert f"def {name}(" in (REPO / path).read_text(encoding="utf-8")
        # the whole file is not also listed: its database cases would run (and are not measured)
        assert path not in _listed()


def _write_lists(tmp_path, static: str, db: str | None = None):
    (tmp_path / "t.py").write_text("", encoding="utf-8")
    lst = tmp_path / "guard_tests.txt"
    lst.write_text(static, encoding="utf-8")
    if db is not None:
        (tmp_path / "guard_db_tests.txt").write_text(db, encoding="utf-8")
    return lst


def test_guard_list_reader_reads_the_static_and_the_db_file(tmp_path) -> None:
    lst = _write_lists(tmp_path, "# c\nt.py\n\nt.py::a\n", "# db\nt.py::b\n")
    assert guard_list.read(lst, tmp_path) == (["t.py", "t.py::a"], ["t.py::b"])


def test_guard_list_reader_rejects_an_entry_in_both_files(tmp_path) -> None:
    lst = _write_lists(tmp_path, "t.py::a\n", "t.py::a\n")
    with pytest.raises(ValueError, match="both") as excinfo:
        guard_list.read(lst, tmp_path)
    assert "t.py::a" in str(excinfo.value)


def test_guard_list_reader_rejects_a_missing_file_and_whitespace(tmp_path) -> None:
    with pytest.raises(ValueError, match="does not exist") as missing:
        guard_list.read(_write_lists(tmp_path, "gone.py\n"), tmp_path)
    assert "gone.py" in str(missing.value)
    with pytest.raises(ValueError, match="whitespace") as spaced:
        guard_list.read(_write_lists(tmp_path, "t.py::a b\n"), tmp_path)
    assert "t.py::a b" in str(spaced.value)
    with pytest.raises(ValueError, match="does not exist") as db_missing:
        guard_list.read(_write_lists(tmp_path, "t.py\n", "gone_db.py\n"), tmp_path)
    assert "gone_db.py" in str(db_missing.value)


def test_the_two_files_parse_with_no_marker_and_no_entry_in_both() -> None:
    static, db = guard_list.read()
    assert static == guard_list.read_one(LIST) and db == guard_list.read_one(DB_LIST)
    assert static and db and not set(static) & set(db)
    for path in (LIST, DB_LIST):
        assert "# [db]" not in path.read_text(encoding="utf-8")  # the one-file marker is gone


def _prepush_read(path: Path) -> list[str]:
    """prepush.sh's read_list, run by bash on ``path`` (the same function, not a copy)."""
    script = (REPO / "fasttrack" / "bin" / "prepush.sh").read_text(encoding="utf-8")
    body = script[script.index("    read_list() {") :]
    body = body[: body.index("\n    }\n") + len("\n    }\n")]
    out = subprocess.run(
        ["bash", "-c", body + 'read_list "$1"', "read_list", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    return [ln for ln in out.stdout.splitlines() if ln]


def test_prepush_reads_the_same_two_lists_as_guard_list() -> None:
    script = (REPO / "fasttrack" / "bin" / "prepush.sh").read_text(encoding="utf-8")
    assert 'GUARD_LIST="${GUARD_LIST:-fasttrack/guard_tests.txt}"' in script
    assert 'GUARD_DB_LIST="${GUARD_DB_LIST:-fasttrack/guard_db_tests.txt}"' in script
    static, db = guard_list.read()
    assert _prepush_read(LIST) == static
    assert _prepush_read(DB_LIST) == db
