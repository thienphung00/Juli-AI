"""GAP-stale-primary-warning: state.py (check/ledger/ready/done) and deploy_watch.py warn once on
stderr when the fasttrack/ tree they run from is behind origin/fasttrack/optimize-product.
Temp git repos only: no network, never the real ledger."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("stale_state", REPO / "fasttrack" / "state.py")
assert _spec and _spec.loader
state = importlib.util.module_from_spec(_spec)
sys.modules["stale_state"] = state
_spec.loader.exec_module(state)

TIP_REF = f"refs/remotes/origin/{state.DEPLOY_BRANCH}"
ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}  # fmt: skip


def _git(cwd: Path, *args: str) -> str:
    out = subprocess.run(["git", *args], cwd=cwd, env=ENV, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


def _commit(r: Path, rel: str) -> str:
    f = r / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(rel + os.urandom(4).hex())
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", rel)
    return _git(r, "rev-parse", "HEAD")


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(tmp_path / "ledger"))
    r = tmp_path / "checkout"
    r.mkdir()
    _git(r, "init", "-q")
    _commit(r, "fasttrack/state.py")
    return r


def _advance_tip(r: Path, rel: str) -> tuple[str, str]:
    """The tip gets one more commit; HEAD stays behind. Returns (head_sha, tip_sha)."""
    head = _git(r, "rev-parse", "HEAD")
    tip = _commit(r, rel)
    _git(r, "update-ref", TIP_REF, tip)
    _git(r, "reset", "-q", "--hard", head)
    return head, tip


def test_behind_warns_once_with_both_shas_and_the_command(repo, capsys):
    head, tip = _advance_tip(repo, "fasttrack/fix.py")
    msg = state.warn_if_stale_tooling(repo)
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and err.strip() == msg
    assert head[:9] in err and tip[:9] in err
    assert f"git -C {repo} merge --ff-only origin/fasttrack/optimize-product" in err


def test_current_is_silent(repo, capsys):
    _git(repo, "update-ref", TIP_REF, "HEAD")
    assert state.warn_if_stale_tooling(repo) is None
    assert capsys.readouterr().err == ""


def test_an_unrelated_change_behind_the_tip_is_silent(repo, capsys):
    _advance_tip(repo, "backend/other.py")  # the tip moved, but not under fasttrack/
    assert state.warn_if_stale_tooling(repo) is None
    assert capsys.readouterr().err == ""


def test_not_a_repo_and_missing_tip_ref_are_silent(tmp_path, repo, capsys):
    plain = tmp_path / "plain"
    plain.mkdir()
    assert state.warn_if_stale_tooling(plain) is None
    assert state.warn_if_stale_tooling(repo) is None  # no origin ref (offline, never fetched)
    assert capsys.readouterr().err == ""


def test_git_missing_is_silent(repo, capsys):
    def boom(*a, **k):
        raise FileNotFoundError("git")

    assert state.warn_if_stale_tooling(repo, _run=boom) is None
    assert capsys.readouterr().err == ""


def test_fast_path_is_two_git_calls(repo):
    _git(repo, "update-ref", TIP_REF, "HEAD")
    calls: list[list[str]] = []

    def spy(cmd, **k):
        calls.append(cmd)
        return subprocess.run(cmd, **k)

    state.warn_if_stale_tooling(repo, _run=spy)
    assert len(calls) == 2 and all("fetch" not in c and "ls-remote" not in c for c in calls)


def test_exit_codes_are_unchanged_and_main_warns(repo, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setattr(state, "__file__", str(repo / "fasttrack" / "state.py"))
    args = ["ledger", "--batch", "fasttrack/nope"]
    _git(repo, "update-ref", TIP_REF, "HEAD")
    current = state.main(args)
    assert "WARN fasttrack tooling" not in capsys.readouterr().err
    _advance_tip(repo, "fasttrack/fix.py")
    behind = state.main(args)
    assert "WARN fasttrack tooling" in capsys.readouterr().err
    assert behind == current
    # a command outside the set stays quiet
    state.main(["show"])
    assert "WARN fasttrack tooling" not in capsys.readouterr().err


def test_deploy_watch_warns_and_keeps_its_exit_code(repo, monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location(
        "stale_dw", REPO / "fasttrack" / "bin" / "deploy_watch.py"
    )
    dw = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dw)
    monkeypatch.setattr(dw, "_watch", lambda a: 7)
    monkeypatch.setattr(dw.state, "__file__", str(repo / "fasttrack" / "state.py"))
    _advance_tip(repo, "fasttrack/fix.py")
    assert dw.main(["v-test"]) == 7
    assert "WARN fasttrack tooling" in capsys.readouterr().err


def _record_tag(tmp_path: Path, sha: str, tag: str = "fasttrack-deploy-20270101T000000Z") -> None:
    import json

    d = tmp_path / "ledger"
    d.mkdir(exist_ok=True)
    (d / "STATE.json").write_text(json.dumps({"tags": [{"tag": tag, "sha": sha}]}))


def test_linked_worktree_behind_is_silent(repo, tmp_path, capsys):
    _advance_tip(repo, "fasttrack/fix.py")
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", "-b", "batch", str(wt), "HEAD")
    assert state.warn_if_stale_tooling(wt) is None
    assert capsys.readouterr().err == ""
    assert state.warn_if_stale_tooling(repo) is not None  # the primary itself still warns


def test_primary_behind_the_recorded_tag_warns_though_the_origin_ref_is_stale(
    repo, tmp_path, capsys
):
    _git(repo, "update-ref", TIP_REF, "HEAD")  # the ref never moved: no fetch ran
    head = _git(repo, "rev-parse", "HEAD")
    tag_sha = _commit(repo, "fasttrack/fix.py")
    _git(repo, "reset", "-q", "--hard", head)
    _record_tag(tmp_path, tag_sha)
    msg = state.warn_if_stale_tooling(repo)
    assert msg and head[:9] in msg and tag_sha[:9] in msg and "merge --ff-only" in msg
    assert capsys.readouterr().err.count("\n") == 1


def test_primary_current_with_a_recorded_tag_is_silent(repo, tmp_path, capsys):
    _git(repo, "update-ref", TIP_REF, "HEAD")
    _record_tag(tmp_path, _git(repo, "rev-parse", "HEAD"))
    assert state.warn_if_stale_tooling(repo) is None
    assert capsys.readouterr().err == ""


def test_a_recorded_tag_sha_absent_locally_warns_with_fetch_and_ff(repo, tmp_path, capsys):
    _git(repo, "update-ref", TIP_REF, "HEAD")  # the origin ref looks current
    _record_tag(tmp_path, "0" * 40)
    msg = state.warn_if_stale_tooling(repo)
    assert msg and "fasttrack-deploy-20270101T000000Z" in msg and "000000000" in msg
    assert "is not in this checkout" in msg
    assert (
        f"git -C {repo} fetch origin && git -C {repo} merge --ff-only "
        "origin/fasttrack/optimize-product"
    ) in msg
    assert capsys.readouterr().err.count("\n") == 1


def test_a_recorded_tag_that_is_an_ancestor_is_silent(repo, tmp_path, capsys):
    tag_sha = _git(repo, "rev-parse", "HEAD")
    _commit(repo, "fasttrack/later.py")  # HEAD moved past the tag
    _git(repo, "update-ref", TIP_REF, "HEAD")
    _record_tag(tmp_path, tag_sha)
    assert state.warn_if_stale_tooling(repo) is None
    assert capsys.readouterr().err == ""


def test_a_present_tag_behind_uses_the_fetch_and_ff_form(repo, tmp_path):
    _git(repo, "update-ref", TIP_REF, "HEAD")
    head = _git(repo, "rev-parse", "HEAD")
    tag_sha = _commit(repo, "fasttrack/fix.py")
    _git(repo, "reset", "-q", "--hard", head)
    _record_tag(tmp_path, tag_sha)
    assert f"git -C {repo} fetch origin && " in state.warn_if_stale_tooling(repo)
