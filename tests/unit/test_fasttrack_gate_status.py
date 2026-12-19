"""P2-gate-status-merge-sha (ETL v7 §11.2): a sha this clone does not have (a PR merge commit) is
fetched from refs/pull/N/merge or refused loudly; it is never used as a tree key (the false
"ci MISSING" on #2443). A fake git runner stands in for git: no network, no real fetch."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SHA = "a" * 40
TREE = "b" * 40
OTHER = "c" * 40


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


gate_status = _load("t2_gate_status", REPO / "fasttrack" / "gate_status.py")
state = _load("t2_gs_state", REPO / "fasttrack" / "state.py")


class FakeGit:
    """`known` objects resolve; a fetch of refs/pull/N/merge adds `fetched` (merge sha) to them."""

    def __init__(self, known: set[str], fetched: str | None = None, fetch_rc: int = 0):
        self.known, self.fetched, self.fetch_rc = set(known), fetched, fetch_rc
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str]) -> subprocess.CompletedProcess:
        self.calls.append(list(args))
        if args[0] == "fetch":
            if self.fetch_rc == 0 and self.fetched:
                self.known.add(self.fetched)
            return subprocess.CompletedProcess(args, self.fetch_rc, "", "fatal: no such ref")
        if args[:2] == ["rev-parse", "FETCH_HEAD"]:
            return subprocess.CompletedProcess(args, 0, f"{self.fetched}\n", "")
        ref = args[-1].removesuffix("^{tree}")
        if ref in self.known:
            return subprocess.CompletedProcess(args, 0, f"{TREE}\n", "")
        return subprocess.CompletedProcess(args, 1, "", "")


def test_a_local_sha_resolves_to_its_tree_without_fetching():
    git = FakeGit({SHA})
    assert gate_status.resolve_tree(SHA, run=git) == TREE
    assert not any(c[0] == "fetch" for c in git.calls)


def test_an_unknown_sha_without_a_pr_fails_loudly_and_names_the_fetch():
    git = FakeGit(set())
    with pytest.raises(gate_status.UnresolvedRef) as exc:
        gate_status.resolve_tree(SHA, run=git)
    msg = str(exc.value)
    assert SHA in msg and "git fetch origin refs/pull/<N>/merge" in msg and "--pr" in msg
    assert exc.value.ref == SHA


def test_an_unknown_sha_with_a_pr_is_fetched_then_resolved():
    git = FakeGit(set(), fetched=SHA)
    assert gate_status.resolve_tree(SHA, pr=2443, run=git) == TREE
    assert ["fetch", "--quiet", "origin", "refs/pull/2443/merge"] in git.calls


def test_a_moved_pr_merge_commit_is_refused_with_both_shas():
    git = FakeGit(set(), fetched=OTHER)
    with pytest.raises(gate_status.UnresolvedRef) as exc:
        gate_status.resolve_tree(SHA, pr=7, run=git)
    assert SHA[:12] in str(exc.value) and OTHER[:12] in str(exc.value)


def test_a_failed_fetch_is_refused():
    git = FakeGit(set(), fetch_rc=128)
    with pytest.raises(gate_status.UnresolvedRef) as exc:
        gate_status.resolve_tree(SHA, pr=7, run=git)
    assert "refs/pull/7/merge" in str(exc.value) and "failed" in str(exc.value)


def test_cli_exits_2_and_never_asks_github_with_the_raw_sha(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(gate_status, "_git", FakeGit(set()))
    asked: list[str] = []
    monkeypatch.setattr(gate_status, "_github_get", lambda: asked.append)
    assert gate_status.main([SHA, "--state-dir", str(tmp_path)]) == 2
    assert SHA in capsys.readouterr().err
    assert asked == []


def test_cli_with_pr_fetches_the_merge_ref(monkeypatch, tmp_path, capsys):
    git = FakeGit(set(), fetched=SHA)
    monkeypatch.setattr(gate_status, "_git", git)
    assert gate_status.main([SHA, "--pr", "9", "--state-dir", str(tmp_path), "--no-ci"]) == 1
    assert f"gate for tree {TREE[:12]}" in capsys.readouterr().out
    assert ["fetch", "--quiet", "origin", "refs/pull/9/merge"] in git.calls


def test_ci_only_keeps_exit_0_and_fails_closed(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(gate_status, "_git", FakeGit(set()))
    out_file = tmp_path / "out"
    assert gate_status.main([SHA, "--ci-only", "--github-output", str(out_file)]) == 0
    assert "gate=none" in out_file.read_text()
    assert "RUN (full gate)" in capsys.readouterr().out


def test_state_ready_sha_reports_the_unresolved_sha(monkeypatch, tmp_path):
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(tmp_path))
    gs = state._load_gate_status()
    monkeypatch.setattr(gs, "_git", FakeGit(set()))
    monkeypatch.setattr(state, "_load_gate_status", lambda: gs)
    problem, sha = state.ready_gate_problem(SHA, lambda path: {})
    assert sha == SHA and problem is not None
    assert "git fetch origin refs/pull/<N>/merge" in problem and "--pr" in problem
