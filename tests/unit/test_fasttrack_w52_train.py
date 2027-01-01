"""W52 T1/T2 (owner D359/D360): the deploy train, the fast PR check, the reusable full gate and
the `train:ready` label. Workflow structure via yaml.safe_load (actionlint is not installed);
candidate selection, bisect and label logic with fake GitHub payloads. No network, no database."""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
WF = REPO / ".github" / "workflows"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


train = _load("w52_train", REPO / "fasttrack" / "train.py")
gate_status = _load("w52_gate_status", REPO / "fasttrack" / "gate_status.py")
state = _load("w52_state", REPO / "fasttrack" / "state.py")


def _wf(name: str) -> tuple[str, dict]:
    text = (WF / name).read_text()
    return text, yaml.safe_load(text)


TRAIN_TEXT, TRAIN = _wf("fasttrack-train.yml")
GATE_TEXT, GATE = _wf("fasttrack-gate.yml")
PR_TEXT, PR = _wf("fasttrack-pr.yml")
LABEL_TEXT, LABEL = _wf("fasttrack-train-label.yml")
FIVE = ["heads", "frontend", "backend-unit", "static", "check"]


# ---- T1a/T1e: train triggers, concurrency, token --------------------------------------------


def test_train_has_no_schedule_and_runs_on_ship_now_with_an_optional_batches_list():
    on = TRAIN[True]  # YAML 1.1 reads `on` as True
    assert "schedule" not in on and set(on) == {"workflow_dispatch"}  # D576: no timers
    assert "cron:" not in TRAIN_TEXT and "schedule:" not in TRAIN_TEXT
    inputs = on["workflow_dispatch"]["inputs"]
    assert inputs["ship_now"]["type"] == "boolean" and inputs["ship_now"]["default"] is False
    assert inputs["batches"]["type"] == "string" and inputs["batches"]["default"] == ""


def test_one_train_at_a_time_never_cancelled():
    assert TRAIN["concurrency"] == {"group": "fasttrack-train", "cancel-in-progress": False}


def test_the_default_token_is_read_only_and_the_train_secret_is_checked_first():
    assert TRAIN["permissions"] == {
        "contents": "read",
        "actions": "read",
        "pull-requests": "read",
        "issues": "read",
    }
    first = TRAIN["jobs"]["plan"]["steps"][0]
    assert first["env"]["TRAIN_TOKEN"] == "${{ secrets.FASTTRACK_TRAIN_TOKEN }}"
    assert '[ -z "${TRAIN_TOKEN}" ]' in first["run"] and "exit 1" in first["run"]
    assert "::error::secret FASTTRACK_TRAIN_TOKEN is not set" in first["run"]


def test_the_train_runs_only_from_the_deploy_branch_and_has_no_trampoline():
    assert TRAIN["jobs"]["plan"]["if"] == "github.ref == 'refs/heads/fasttrack/optimize-product'"
    assert "trampoline" not in TRAIN["jobs"]
    env = TRAIN["jobs"]["plan"]["steps"][2]["env"]
    assert env["SHIP_NOW"] == "${{ inputs.ship_now }}"  # no schedule term any more


def test_every_push_in_the_train_is_plain_and_one_tag_only():
    src = (REPO / "fasttrack" / "train.py").read_text()
    assert "--force" not in src and "+refs/heads" not in src
    # `--tags` appears only in the read-only ls-remote that refuses an existing tag name.
    assert src.count("--tags") == 1 and '"ls-remote", "--tags"' in src
    assert "--force" not in TRAIN_TEXT and "--tags" not in TRAIN_TEXT
    # train branch, deploy-branch fast-forward, one tag: three pushes, none forced
    assert src.count('git("push"') == 3
    assert 'f"{sha}:refs/heads/{DEPLOY_BRANCH}"' in src and 'f"refs/tags/{tag}"' in src


# ---- T1b/T1d: gate calls reuse fasttrack-gate.yml; bisect rounds ----------------------------


def test_the_full_gate_is_called_not_copied():
    calls = {k: j for k, j in TRAIN["jobs"].items() if "uses" in j}
    assert sorted(calls) == ["gate0", "gate1a", "gate1b", "gate2a", "gate2b", "gate3a", "gate3b"]
    assert {j["uses"] for j in calls.values()} == {"./.github/workflows/fasttrack-gate.yml"}
    assert calls["gate0"]["with"]["ref"] == "${{ needs.plan.outputs.sha }}"
    for k in (1, 2, 3):
        for h in "ab":
            job = calls[f"gate{k}{h}"]
            assert job["needs"] == f"round{k}"
            assert job["with"]["ref"] == f"${{{{ needs.round{k}.outputs.sha_{h} }}}}"
            assert job["name"].startswith("gate ")  # train.failed_jobs(prefix="gate")
    # No test command is duplicated in the train itself.
    assert "pytest" not in TRAIN_TEXT and "mypy" not in TRAIN_TEXT


def test_bisect_rounds_chain_and_stop_after_three():
    jobs = TRAIN["jobs"]
    assert "needs.gate0.result == 'failure'" in jobs["round1"]["if"]
    for k in (2, 3):
        assert jobs[f"round{k}"]["needs"] == [f"round{k - 1}", f"gate{k - 1}a", f"gate{k - 1}b"]
        assert f"needs.round{k - 1}.outputs.more == 'true'" in jobs[f"round{k}"]["if"]
        assert "!cancelled()" in jobs[f"round{k}"]["if"]
    assert "round4" not in jobs and train.MAX_EXTRA_ROUNDS == 3
    ship = jobs["ship"]
    want = ["plan", "gate0"] + [f"round{k}" for k in (1, 2, 3)]
    want += [f"gate{k}{h}" for k in (1, 2, 3) for h in "ab"]
    assert sorted(ship["needs"]) == sorted(want)
    assert "!cancelled()" in ship["if"]
    assert ship["steps"][-1]["env"]["NEEDS"] == "${{ toJSON(needs) }}"


