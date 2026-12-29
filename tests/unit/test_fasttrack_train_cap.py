"""TP-1 (batch-1228-egress): the train merges at most 3 PRs and at most one migration PR."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


train = _load("tp1_train", REPO / "fasttrack" / "train.py")
MIG = "backend/src/juli_backend/database/migrations/versions/900_x.py"


def _pr(n: int) -> dict[str, Any]:
    return {"number": n, "head": {"ref": f"fasttrack/batch-{n}"}}


def _files(by_pr: dict[int, list[str]]):
    return lambda n: by_pr.get(n, ["docs/x.md"])


def test_five_candidates_select_three_in_order_and_note_the_other_two():
    cands = [_pr(n) for n in (11, 12, 13, 14, 15)]
    got, notes = train.apply_train_limits(cands, 3, _files({}))
    assert [p["number"] for p in got] == [11, 12, 13]
    assert notes == [
        "#14: over the train cap of 3, left for the next train",
        "#15: over the train cap of 3, left for the next train",
    ]


def test_two_migration_prs_take_the_first_and_note_the_second():
    cands = [_pr(1), _pr(2), _pr(3)]
    got, notes = train.apply_train_limits(cands, 3, _files({1: [MIG], 2: ["a.py", MIG]}))
    assert [p["number"] for p in got] == [1, 3]
    assert notes == ["#2: adds or changes a migration, one migration PR per train; next train"]


def test_a_skipped_migration_pr_does_not_use_a_slot():
    cands = [_pr(1), _pr(2), _pr(3), _pr(4)]
    got, _ = train.apply_train_limits(cands, 3, _files({1: [MIG], 2: [MIG]}))
    assert [p["number"] for p in got] == [1, 3, 4]


def test_the_deferred_migration_folder_counts_as_a_migration():
    deferred = "backend/src/juli_backend/database/migrations/deferred/103_x.py"
    assert train.is_migration_path(MIG) is True
    assert train.is_migration_path(deferred) is True
    assert train.is_migration_path("backend/src/juli_backend/database/migrations/env.py") is False
    assert train.is_migration_path("docs/migrations/versions/x.md") is False


def test_the_cap_comes_from_the_argument_and_below_one_is_rejected():
    cands = [_pr(n) for n in (1, 2, 3, 4)]
    assert len(train.apply_train_limits(cands, 2, _files({}))[0]) == 2
    assert len(train.apply_train_limits(cands, 4, _files({}))[0]) == 4
    with pytest.raises(ValueError, match="at least 1"):
        train.apply_train_limits(cands, 0, _files({}))
    with pytest.raises(SystemExit):
        train.build_parser().parse_args(["plan", "--max-batch", "0"])


def test_files_are_not_read_for_prs_past_the_cap():
    seen: list[int] = []

    def files(n: int) -> list[str]:
        seen.append(n)
        return []

    train.apply_train_limits([_pr(n) for n in (1, 2, 3, 4, 5)], 3, files)
    assert seen == [1, 2, 3]


def test_pr_files_reads_every_page_of_the_pr_files_api():
    pages = {1: [{"filename": f"f{i}"} for i in range(100)], 2: [{"filename": "last"}]}

    def api(method: str, path: str, body: Any = None) -> Any:
        assert method == "GET"
        return pages[int(path.rsplit("page=", 1)[1])]

    got = train.pr_files(api, "o/r", 7)
    assert len(got) == 101 and got[-1] == "last"


def test_workflow_exposes_max_batch_default_three_and_passes_it_to_plan():
    text = (REPO / ".github/workflows/fasttrack-train.yml").read_text()
    wf = yaml.safe_load(text)
    inp = wf[True]["workflow_dispatch"]["inputs"]["max_batch"]
    assert str(inp["default"]) == "3"
    assert '--max-batch "${MAX_BATCH:-3}"' in text
    assert "MAX_BATCH: ${{ inputs.max_batch }}" in text


def test_plan_parses_max_batch_default_three():
    ns = train.build_parser().parse_args(["plan"])
    assert ns.max_batch == 3
    assert train.build_parser().parse_args(["plan", "--max-batch", "2"]).max_batch == 2


def test_a_rename_out_of_a_migration_folder_counts_as_a_migration():
    rows = [{"filename": "docs/moved.py", "previous_filename": MIG}]
    got = train.pr_files(lambda *a, **k: rows, "o/r", 1)
    assert got == ["docs/moved.py", MIG]


def _plan_ns(out: Path, max_batch: int = 3) -> Any:
    import argparse

    return argparse.Namespace(
        ship_now="true",
        batches="",
        max_batch=max_batch,
        stamp="s",
        github_output=str(out),
        wait_poll_s=0,
        wait_bound_s=0,
    )


def _plan_env(monkeypatch: pytest.MonkeyPatch, numbers: list[int]) -> None:
    def pr(n: int) -> dict[str, Any]:
        return {
            "number": n,
            "state": "open",
            "draft": False,
            "base": {"ref": train.DEPLOY_BRANCH},
            "head": {"ref": f"fasttrack/batch-{n}", "repo": {"full_name": "o/r"}},
            "labels": [{"name": train.LABEL}],
        }

    def api(method: str, path: str, body: Any = None) -> Any:
        if "/actions/workflows/" in path:
            return {"workflow_runs": []}
        if path.startswith("/repos/o/r/pulls?"):
            return [pr(n) for n in numbers]
        if "/events" in path:
            return [{"event": "labeled", "label": {"name": train.LABEL}, "actor": {"login": "o"}}]
        if "/files" in path:
            return [{"filename": "a.py"}]
        raise AssertionError(path)

    class _Done:
        stdout = "basesha\n"

    monkeypatch.setattr(train, "_env_api", lambda var: api)
    monkeypatch.setattr(train, "git", lambda *a, **k: _Done())
    monkeypatch.setattr(
        train,
        "build_train",
        lambda base, prs, branch, repo, **k: ("trainsha", [int(p["number"]) for p in prs], []),
    )
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")


def test_cmd_plan_with_five_labeled_prs_plans_three_and_flags_the_rest(monkeypatch, tmp_path):
    _plan_env(monkeypatch, [21, 22, 23, 24, 25])
    out = tmp_path / "out"
    assert train.cmd_plan(_plan_ns(out)) == 0
    kv = dict(line.split("=", 1) for line in out.read_text().splitlines())
    state = json.loads(kv["state"])
    assert state["order"] == [21, 22, 23]
    assert kv["go"] == "true"
    assert kv["left_out"] == "24 25"


def test_cmd_plan_with_room_left_flags_nothing_for_a_next_train(monkeypatch, tmp_path):
    _plan_env(monkeypatch, [21, 22])
    out = tmp_path / "out"
    assert train.cmd_plan(_plan_ns(out)) == 0
    kv = dict(line.split("=", 1) for line in out.read_text().splitlines())
    assert kv["left_out"] == ""


def _needs(good_ok: bool = True, ship: str = "success") -> str:
    st = train.initial_state([1, 2], "sha")
    st.update(base="b", stamp="s", conflicts=[])
    return json.dumps(
        {
            "plan": {"outputs": {"go": "true", "state": json.dumps(st)}},
            "gate0": {"result": "success" if good_ok else "failure"},
            "ship": {"result": ship},
        }
    )


def _red_gate0_then_green_subset() -> str:
    """gate0 red; round1 split [1,2] into [1] and [2]; half a green, half b red: ships #1."""
    st = train.initial_state([1, 2], "sha")
    st.update(base="b", stamp="s", conflicts=[])
    r1 = train.plan_round(train.apply_results(st, {"0": "failure"}), 1)
    for t in r1["tested"]:
        t["sha"] = f"sha-{t['id']}"
    return json.dumps(
        {
            "plan": {"outputs": {"go": "true", "state": json.dumps(st)}},
            "gate0": {"result": "failure"},
            "round1": {"result": "success", "outputs": {"state": json.dumps(r1)}},
            "gate1a": {"result": "success"},
            "gate1b": {"result": "failure"},
            "ship": {"result": "success"},
        }
    )


