"""D778 (TP-3b): `state.py ready` needs only the fast PR check; every tag path still needs a full
gate on the exact tree. Fake GitHub clients; no network."""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


gate_status = _load("d778_gate_status", REPO / "fasttrack" / "gate_status.py")
state = _load("d778_state", REPO / "fasttrack" / "state.py")
train = _load("d778_train", REPO / "fasttrack" / "train.py")

TREE = "t" * 40
MERGE = "m" * 40
FULL = gate_status.ARTIFACT_PREFIX + TREE
FAST = gate_status.FAST_PREFIX + TREE
DEPLOY = gate_status.DEPLOY_BRANCH


def _run(run_id: int, path: str, event: str, branch: str) -> dict:
    return {
        "id": run_id, "path": path, "event": event, "conclusion": "success",
        "head_branch": branch, "pull_requests": [], "html_url": "https://example.invalid/r",
        "updated_at": "2026-12-28T00:00:00Z",
    }  # fmt: skip


FAST_RUN = _run(5, gate_status.PR_WORKFLOW, "pull_request", "fasttrack/b")
FULL_RUN = _run(6, gate_status.TRAIN_WORKFLOW, "workflow_dispatch", DEPLOY)


def _get(artifacts: dict[str, int]):
    """Fake GitHub: `artifacts` maps an artifact name to the run id that uploaded it."""
    runs = {5: FAST_RUN, 6: FULL_RUN}

    def get(path: str):
        if path.endswith("/pulls/7"):
            return {"merge_commit_sha": MERGE}
        if "/git/commits/" in path:
            return {"tree": {"sha": TREE}}
        if "/actions/artifacts?" in path:
            name = path.split("name=", 1)[1].split("&", 1)[0]
            rid = artifacts.get(name)
            art = {
                "expired": False,
                "workflow_run": {"id": rid, "repository_id": 1, "head_repository_id": 1},
            }
            return {"artifacts": [art] if rid else []}
        return runs[int(path.rsplit("/", 1)[1])]

    return get


@pytest.fixture(autouse=True)
def _empty_local_state(tmp_path, monkeypatch):
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(tmp_path))


def test_ready_accepts_a_fast_check_with_no_full_gate():
    problem, merge, kind = state.ready_gate_check(None, _get({FAST: 5}), 7)
    assert (problem, merge, kind) == (None, MERGE, "fast")


def test_ready_accepts_a_full_gate_with_no_fast_check():
    problem, merge, kind = state.ready_gate_check(None, _get({FULL: 6}), 7)
    assert (problem, merge, kind) == (None, MERGE, "full")


def test_ready_refuses_with_neither_and_names_the_command():
    problem, _, kind = state.ready_gate_check(None, _get({}), 7)
    assert kind == "" and problem
    assert "fasttrack-pr.yml" in problem and "wait" in problem
    assert "fasttrack-gate.yml" not in problem.split("fast PR check")[-1]
    assert "no per-PR full gate" in problem


# ---- the tag path never accepts a fast check ----------------------------------------------------


def test_the_tag_path_refuses_a_tree_with_only_a_fast_check():
    get = _get({FAST: 5})
    assert gate_status.ci_gate(TREE, get, "o/r")[0] is False
    assert gate_status.deploy_gate_mode(TREE, get, "o/r")[0] == "none"