def test_gate_workflow_checks_out_the_requested_ref_in_every_job():
    assert GATE[True]["workflow_call"]["inputs"]["ref"]["required"] is True
    assert GATE[True]["workflow_dispatch"]["inputs"]["pr"]["required"] is True
    assert (
        "inputs.ref" in GATE["env"]["GATE_REF"] and "refs/pull/{0}/merge" in GATE["env"]["GATE_REF"]
    )
    # TP-2: the gate adds the classifier job and the always-on guards and gitleaks jobs
    assert sorted(GATE["jobs"]) == sorted([*FIVE, "classify", "guards", "gitleaks", "gate"])
    for name, job in GATE["jobs"].items():
        co = next(s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/checkout@"))
        assert co["with"]["ref"] == "${{ env.GATE_REF }}", name
    assert (
        GATE[True]["workflow_call"]["outputs"]["tree"]["value"] == "${{ jobs.gate.outputs.tree }}"
    )


# ---- T2: the fast PR check ------------------------------------------------------------------


def test_pr_check_is_fast_and_carries_no_full_gate_job():
    assert PR[True]["pull_request"]["branches"] == ["fasttrack/**"]
    assert "secrets." not in PR_TEXT and PR["permissions"] == {"contents": "read"}
    assert sorted(PR["jobs"]) == ["changes", "fast", "frontend", "guards", "python"]
    for name, job in PR["jobs"].items():
        # no 8-shard full-gate matrices here; python splits its changed tests (b10 M285) and
        # guards splits the static guard list in 2
        assert "strategy" not in job or name in ("python", "guards")
    # The guards job is not a full-gate job: no Postgres service, and it runs only the guard list
    guards = PR["jobs"]["guards"]
    assert "services" not in guards
    assert guards["strategy"]["matrix"]["shard"] == [1, 2]
    guard_runs = "\n".join(s.get("run", "") for s in guards["steps"])
    assert "guard_list.py static" in guard_runs
    assert "pytest tests" not in guard_runs and "check.sh" not in guard_runs
    assert "fasttrack-gate-" not in PR_TEXT  # a PR run never makes a deploy-gate record
    assert "pytest tests/unit" not in PR_TEXT
    # No whole vitest suite here. The one exception is the Connector's core / platforms boundary
    # file: a tree-wide rule like the guard tests, one file, seconds (DEBT-gate-pr-check-mismatch).
    runs = [s.get("run", "") for job in PR["jobs"].values() for s in job["steps"]]
    assert [r for r in runs if "vitest" in r] == [
        "pnpm --filter @juli/connector exec vitest run test/core-boundary.test.ts"
    ]
    assert not [r for r in runs if "pnpm test" in r or r.rstrip().endswith(" test")]


def test_pr_check_runs_check_sh_against_the_pr_base_and_lints_only_what_changed():
    py = PR["jobs"]["python"]
    assert py["if"] == "needs.changes.outputs.python == 'true'"
    steps = {s.get("name"): s for s in py["steps"]}
    run_check = steps["Run check.sh on the PR's changes"]
    assert run_check["env"]["SINCE"] == "origin/${{ github.base_ref }}"
    assert '--since "${SINCE}" --shard "${SHARD}"' in run_check["run"]
    # b10 (M285): 3 shards of the PR's own selection; check.sh puts every file in exactly one shard
    assert py["strategy"] == {"fail-fast": False, "matrix": {"shard": [1, 2, 3]}}
    assert run_check["env"]["SHARD"] == "${{ matrix.shard }}/3"
    assert "-k " not in run_check["run"] and "--deselect" not in run_check["run"]
    assert "migration_heads.py heads" in steps["migration_heads.py heads"]["run"]
    mypy = steps["Mypy on the changed backend modules"]
    assert (
        mypy["if"] == "matrix.shard == 1 && needs.changes.outputs.backend_py == 'true'"
        and "HEAD^1 HEAD" in mypy["run"]
    )
    fe = PR["jobs"]["frontend"]
    assert "needs.changes.outputs.demo == 'true'" in fe["if"]
    fe_steps = {s.get("name"): s for s in fe["steps"]}
    assert (
        fe_steps["Demo — eslint, tsc --noEmit"]["run"] == "pnpm lint:demo && pnpm type-check:demo"
    )
    assert (
        fe_steps["Landing — eslint, tsc --noEmit"]["if"]
        == "needs.changes.outputs.landing == 'true'"
    )


def test_the_fast_verdict_records_only_a_green_run():
    fast = PR["jobs"]["fast"]
    assert fast["needs"] == ["changes", "python", "frontend", "guards"]
    assert fast["if"] == "${{ !cancelled() }}"
    verdict = fast["steps"][1]["run"]
    assert "success|skipped) ;;" in verdict and "exit 1" in verdict
    upload = fast["steps"][-1]
    assert upload["with"]["name"] == gate_status.FAST_PREFIX + "${{ env.TREE }}"


def test_the_label_is_removed_on_every_new_push_and_only_then():
    assert LABEL[True]["pull_request"]["types"] == ["synchronize", "labeled"]
    assert LABEL[True]["pull_request"]["branches"] == ["fasttrack/optimize-product"]
    assert LABEL["permissions"] == {"pull-requests": "write"}
    assert "secrets." not in LABEL_TEXT
    reset = LABEL["jobs"]["reset"]
    # `labeled` must never run the reset, or applying the label would delete it
    assert "github.event.action == 'synchronize'" in reset["if"]
    assert "train:ready" in reset["if"]
    run = reset["steps"][0]["run"]
    assert "-X DELETE" in run and "labels/train%3Aready" in run


DISPATCH = LABEL["jobs"]["dispatch"]


def test_the_label_dispatches_the_train_on_the_deploy_branch_with_ship_now():
    assert DISPATCH["permissions"] == {"actions": "write"}
    run = DISPATCH["steps"][0]["run"]
    assert "actions/workflows/fasttrack-train.yml/dispatches" in run
    assert '"ref":"fasttrack/optimize-product"' in run
    assert '"inputs":{"ship_now":"true"}' in run
    assert DISPATCH["steps"][0]["env"]["GITHUB_TOKEN"] == "${{ github.token }}"
    assert "batches" not in run  # plan takes ALL labelled PRs


def test_only_the_train_ready_label_by_the_owner_on_a_same_repo_pr_dispatches():
    cond = DISPATCH["if"]
    for part in (
        "github.event.action == 'labeled'",
        "github.event.label.name == 'train:ready'",
        "github.event.sender.login == github.repository_owner",
        "github.event.pull_request.head.repo.full_name == github.repository",
    ):
        assert part in cond


def test_the_label_job_is_outside_the_train_concurrency_group():
    # GitHub keeps one pending run per group: the label job must not queue behind a train
    assert "concurrency" not in LABEL and "concurrency" not in DISPATCH
    assert "fasttrack-train\n" not in LABEL_TEXT.split("jobs:")[1]
    assert TRAIN["concurrency"] == {"group": "fasttrack-train", "cancel-in-progress": False}


def test_the_plan_job_outlives_the_deploy_wait():
    assert TRAIN["jobs"]["plan"]["timeout-minutes"] >= 50


# ---- T1a: candidates and the label ---------------------------------------------------------


def _pr(
    n: int, *, label: bool = True, fork: bool = False, draft: bool = False, ref: str = ""
) -> dict:
    return {
        "number": n,
        "state": "open",
        "draft": draft,
        "base": {"ref": train.DEPLOY_BRANCH},
        "head": {
            "ref": ref or f"fasttrack/batch-{n}",
            "repo": {"full_name": "x/fork" if fork else "o/r"},
        },
        "labels": [{"name": train.LABEL}] if label else [{"name": "other"}],
    }


def test_candidates_are_labeled_same_repo_non_draft_prs_in_pr_number_order():
    prs = [_pr(9), _pr(3), _pr(5, label=False), _pr(4, fork=True), _pr(6, draft=True), _pr(7)]
    trusted = {9: True, 3: True, 7: False}
    cands, notes = train.select_candidates(
        prs, "o/r", [], lambda n: (trusted[n], "ok" if trusted[n] else "labeled by someone")
    )
    assert [p["number"] for p in cands] == [3, 9]
    assert notes == [
        "#4: from a fork, never in the train",
        "#6: draft",
        "#7: label not trusted (labeled by someone)",
    ]


def test_the_batches_input_picks_and_orders_candidates():
    prs = [_pr(3), _pr(9, ref="fasttrack/batch-1210-x"), _pr(12)]
    cands, notes = train.select_candidates(
        prs, "o/r", train.parse_batches("#12, fasttrack/batch-1210-x 44"), lambda n: (True, "")
    )
    assert [p["number"] for p in cands] == [12, 9]
    assert notes == [f"44: not an open train:ready PR into {train.DEPLOY_BRANCH}"]


def _ev(event: str, login: str, label: str = "train:ready") -> dict:
    return {"event": event, "label": {"name": label}, "actor": {"login": login}}


def test_only_the_latest_label_event_by_an_allowed_actor_counts():
    owner = {"OwnerX"}
    assert train.label_actor_ok([_ev("labeled", "ownerx")], owner) == (True, "labeled by ownerx")
    assert train.label_actor_ok([_ev("labeled", "mallory")], owner)[0] is False
    assert train.label_actor_ok(
        [_ev("labeled", "ownerx"), _ev("unlabeled", "github-actions[bot]")], owner
    ) == (
        False,
        "label was removed",
    )
    assert train.label_actor_ok([_ev("labeled", "ownerx", label="other")], owner) == (
        False,
        "no label event",
    )


def test_a_running_deploy_blocks_the_train():
    runs = [
        {"id": 1, "status": "completed"},
        {"id": 2, "status": "in_progress"},
        {"id": 3, "status": "queued"},
    ]
    assert train.deploy_busy(runs) == [2, 3]
    assert train.deploy_busy([{"id": 1, "status": "completed"}]) == []


class FakeApi:
    def __init__(self, labels: list[str] | None = None, prs: list[dict] | None = None):
        self.labels = list(labels or [])
        self.prs = prs or []
        self.calls: list[tuple[str, str, Any]] = []

    def __call__(self, method: str, path: str, body: Any = None):
        self.calls.append((method, path, body))
        if method == "GET" and path.endswith("/labels?per_page=100"):
            return [{"name": n} for n in self.labels]
        if method == "POST" and path.endswith("/labels"):
            self.labels += list(body["labels"])
            return []
        if method == "DELETE":
            self.labels.remove(train.LABEL)
            return None
        if method == "GET" and "/pulls?" in path:
            return self.prs
        if method == "GET" and "/pulls/" in path:
            return {"state": "closed", "base": {"ref": train.DEPLOY_BRANCH}}
        raise AssertionError(path)


def test_sync_label_adds_when_ready_and_removes_when_not():
    api = FakeApi()
    assert train.sync_label(api, "o/r", 7, []) == "label train:ready added to #7"
    assert api.labels == [train.LABEL]
    assert train.sync_label(api, "o/r", 7, []) == "label train:ready already on #7"
    assert train.sync_label(api, "o/r", 7, ["slice s2 has no recorded ready line"]) == (
        "label train:ready removed from #7"
    )
    assert api.labels == []
    assert ("DELETE", "/repos/o/r/issues/7/labels/train%3Aready", None) in api.calls


def test_the_batch_pr_is_found_by_head_branch_when_the_recorded_one_is_closed():
    api = FakeApi(prs=[{"number": 41}])
    assert train.find_batch_pr(api, "o/r", "fasttrack/batch-x", known=12) == 41
    q = next(p for m, p, _ in api.calls if "/pulls?" in p)
    assert "head=o%3Afasttrack%2Fbatch-x" in q and "base=fasttrack%2Foptimize-product" in q


# ---- T1d: bisect ----------------------------------------------------------------------------


def _simulate(cands: list[int], red) -> dict:
    """Run the train's job graph the way the workflow does; `red(set)` is the gate oracle."""

    def result(t: dict) -> str:
        return "failure" if red(set(t["prs"])) else "success"

    st0 = train.initial_state(cands, "sha0")
    needs: dict = {
        "plan": {"outputs": {"state": json.dumps(st0)}},
        "gate0": {"result": result(st0["tested"][0])},
    }
    prev, ra, rb = st0, needs["gate0"]["result"], ""
    run_next = ra == "failure"
    for k in (1, 2, 3):
        if not run_next:
            needs[f"round{k}"] = {"result": "skipped", "outputs": {}}
            needs[f"gate{k}a"] = needs[f"gate{k}b"] = {"result": "skipped"}
            continue
        st = train.plan_round(train.apply_results(prev, {"0": ra, "a": ra, "b": rb}), k)
        for t in st["tested"]:
            t["sha"] = f"sha{k}{t['id']}"
        by = {t["id"]: t for t in st["tested"]}
        ra = result(by["a"]) if "a" in by else "skipped"
        rb = result(by["b"]) if "b" in by else "skipped"
        more = bool(st["tested"]) and k < 3
        needs[f"round{k}"] = {
            "result": "success",
            "outputs": {"state": json.dumps(st), "more": str(more).lower()},
        }
        needs[f"gate{k}a"], needs[f"gate{k}b"] = {"result": ra}, {"result": rb}
        prev, run_next = st, more
    return train.final_state(needs)


def test_a_green_train_ships_everything_without_bisecting():
    fin = _simulate([1, 2, 3, 4], lambda s: False)
    assert (fin["good"], fin["good_sha"], fin["culprits"], fin["deferred"]) == (
        [1, 2, 3, 4],
        "sha0",
        [],
        [],
    )


@pytest.mark.parametrize("bad", [1, 2, 3, 4])
def test_one_culprit_among_four_is_found_and_the_rest_ships(bad):
    fin = _simulate([1, 2, 3, 4], lambda s: bad in s)
    assert fin["culprits"] == [bad]
    assert fin["good"] == [n for n in [1, 2, 3, 4] if n != bad] and fin["deferred"] == []


def test_one_culprit_among_eight_needs_all_three_rounds():
    fin = _simulate(list(range(1, 9)), lambda s: 6 in s)
    assert fin["culprits"] == [6] and fin["good"] == [1, 2, 3, 4, 5, 7, 8]
    assert fin["good_sha"].startswith("sha3")


def test_a_single_red_candidate_is_its_own_culprit():
    fin = _simulate([5], lambda s: True)
    assert (fin["good"], fin["culprits"], fin["deferred"]) == ([], [5], [])


def test_two_red_halves_bisect_the_first_and_defer_the_second():
    # Both halves red: round 2 bisects the first half only; the second half keeps its label
    # and waits for the next train (no blame without a single-PR red result).
    fin = _simulate([1, 2, 3, 4], lambda s: bool(s & {1, 4}))
    assert (fin["good"], fin["culprits"], fin["deferred"]) == ([2], [1], [3, 4])


def test_an_interaction_between_two_prs_blames_the_later_one():
    fin = _simulate([1, 2, 3, 4], lambda s: {1, 3} <= s)
    assert fin["good"] == [1, 2, 4] and fin["culprits"] == [3]


def test_whatever_three_rounds_cannot_separate_waits_for_the_next_train():
    cands = list(range(1, 17))
    fin = _simulate(cands, lambda s: 16 in s)
    assert fin["culprits"] == [] and fin["deferred"] == [15, 16]
    assert fin["good"] == list(range(1, 15))


def test_a_cancelled_gate_stops_the_bisect_and_defers_the_suspects():
    st = train.initial_state([1, 2], "s")
    st = train.plan_round(train.apply_results(st, {"0": "failure"}), 1)
    for t in st["tested"]:
        t["sha"] = "x"
    fin = train.finish(train.apply_results(st, {"a": "cancelled", "b": "success"}))
    assert (fin["good"], fin["deferred"], fin["culprits"]) == ([], [1, 2], [])


def test_a_subset_that_no_longer_merges_counts_as_red():
    st = train.initial_state([1, 2], "s")
    st = train.plan_round(train.apply_results(st, {"0": "failure"}), 1)
    st["tested"][1]["sha"] = "built"  # set a (sha None) did not merge cleanly
    fin = train.finish(train.apply_results(st, {"a": "skipped", "b": "success"}))
    assert (fin["good"], fin["culprits"]) == ([2], [1])


def test_halves_keep_ledger_order():
    assert train.split_halves([5, 2, 9]) == ([5, 2], [9])
    st = train.plan_round({**train.initial_state([5, 2, 9, 1], "s"), "tested": []}, 1)
    assert [t["prs"] for t in st["tested"]] == [[5, 2], [9, 1]]


def test_the_tag_name_matches_tag_deploy_sh():
    script = (REPO / "fasttrack" / "bin" / "tag-deploy.sh").read_text()
    assert 'TAG="fasttrack-deploy-$(date -u +%Y%m%dT%H%MZ)"' in script
    assert train.TAG_FORMAT == "fasttrack-deploy-%Y%m%dT%H%MZ"
    when = dt.datetime(2026, 12, 8, 9, 5, tzinfo=dt.UTC)
    assert train.tag_name(when) == "fasttrack-deploy-20261208T0905Z"
    deploy = (WF / "fasttrack-deploy.yml").read_text()
    assert '"fasttrack-deploy-*"' in deploy


def test_culprit_comments_name_jobs_only():
    jobs = [
        {"name": "gate r0 / Backend unit suite (no database, shard 3/8)", "conclusion": "failure"},
        {"name": "gate r0 / Static analysis (mypy + bandit)", "conclusion": "success"},
        {"name": "plan", "conclusion": "failure"},
    ]
    assert train.failed_jobs(jobs, "gate") == [
        "gate r0 / Backend unit suite (no database, shard 3/8)"
    ]


def test_build_train_merges_in_order_and_skips_a_conflict(tmp_path, monkeypatch):
    def g(*a: str) -> str:
        return subprocess.run(
            ["git", *a], cwd=tmp_path, check=True, capture_output=True, text=True
        ).stdout.strip()

    g("init", "-q", "-b", "base")
    g("config", "user.email", "t@example.com")
    g("config", "user.name", "t")
    (tmp_path / "f.txt").write_text("a\n")
    g("add", "-A")
    g("commit", "-qm", "base")
    base = g("rev-parse", "HEAD")
    for n, (fname, text) in {
        1: ("one.txt", "1\n"),
        2: ("f.txt", "two\n"),
        3: ("f.txt", "three\n"),
    }.items():
        g("checkout", "-q", "-b", f"pr{n}", base)
        (tmp_path / fname).write_text(text)
        g("add", "-A")
        g("commit", "-qm", f"pr {n}")
        g("update-ref", f"refs/pull/{n}/head", "HEAD")
    g("remote", "add", "origin", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    prs = [{"number": n, "head": {"ref": f"fasttrack/b{n}"}} for n in (1, 2, 3)]
    sha, merged, skipped = train.build_train(base, prs, "fasttrack/train-x", "o/r", push=False)
    assert (merged, skipped) == ([1, 2], [3])
    log = g("log", "--format=%s", f"{base}..{sha}")
    assert log.splitlines()[0] == "Merge pull request #2 from o/fasttrack/b2 (deploy train)"
    assert g("status", "--porcelain") == ""


# ---- T2: gate_status sources ------------------------------------------------------------------


def _art(run_id: int) -> dict:
    return {
        "expired": False,
        "workflow_run": {"id": run_id, "repository_id": 1, "head_repository_id": 1},
    }


CALLS: list[str] = []


def _get(artifacts: dict[str, list[dict]], runs: dict[int, dict]):
    CALLS.clear()

    def get(path: str):
        CALLS.append(path)
        if "/actions/artifacts?" in path:
            name = path.split("name=", 1)[1].split("&", 1)[0]
            return {"artifacts": artifacts.get(name, [])}
        return runs[int(path.rsplit("/", 1)[1])]

    return get


def _run(run_id: int, path: str, event: str, conclusion: str | None, branch: str) -> dict:
    return {
        "id": run_id,
        "path": path,
        "event": event,
        "conclusion": conclusion,
        "head_branch": branch,
        "pull_requests": [],
        "html_url": "https://example.invalid/r",
        "updated_at": "2026-12-08T00:00:00Z",
    }


TREE = "t" * 40
FULL = gate_status.ARTIFACT_PREFIX + TREE
FAST = gate_status.FAST_PREFIX + TREE
DEPLOY = gate_status.DEPLOY_BRANCH


@pytest.mark.parametrize("conclusion", ["success", "failure", None])
def test_a_train_record_is_valid_whatever_the_train_run_concluded(conclusion):
    # A train that bisected concludes failure while the set it shipped passed; the deploy reads
    # the gate while the train is still finishing (conclusion None).
    get = _get(
        {FULL: [_art(5)]},
        {5: _run(5, gate_status.TRAIN_WORKFLOW, "workflow_dispatch", conclusion, DEPLOY)},
    )
    ok, detail = gate_status.ci_gate(TREE, get, "o/r")
    assert ok and "(train) run 5" in detail
    assert gate_status.deploy_gate_mode(TREE, get, "o/r")[0] == "valid"


def test_a_scheduled_train_run_counts_too():
    get = _get(
        {FULL: [_art(5)]}, {5: _run(5, gate_status.TRAIN_WORKFLOW, "schedule", "success", DEPLOY)}
    )
    assert gate_status.ci_gate(TREE, get, "o/r")[0] is True


def test_a_train_or_gate_run_from_another_branch_never_counts():
    for path, event in (
        (gate_status.TRAIN_WORKFLOW, "workflow_dispatch"),
        (gate_status.GATE_WORKFLOW, "workflow_dispatch"),
    ):
        get = _get({FULL: [_art(5)]}, {5: _run(5, path, event, "success", "fasttrack/batch-evil")})
        ok, detail = gate_status.ci_gate(TREE, get, "o/r")
        assert not ok and "is not a gate source" in detail


def test_a_dispatched_full_gate_needs_success():
    good = _get(
        {FULL: [_art(5)]},
        {5: _run(5, gate_status.GATE_WORKFLOW, "workflow_dispatch", "success", DEPLOY)},
    )
    bad = _get(
        {FULL: [_art(5)]},
        {5: _run(5, gate_status.GATE_WORKFLOW, "workflow_dispatch", "failure", DEPLOY)},
    )
    assert gate_status.ci_gate(TREE, good, "o/r")[1].startswith("PASS (dispatch)")
    assert gate_status.ci_gate(TREE, bad, "o/r") == (False, "NOT valid — run 5 concluded failure")


def test_an_old_full_pr_run_still_counts_during_the_transition():
    get = _get(
        {FULL: [_art(5)]},
        {5: _run(5, gate_status.PR_WORKFLOW, "pull_request", "success", "fasttrack/b")},
    )
    assert gate_status.ci_gate(TREE, get, "o/r")[1].startswith("PASS (pr)")


def test_a_fast_check_is_never_a_deploy_gate():
    runs = {5: _run(5, gate_status.PR_WORKFLOW, "pull_request", "success", "fasttrack/b")}
    get = _get({FAST: [_art(5)]}, runs)
    assert gate_status.ci_gate(TREE, get, "o/r")[0] is False
    assert gate_status.deploy_gate_mode(TREE, get, "o/r")[0] == "none"
    assert gate_status.fast_gate(TREE, get, "o/r")[1].startswith("PASS (fast) run 5")
    assert CALLS[0].endswith(f"name={FULL}&per_page=20")
    assert sum(c.endswith(f"name={FAST}&per_page=20") for c in CALLS) == 1


def test_a_red_or_foreign_fast_check_does_not_count():
    red = _get(
        {FAST: [_art(5)]}, {5: _run(5, gate_status.PR_WORKFLOW, "pull_request", "failure", "b")}
    )
    other = _get(
        {FAST: [_art(5)]},
        {5: _run(5, gate_status.GATE_WORKFLOW, "workflow_dispatch", "success", DEPLOY)},
    )
    assert gate_status.fast_gate(TREE, red, "o/r")[0] is False
    assert gate_status.fast_gate(TREE, other, "o/r")[0] is False
    assert gate_status.fast_gate(TREE, _get({}, {}), "o/r") == (
        False,
        "MISSING — no passing fast PR check for this tree",
    )


# ---- T2: state.py ready accepts the fast check; the label never leaves a foreign clone --------


def _pr_get(artifacts: dict[str, list[dict]], runs: dict[int, dict]):
    inner = _get(artifacts, runs)

    def get(path: str):
        if path.endswith("/pulls/7"):
            return {"merge_commit_sha": "m" * 40}
        if "/git/commits/" in path:
            return {"tree": {"sha": TREE}}
        return inner(path)

    return get


def test_ready_accepts_a_green_fast_check(tmp_path, monkeypatch):
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(tmp_path / "state"))
    fast_run = {5: _run(5, gate_status.PR_WORKFLOW, "pull_request", "success", "fasttrack/b")}
    problem, merge = state.ready_gate_problem(None, _pr_get({FAST: [_art(5)]}, fast_run), 7)
    assert (problem, merge) == (None, "m" * 40)


def test_ready_without_fast_check_or_full_gate_says_both(tmp_path, monkeypatch):
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(tmp_path / "state"))
    problem, _ = state.ready_gate_problem(None, _pr_get({}, {}), 7)
    assert problem is not None
    assert "MISSING — no passing train / full-gate run" in problem
    assert "fast PR check: MISSING — no passing fast PR check" in problem


