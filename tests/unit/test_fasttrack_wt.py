"""W50b B1: fasttrack/bin/wt.sh add/remove in a temporary git repo (no network)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT_SRC = REPO / "fasttrack" / "bin" / "wt.sh"


def git(cwd: Path, *args: str) -> str:
    out = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return out.stdout.strip()


@pytest.fixture
def env(tmp_path: Path):
    main = tmp_path / "juli"
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    main.mkdir()
    git(main, "init", "-q", "-b", "main")
    git(main, "config", "user.email", "t@example.invalid")
    git(main, "config", "user.name", "t")
    (main / ".claude").mkdir()
    (main / ".claude" / "settings.json").write_text("{}")
    (main / "a.txt").write_text("a")
    (main / "fasttrack" / "bin").mkdir(parents=True)
    script = main / "fasttrack" / "bin" / "wt.sh"
    script.write_text(SCRIPT_SRC.read_text())
    script.chmod(0o755)
    git(main, "add", "-A")
    git(main, "commit", "-q", "-m", "init")
    git(main, "remote", "add", "origin", str(origin))
    git(main, "push", "-q", "origin", "main:refs/heads/fasttrack/optimize-product")
    git(main, "fetch", "-q", "origin")
    (main / ".worktrees").mkdir()
    e = dict(os.environ)
    e.pop("JULI_WT_ROOT", None)
    e["JULI_WT_MAIN"] = str(main)
    return main, e


def wt(env, *args: str):
    main, e = env
    return subprocess.run(
        [str(main / "fasttrack" / "bin" / "wt.sh"), *args],
        cwd=main,
        env=e,
        capture_output=True,
        text=True,
    )


def test_add_makes_sparse_worktree_without_claude_dir(env):
    main, _ = env
    r = wt(env, "add", "b1207-x")
    assert r.returncode == 0, r.stderr
    target = main / ".worktrees" / "b1207-x"
    assert (target / "a.txt").read_text() == "a"
    assert not (target / ".claude").exists()
    assert git(target, "branch", "--show-current") == "fasttrack/b1207-x"
    assert git(target, "rev-parse", "HEAD") == git(
        main, "rev-parse", "origin/fasttrack/optimize-product"
    )


def test_add_from_ref(env):
    main, _ = env
    (main / "b.txt").write_text("b")
    git(main, "add", "b.txt")
    git(main, "commit", "-q", "-m", "second")
    second = git(main, "rev-parse", "HEAD")
    r = wt(env, "add", "bfrom", "--from", second)
    assert r.returncode == 0, r.stderr
    assert git(main / ".worktrees" / "bfrom", "rev-parse", "HEAD") == second


@pytest.mark.parametrize("name", ["feature", "../b1", "b1/../x", "b/x", "main", "B1"])
def test_names_outside_b_are_refused(env, name):
    for cmd in ("add", "remove"):
        r = wt(env, cmd, name)
        assert r.returncode == 1
        assert r.stderr.startswith("REFUSED: worktree name")


def test_add_refuses_existing_target(env):
    assert wt(env, "add", "bdup").returncode == 0
    r = wt(env, "add", "bdup")
    assert r.returncode == 1
    assert "already exists" in r.stderr


def test_add_refuses_unknown_base(env):
    r = wt(env, "add", "bx", "--from", "nope/ref")
    assert r.returncode == 1
    assert "base ref 'nope/ref' not found" in r.stderr


def test_remove_merged_clean_worktree(env):
    main, _ = env
    assert wt(env, "add", "bok").returncode == 0
    r = wt(env, "remove", "bok")
    assert r.returncode == 0, r.stderr
    assert not (main / ".worktrees" / "bok").exists()
    assert git(main, "branch", "--list", "fasttrack/bok") == ""


def test_remove_refuses_dirty_tree(env):
    main, _ = env
    wt(env, "add", "bdirty")
    (main / ".worktrees" / "bdirty" / "new.txt").write_text("x")
    r = wt(env, "remove", "bdirty")
    assert r.returncode == 1
    assert "uncommitted or untracked changes" in r.stderr
    assert (main / ".worktrees" / "bdirty").exists()


def test_remove_refuses_unmerged_branch(env):
    main, _ = env
    wt(env, "add", "bun")
    t = main / ".worktrees" / "bun"
    (t / "c.txt").write_text("c")
    git(t, "add", "c.txt")
    git(t, "commit", "-q", "-m", "work")
    r = wt(env, "remove", "bun")
    assert r.returncode == 1
    assert "is not merged into origin/fasttrack/optimize-product" in r.stderr
    assert t.exists()


def test_remove_refuses_unpushed_commits(env):
    main, _ = env
    wt(env, "add", "bpush")
    t = main / ".worktrees" / "bpush"
    git(t, "push", "-q", "-u", "origin", "fasttrack/bpush")
    (t / "d.txt").write_text("d")
    git(t, "add", "d.txt")
    git(t, "commit", "-q", "-m", "more")
    r = wt(env, "remove", "bpush")
    assert r.returncode == 1
    assert "has unpushed commits" in r.stderr


def test_remove_allows_branch_merged_into_batch_branch(env):
    main, _ = env
    wt(env, "add", "bbatch")
    t = main / ".worktrees" / "bbatch"
    (t / "e.txt").write_text("e")
    git(t, "add", "e.txt")
    git(t, "commit", "-q", "-m", "slice")
    git(t, "push", "-q", "origin", "HEAD:refs/heads/fasttrack/batch-x")
    git(main, "fetch", "-q", "origin")
    assert wt(env, "remove", "bbatch").returncode == 1
    r = wt(env, "remove", "bbatch", "--into", "fasttrack/batch-x")
    assert r.returncode == 0, r.stderr
    assert not t.exists()


def test_remove_refuses_main_checkout_and_missing_worktree(env):
    r = wt(env, "remove", "bnone")
    assert r.returncode == 1
    assert "does not exist" in r.stderr
    main, e = env
    e2 = dict(e, JULI_WT_ROOT=str(main.parent))
    r2 = subprocess.run(
        [str(main / "fasttrack" / "bin" / "wt.sh"), "remove", "b"],
        cwd=main,
        env=e2,
        capture_output=True,
        text=True,
    )
    assert r2.returncode == 1
    assert "does not exist" in r2.stderr


def test_help_prints_the_whole_usage_including_into(env):
    r = wt(env, "--help")
    assert r.returncode == 0
    lines = r.stdout.splitlines()
    assert lines[0] == "fasttrack/bin/wt.sh add <name> [--from <ref>] [--branch <branch>]"
    assert "remove <name> [--into <batch-branch>]" in lines[1]
    assert lines[-1].endswith("or into --into <batch-branch> (origin/<it> or the local branch).")