def _next(left: str, depth: int, needs: str, tmp_path: Path) -> dict[str, str]:
    out = tmp_path / "o"
    argv = ["next", "--left-out", left, "--depth", str(depth), "--needs", needs]
    ns = train.build_parser().parse_args(argv + ["--github-output", str(out)])
    assert train.cmd_next(ns) == 0
    return dict(line.split("=", 1) for line in out.read_text().splitlines())


def test_progress_below_depth_five_dispatches_and_counts_the_depth(tmp_path):
    kv = _next("24 25", 4, _needs(), tmp_path)
    assert kv == {"dispatch": "true", "depth": "5"}


def test_a_red_gate0_stops_the_chain_even_when_bisect_shipped_a_subset(tmp_path, capsys):
    needs = _red_gate0_then_green_subset()
    assert train.final_state(json.loads(needs))["good"] == [1]  # the subset really shipped
    kv = _next("24", 0, needs, tmp_path)
    assert kv["dispatch"] == "false"
    out = capsys.readouterr().out
    assert "chain stopped: gate0 was red" in out and "relabel to restart" in out


def test_a_failed_ship_stops_the_chain(tmp_path, capsys):
    kv = _next("24", 0, _needs(ship="failure"), tmp_path)
    assert kv["dispatch"] == "false"
    out = capsys.readouterr().out
    assert "chain stopped: ship or deploy failed" in out and "relabel to restart" in out