def test_ready_still_accepts_a_full_gate_record(tmp_path, monkeypatch):
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(tmp_path / "state"))
    runs = {5: _run(5, gate_status.TRAIN_WORKFLOW, "workflow_dispatch", "success", DEPLOY)}
    assert state.ready_gate_problem(None, _pr_get({FULL: [_art(5)]}, runs), 7) == (None, "m" * 40)


def test_ready_gate_check_says_which_gate_passed(tmp_path, monkeypatch):
    """GAP-ready-says-gate-valid: only a full-gate record is "full" (the word VALID)."""
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(tmp_path / "state"))
    fast_run = {5: _run(5, gate_status.PR_WORKFLOW, "pull_request", "success", "fasttrack/b")}
    assert state.ready_gate_check(None, _pr_get({FAST: [_art(5)]}, fast_run), 7) == (
        None,
        "m" * 40,
        "fast",
    )
    full_run = {5: _run(5, gate_status.TRAIN_WORKFLOW, "workflow_dispatch", "success", DEPLOY)}
    assert state.ready_gate_check(None, _pr_get({FULL: [_art(5)]}, full_run), 7) == (
        None,
        "m" * 40,
        "full",
    )
    problem, _, kind = state.ready_gate_check(None, _pr_get({}, {}), 7)
    assert problem and kind == ""