def test_gate_status_default_mode_exits_1_for_a_fast_only_tree(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(gate_status, "resolve_tree", lambda ref, pr=None, run=None: TREE)
    monkeypatch.setattr(gate_status, "_github_get", lambda: _get({FAST: 5}))
    rc = gate_status.main([MERGE, "--state-dir", str(tmp_path)])
    assert rc == 1
    assert "NOT valid for tag" in capsys.readouterr().out


def test_gate_status_default_mode_passes_a_full_gate_tree(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(gate_status, "resolve_tree", lambda ref, pr=None, run=None: TREE)
    monkeypatch.setattr(gate_status, "_github_get", lambda: _get({FULL: 6}))
    # TP-2: the record is now read; a full-gate record has every job (always-on and lanes) green
    jobs = (*gate_status.ALWAYS_JOBS, *gate_status.LANE_JOBS)
    record = {"lanes": {j: {"result": "success"} for j in jobs}}
    monkeypatch.setattr(gate_status, "_github_record_reader", lambda repo: lambda art: record)
    assert gate_status.main([MERGE, "--state-dir", str(tmp_path)]) == 0
    assert "VALID for tag" in capsys.readouterr().out


def test_tag_deploy_and_the_deploy_workflow_gate_on_the_full_record_only():
    script = (REPO / "fasttrack" / "bin" / "tag-deploy.sh").read_text()
    assert 'gate_status.py "${SHA}" ||' in script
    assert "fast_gate" not in script and "--fast" not in script
    deploy = (REPO / ".github" / "workflows" / "fasttrack-deploy.yml").read_text()
    assert "gate_status.py" in deploy and "fast_gate" not in deploy
    src = (REPO / "fasttrack" / "gate_status.py").read_text()
    body = src.split("def deploy_gate_mode", 1)[1].split("\ndef ", 1)[0]
    assert "fast_gate" not in body and "ci_gate" in body


# ---- the train: gate0 on the exact merged sha ---------------------------------------------------


def _plan_state(sha: str) -> str:
    return json.dumps(train.initial_state([1], sha))


def test_train_ships_nothing_when_gate0_is_not_success():
    wf = (REPO / ".github" / "workflows" / "fasttrack-train.yml").read_text()
    # gate0 gates the very sha the plan built, with the full gate workflow (never the fast check)
    gate0 = wf.split("  gate0:", 1)[1].split("\n  round1:", 1)[0]
    assert "uses: ./.github/workflows/fasttrack-gate.yml" in gate0
    assert "ref: ${{ needs.plan.outputs.sha }}" in gate0
    assert "fasttrack-pr.yml" not in gate0
    ship = wf.split("\n  ship:", 1)[1]
    assert "needs.gate0.result" in ship or "toJSON(needs)" in ship


def test_train_tag_sha_is_the_sha_gate0_gated():
    plan_outputs = {"state": _plan_state("a" * 40)}
    ok = train.final_state({"plan": {"outputs": plan_outputs}, "gate0": {"result": "success"}})
    assert ok["good_sha"] == "a" * 40 and ok["good"] == [1]
    for result in ("failure", "skipped", "cancelled", ""):
        red = train.final_state({"plan": {"outputs": plan_outputs}, "gate0": {"result": result}})
        assert red["good"] == [] and not red.get("good_sha")


def test_train_with_a_green_fast_check_but_red_gate0_never_has_a_tag_sha():
    # the fast check is not an input of the ship decision at all
    src = (REPO / "fasttrack" / "train.py").read_text()
    ship = src.split("def cmd_ship", 1)[1].split("\ndef ", 1)[0]
    assert "fast_gate" not in ship and "fasttrack-fast" not in ship


# ---- same-tree dispatch check -------------------------------------------------------------------


def _dispatch(monkeypatch, *, valid: bool, runs: list[dict], status="in_progress"):
    monkeypatch.setattr(gate_status, "resolve_tree", lambda ref, pr=None, run=None: TREE)
    monkeypatch.setattr(gate_status, "ci_gate", lambda tree, get, repo: (valid, "artifact"))
    made = int(dt.datetime(2026, 12, 28, 10, tzinfo=dt.UTC).timestamp())

    def git(args):
        return subprocess.CompletedProcess(args, 0, f"{made}\n", "")

    def get(path):
        return {"workflow_runs": runs if f"status={status}" in path else []}

    return gate_status.dispatch_check(9, MERGE, get, "o/r", run=git)


def _wf_run(title: str, created: str) -> dict:
    return {"id": 7, "display_title": title, "created_at": created}


def test_dispatch_check_says_do_not_dispatch_when_the_tree_is_valid(monkeypatch):
    go, why = _dispatch(monkeypatch, valid=True, runs=[])
    assert go is False and "already VALID" in why


def test_dispatch_check_says_do_not_dispatch_when_a_gate_is_running(monkeypatch):
    runs = [_wf_run("Full gate PR 9 x", "2026-12-28T11:00:00Z")]
    go, why = _dispatch(monkeypatch, valid=False, runs=runs)
    assert go is False and "started after this merge commit" in why


def test_dispatch_check_says_dispatch_for_a_new_tree(monkeypatch):
    go, why = _dispatch(monkeypatch, valid=False, runs=[])
    assert go is True and "no VALID record" in why


def test_dispatch_check_ignores_a_run_that_predates_the_merge_commit(monkeypatch):
    runs = [_wf_run("Full gate PR 9 x", "2026-12-28T09:00:00Z")]
    assert _dispatch(monkeypatch, valid=False, runs=runs)[0] is True


def test_dispatch_check_flag_prints_the_words_and_the_exit_code(monkeypatch, capsys):
    monkeypatch.setattr(gate_status, "_github_get", lambda: lambda p: {})
    monkeypatch.setattr(gate_status, "dispatch_check", lambda *a, **k: (False, "because"))
    assert gate_status.main([MERGE, "--pr", "9", "--dispatch-check"]) == 1
    assert capsys.readouterr().out.strip() == "DO NOT DISPATCH: because"
    monkeypatch.setattr(gate_status, "dispatch_check", lambda *a, **k: (True, "new"))
    assert gate_status.main([MERGE, "--pr", "9", "--dispatch-check"]) == 0
    assert capsys.readouterr().out.strip() == "DISPATCH: new"


# ---- text (D778) --------------------------------------------------------------------------------


def test_text_says_ready_needs_a_fast_check_and_cites_d778():
    rules = (REPO / "fasttrack" / "RULES.toml").read_text()
    r28 = rules.split('id = "R28"', 1)[1].split("[[rule]]", 1)[0]
    assert "fast" in r28 and "D778" in r28
    r38 = rules.split('id = "R38"', 1)[1].split("[[rule]]", 1)[0]
    assert "Deploy only a tree whose gate is VALID" in r38
    doc = (REPO / "fasttrack" / "PIPELINE.md").read_text()
    assert "D778" in doc and "no per-PR full gate before ready" in doc
    script = (REPO / "fasttrack" / "bin" / "tag-deploy.sh").read_text()
    assert "D778" in script and "--dispatch-check" in script


# ---- migration PRs: the fast check already covers them ------------------------------------------


def test_the_fast_check_runs_migration_heads_and_upgrade_for_migration_prs():
    wf = (REPO / ".github" / "workflows" / "fasttrack-pr.yml").read_text()
    python_job = wf.split("\n  python:", 1)[1].split("\n  frontend:", 1)[0]
    assert "python=\"$(has '\\.py$|^backend/" in wf  # a migration .py file turns the job on
    assert "migration_heads.py heads" in python_job
    assert "image: postgres:16" in python_job and "CHECK_DATABASE_URL" in python_job
    assert "./fasttrack/check.sh --since" in python_job
    check = (REPO / "fasttrack" / "check.sh").read_text()
    assert "alembic upgrade head" in check and "alembic downgrade -1" in check
    verdict = wf.split("\n  fast:", 1)[1]
    assert "needs: [changes, python, frontend, guards]" in verdict
    assert "PYTHON_RESULT" in verdict