def test_green_gate0_and_ship_with_left_out_prs_dispatches(tmp_path, capsys):
    kv = _next("24 25", 2, _needs(), tmp_path)
    assert kv == {"dispatch": "true", "depth": "3"}
    assert "chain stopped" not in capsys.readouterr().out


def test_depth_five_stops_even_with_progress(tmp_path, capsys):
    kv = _next("24 25", 5, _needs(), tmp_path)
    assert kv["dispatch"] == "false"
    out = capsys.readouterr().out
    assert "#24 #25" in out and "limit of 5" in out


def test_no_progress_stops_and_names_the_reason(tmp_path, capsys):
    needs = json.loads(_needs())
    needs["plan"]["outputs"]["go"] = "true"
    st = json.loads(needs["plan"]["outputs"]["state"])
    st["tested"][0]["sha"] = None  # the train commit never got a sha: nothing can ship
    needs["plan"]["outputs"]["state"] = json.dumps(st)
    kv = _next("24", 0, json.dumps(needs), tmp_path)
    assert kv["dispatch"] == "false"
    out = capsys.readouterr().out
    assert "#24" in out and "no progress" in out


def test_decide_next_train_needs_left_out_prs():
    assert train.decide_next_train("", True, 0) == (False, "no PR left out")
    assert train.decide_next_train("3", True, 4)[0] is True
    assert "limit of 5" in train.decide_next_train("3", True, 5)[1]


def test_next_train_job_calls_the_decision_and_dispatches_only_on_it():
    wf = yaml.safe_load((REPO / ".github/workflows/fasttrack-train.yml").read_text())
    job = wf["jobs"]["next-train"]
    assert "ship" in job["needs"] and "plan" in job["needs"]
    assert "needs.plan.outputs.left_out != ''" in job["if"] and "!cancelled()" in job["if"]
    assert wf["jobs"]["plan"]["outputs"]["left_out"] == "${{ steps.plan.outputs.left_out }}"
    assert job["permissions"] == {"actions": "write", "contents": "read"}
    decide, dispatch = job["steps"][1], job["steps"][2]
    assert "train.py next" in decide["run"]
    assert dispatch["if"] == "${{ steps.decide.outputs.dispatch == 'true' }}"
    run = dispatch["run"]
    assert "actions/workflows/fasttrack-train.yml/dispatches" in run
    assert '"ship_now":"true"' in run and "max_batch" in run and "chain_depth" in run
    inp = wf[True]["workflow_dispatch"]["inputs"]["chain_depth"]
    assert str(inp["default"]) == "0"
    assert wf["concurrency"]["cancel-in-progress"] is False