def test_the_label_sync_never_touches_github_from_another_clone(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path / "r")], check=True)
    monkeypatch.chdir(tmp_path / "r")
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(state, "github_token", lambda: pytest.fail("no GitHub call expected"))
    assert state.origin_is_repo() is False
    assert (
        state.sync_train_label("fasttrack/batch-x")
        == f"train label: skipped (origin is not {state.REPO})"
    )
    monkeypatch.setenv("JULI_TRAIN_LABEL", "0")
    assert (
        state.sync_train_label("fasttrack/batch-x") == "train label: skipped (JULI_TRAIN_LABEL=0)"
    )


def test_origin_must_be_exactly_the_repo(tmp_path, monkeypatch):
    r = tmp_path / "r"
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    monkeypatch.chdir(r)
    for url, want in (
        (f"https://github.com/{state.REPO}.git", True),
        (f"git@github.com:{state.REPO}.git", True),
        (f"https://github.com/evil{state.REPO}.git", False),
    ):
        subprocess.run(["git", "remote", "remove", "origin"], capture_output=True)
        subprocess.run(["git", "remote", "add", "origin", url], check=True)
        assert state.origin_is_repo() is want, url


def test_the_label_follows_the_autotag_conditions(tmp_path, monkeypatch):
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(state, "origin_is_repo", lambda: True)
    monkeypatch.setattr(state, "github_token", lambda: "tok")
    api = FakeApi(prs=[{"number": 41}])

    class FakeTrain:
        curl_api = staticmethod(lambda tok: api)
        find_batch_pr = staticmethod(train.find_batch_pr)
        sync_label = staticmethod(train.sync_label)

    monkeypatch.setattr(state, "_load_train", lambda: FakeTrain)
    b = "fasttrack/batch-x"
    with state.locked_state() as st:
        st["slices"][f"{b}/s1"] = {"state": "ready"}
    msg = state.sync_train_label(b)  # not approved for auto-tag: no label
    assert msg.startswith("train label: no label (") and api.labels == []
    with state.locked_state() as st:
        st["facts"][f"autotag:{b}"] = {"value": "approved", "decision": 1}
    assert state.sync_train_label(b) == "train label: label train:ready added to #41"
    assert api.labels == [train.LABEL]


