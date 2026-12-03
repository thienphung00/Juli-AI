"""Commit-sha resolution for /health (``api/build_info.py``)."""

from __future__ import annotations

from pathlib import Path

from juli_backend.api.build_info import UNKNOWN_SHA, read_git_head_sha, resolve_commit_sha

SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_C = "c" * 40


def _fake_repo(root: Path) -> Path:
    git = root / ".git"
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    (git / "refs" / "heads" / "main").write_text(SHA_A + "\n")
    pkg = root / "backend" / "src" / "pkg"
    pkg.mkdir(parents=True)
    return pkg


def test_env_override_wins_when_valid(tmp_path: Path) -> None:
    pkg = _fake_repo(tmp_path)
    assert resolve_commit_sha(SHA_B, pkg) == SHA_B


def test_env_override_ignored_when_invalid(tmp_path: Path) -> None:
    pkg = _fake_repo(tmp_path)
    for bad in ("", "abc", SHA_B.upper(), SHA_B + "0", "g" * 40):
        assert resolve_commit_sha(bad, pkg) == SHA_A


def test_plain_git_dir_with_loose_ref(tmp_path: Path) -> None:
    assert read_git_head_sha(_fake_repo(tmp_path)) == SHA_A


def test_packed_refs(tmp_path: Path) -> None:
    pkg = _fake_repo(tmp_path)
    (tmp_path / ".git" / "refs" / "heads" / "main").unlink()
    (tmp_path / ".git" / "packed-refs").write_text(
        f"# pack-refs\n{SHA_C} refs/heads/other\n{SHA_B} refs/heads/main\n"
    )
    assert read_git_head_sha(pkg) == SHA_B


def test_detached_head(tmp_path: Path) -> None:
    pkg = _fake_repo(tmp_path)
    (tmp_path / ".git" / "HEAD").write_text(SHA_C + "\n")
    assert read_git_head_sha(pkg) == SHA_C


def test_git_file_worktree_layout(tmp_path: Path) -> None:
    main_git = tmp_path / "main" / ".git"
    wt_git = main_git / "worktrees" / "rel"
    (main_git / "refs" / "heads").mkdir(parents=True)
    wt_git.mkdir(parents=True)
    (main_git / "refs" / "heads" / "feat").write_text(SHA_B + "\n")
    (wt_git / "HEAD").write_text("ref: refs/heads/feat\n")
    (wt_git / "commondir").write_text("../..\n")
    release = tmp_path / "release"
    pkg = release / "backend" / "src" / "pkg"
    pkg.mkdir(parents=True)
    (release / ".git").write_text(f"gitdir: {wt_git}\n")
    assert read_git_head_sha(pkg) == SHA_B


def test_unknown_when_nothing_readable(tmp_path: Path) -> None:
    pkg = tmp_path / "a" / "b"
    pkg.mkdir(parents=True)
    assert resolve_commit_sha(None, pkg) == UNKNOWN_SHA


def test_unknown_when_ref_missing_or_garbage(tmp_path: Path) -> None:
    pkg = _fake_repo(tmp_path)
    (tmp_path / ".git" / "refs" / "heads" / "main").write_text("not-a-sha\n")
    assert resolve_commit_sha(None, pkg) == UNKNOWN_SHA