# ---- D575/D576 A7: a train dispatched while a deploy runs waits for it ----------------------


class _Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def now(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


def _runs_api(statuses: list[str]):
    seq = iter(statuses)
    last = {"v": statuses[-1]}

    def read(method, path, body=None):
        if "/runs" in path:
            st = next(seq, last["v"])
            return {"workflow_runs": [{"id": 7, "status": st}]}
        return []

    return read


def test_wait_for_deploy_proceeds_when_the_deploy_completes():
    clock = _Clock()
    read = _runs_api(["in_progress", "in_progress", "completed"])
    busy = train.wait_for_deploy(
        read, "o/r", poll_s=30, bound_s=2400, sleep=clock.sleep, clock=clock.now
    )
    assert busy == [] and clock.t == 60


def test_wait_for_deploy_gives_up_at_the_bound_and_names_the_run():
    clock = _Clock()
    read = _runs_api(["in_progress"])
    busy = train.wait_for_deploy(
        read, "o/r", poll_s=30, bound_s=90, sleep=clock.sleep, clock=clock.now
    )
    assert busy == [7] and clock.t >= 90


def _plan_args(ship_now: str, bound: float = 0.0):
    return train.argparse.Namespace(
        ship_now=ship_now,
        batches="",
        stamp="",
        github_output=None,
        wait_poll_s=0.0,
        wait_bound_s=bound,
    )


def test_plan_ship_now_fails_with_an_error_naming_the_run_when_the_wait_times_out(
    monkeypatch, capsys
):
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setattr(train, "_env_api", lambda var: _runs_api(["queued"]))
    assert train.cmd_plan(_plan_args("true")) == 1
    out = capsys.readouterr().out
    assert "::error::" in out and "7" in out


def test_plan_ship_now_waits_then_proceeds_to_the_candidates(monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setattr(train, "_env_api", lambda var: _runs_api(["queued", "queued", "completed"]))
    assert train.cmd_plan(_plan_args("true", bound=60.0)) == 0
    out = capsys.readouterr().out
    assert "waiting for deploy run" in out and "candidates: none" in out


def test_plan_dry_run_still_refuses_and_lists_without_waiting(monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setattr(train, "_env_api", lambda var: _runs_api(["in_progress"]))
    assert train.cmd_plan(_plan_args("false", bound=60.0)) == 0
    out = capsys.readouterr().out
    assert "REFUSED" in out and "waiting" not in out


# ---- D641: PR notices are best effort; generated-only conflicts are regenerated -------------


def _refusing_write_api(method: str, path: str, body: Any = None):
    """TRAIN_TOKEN without issues write: every PR comment and label call is a 403."""
    raise RuntimeError(f"{method} {path}: curl: (22) The requested URL returned error: 403")


def _git_stub(calls: list[tuple[str, ...]], base: str = "base0"):
    def git(*args: str, check: bool = True):
        calls.append(args)
        stdout = base if args[:1] == ("rev-parse",) else ""
        return subprocess.CompletedProcess(["git", *args], 0, stdout, "")

    return git


def test_a_refused_comment_is_a_warning_not_the_end_of_the_run(capsys):
    assert train.comment(_refusing_write_api, "o/r", 2479, "hi") is False
    out = capsys.readouterr().out
    assert "::warning::could not comment on #2479" in out and "403" in out


def test_notify_pr_survives_a_refused_comment_and_a_refused_label_removal(capsys):
    assert train.notify_pr(_refusing_write_api, "o/r", 7, "hi", unlabel=True) is False
    out = capsys.readouterr().out
    assert "could not comment on #7" in out and f"could not remove {train.LABEL} from #7" in out


def test_notify_pr_posts_and_unlabels_when_the_token_allows_it():
    api = FakeApi(labels=[train.LABEL])
    posted: list[str] = []

    def write(method: str, path: str, body: Any = None):
        if method == "POST" and path.endswith("/comments"):
            posted.append(body["body"])
            return {}
        return api(method, path, body)

    assert train.notify_pr(write, "o/r", 7, "hi", unlabel=True) is True
    assert posted == ["hi"] and api.labels == []


def test_plan_still_outputs_the_green_set_when_the_conflict_notice_is_refused(
    monkeypatch, capsys, tmp_path
):
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    def read(method: str, path: str, body: Any = None):
        return {"workflow_runs": []} if "/actions/workflows/" in path else []

    monkeypatch.setattr(
        train, "_env_api", lambda var: read if var == "GITHUB_TOKEN" else _refusing_write_api
    )
    cands = [{"number": n, "head": {"ref": f"fasttrack/b{n}"}} for n in (2477, 2479)]
    monkeypatch.setattr(train, "select_candidates", lambda *a, **k: (cands, []))
    monkeypatch.setattr(train, "git", _git_stub([]))
    monkeypatch.setattr(train, "build_train", lambda *a, **k: ("sha1", [2477], [2479]))
    out_file = tmp_path / "out"
    args = _plan_args("true")
    args.github_output = str(out_file)
    assert train.cmd_plan(args) == 0
    lines = out_file.read_text().splitlines()
    assert "go=true" in lines and "sha=sha1" in lines
    assert "could not notify (token scope?): #2479" in capsys.readouterr().out


def test_ship_still_ships_the_good_set_when_the_culprit_notice_is_refused(monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    def read(method: str, path: str, body: Any = None):
        return {"workflow_runs": [], "jobs": []}

    monkeypatch.setattr(
        train, "_env_api", lambda var: read if var == "GITHUB_TOKEN" else _refusing_write_api
    )
    st = {"good": [2477], "good_sha": "sha1", "culprits": [2476], "deferred": [2472]}
    st.update(base="base0", stamp="s")
    monkeypatch.setattr(train, "final_state", lambda needs: st)
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(train, "git", _git_stub(calls))
    args = train.argparse.Namespace(needs="{}", dry_run=False)
    assert train.cmd_ship(args) == 0
    assert ("push", "origin", f"sha1:refs/heads/{train.DEPLOY_BRANCH}") in calls
    assert "could not notify (token scope?): #2476 #2472" in capsys.readouterr().out


def _conflict_repo(tmp_path, monkeypatch, pr_files: dict[int, dict[str, str]]):
    def g(*a: str) -> str:
        return subprocess.run(
            ["git", *a], cwd=tmp_path, check=True, capture_output=True, text=True
        ).stdout.strip()

    g("init", "-q", "-b", "base")
    g("config", "user.email", "t@example.com")
    g("config", "user.name", "t")
    gen = tmp_path / train.GENERATED_PREFIX
    gen.mkdir(parents=True)
    (gen / "index.html").write_text("base\n")
    (tmp_path / "f.txt").write_text("a\n")
    g("add", "-A")
    g("commit", "-qm", "base")
    base = g("rev-parse", "HEAD")
    for n, files in pr_files.items():
        g("checkout", "-q", "-b", f"pr{n}", base)
        for rel, text in files.items():
            (tmp_path / rel).write_text(text)
        g("add", "-A")
        g("commit", "-qm", f"pr {n}")
        g("update-ref", f"refs/pull/{n}/head", "HEAD")
    g("remote", "add", "origin", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    return g, base


def _regen_writes(tmp_path, text: str = "regenerated\n"):
    def regenerate() -> bool:
        (tmp_path / train.GENERATED_PREFIX / "index.html").write_text(text)
        return True

    return regenerate


def test_build_train_regenerates_a_conflict_only_in_the_generated_files(tmp_path, monkeypatch):
    idx = f"{train.GENERATED_PREFIX}index.html"
    g, base = _conflict_repo(
        tmp_path, monkeypatch, {1: {idx: "one\n", "one.txt": "1\n"}, 2: {idx: "two\n"}}
    )
    prs = [{"number": n, "head": {"ref": f"fasttrack/b{n}"}} for n in (1, 2)]
    sha, merged, skipped = train.build_train(
        base, prs, "x", "o/r", push=False, regenerate=_regen_writes(tmp_path)
    )
    assert (merged, skipped) == ([1, 2], [])
    assert g("show", f"{sha}:{idx}") == "regenerated"
    assert g("log", "-1", "--format=%s", sha) == (
        "Merge pull request #2 from o/fasttrack/b2 (deploy train)"
    )
    assert g("status", "--porcelain") == ""


def test_build_train_still_skips_when_a_source_file_conflicts_too(tmp_path, monkeypatch):
    idx = f"{train.GENERATED_PREFIX}index.html"
    g, base = _conflict_repo(
        tmp_path,
        monkeypatch,
        {1: {idx: "one\n", "f.txt": "one\n"}, 2: {idx: "two\n", "f.txt": "two\n"}},
    )
    prs = [{"number": n, "head": {"ref": f"fasttrack/b{n}"}} for n in (1, 2)]
    sha, merged, skipped = train.build_train(
        base, prs, "x", "o/r", push=False, regenerate=_regen_writes(tmp_path)
    )
    assert (merged, skipped) == ([1], [2])
    assert g("show", f"{sha}:{idx}") == "one"
    assert g("status", "--porcelain") == ""


def test_build_train_skips_when_the_generator_fails(tmp_path, monkeypatch):
    idx = f"{train.GENERATED_PREFIX}index.html"
    g, base = _conflict_repo(tmp_path, monkeypatch, {1: {idx: "one\n"}, 2: {idx: "two\n"}})
    prs = [{"number": n, "head": {"ref": f"fasttrack/b{n}"}} for n in (1, 2)]
    sha, merged, skipped = train.build_train(
        base, prs, "x", "o/r", push=False, regenerate=lambda: False
    )
    assert (merged, skipped) == ([1], [2])
    assert g("status", "--porcelain") == ""


# ---- TP-1c: a red train with nothing green still tells every PR and ends cleanly -----------


def _nothing_green_ship(monkeypatch, write_api):
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    def read(method: str, path: str, body: Any = None):
        return {"workflow_runs": [], "jobs": []}

    monkeypatch.setattr(train, "_env_api", lambda var: read if var == "GITHUB_TOKEN" else write_api)
    st = {"good": [], "good_sha": "", "culprits": [2515], "deferred": [2516]}
    st.update(base="base0", stamp="s")
    monkeypatch.setattr(train, "final_state", lambda needs: st)
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(train, "git", _git_stub(calls))
    return calls, train.argparse.Namespace(needs="{}", dry_run=False)


def test_nothing_green_comments_every_pr_exits_zero_and_never_tags(monkeypatch, capsys):
    posted: list[tuple[str, str]] = []

    def write(method: str, path: str, body: Any = None):
        posted.append((method, path))
        return [{"name": train.LABEL}] if method == "GET" else {}

    calls, args = _nothing_green_ship(monkeypatch, write)
    assert train.cmd_ship(args) == 0
    assert ("POST", "/repos/o/r/issues/2515/comments") in posted
    assert ("POST", "/repos/o/r/issues/2516/comments") in posted
    assert any(m == "DELETE" and "/issues/2515/labels/" in p for m, p in posted)
    assert not any(c[:1] in (("push",), ("tag",)) for c in calls)
    assert "nothing green to ship; told #2515 #2516" in capsys.readouterr().out


def test_nothing_green_with_a_refused_comment_fails_naming_the_pr(monkeypatch, capsys):
    calls, args = _nothing_green_ship(monkeypatch, _refusing_write_api)
    assert train.cmd_ship(args) == 1
    assert not any(c[:1] in (("push",), ("tag",)) for c in calls)
    assert "could not notify (token scope?): #2515 #2516" in capsys.readouterr().out
