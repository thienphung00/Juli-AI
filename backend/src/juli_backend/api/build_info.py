"""Running commit sha for ``GET /health``, resolved once at import.

Order: ``JULI_COMMIT_SHA`` (exactly 40 lowercase hex), else the git HEAD of the checkout
that holds this package (read from disk, no subprocess; handles a ``.git`` directory, a
``.git`` file pointing at a worktree gitdir, a detached HEAD and ``ref:`` indirection via
the loose ref or ``packed-refs``), else ``"unknown"``. Never raises.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

UNKNOWN_SHA = "unknown"
_SHA_RE = re.compile(r"[0-9a-f]{40}")
_MAX_PARENTS = 8


def _valid(value: str) -> bool:
    return _SHA_RE.fullmatch(value) is not None


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8").strip()


def _find_git_dir(start: Path) -> Path | None:
    """Return the gitdir for the checkout containing ``start`` (dir or ``.git`` file)."""
    for parent in [start, *start.parents][:_MAX_PARENTS]:
        dot_git = parent / ".git"
        if dot_git.is_dir():
            return dot_git
        if dot_git.is_file():
            target = _read(dot_git).removeprefix("gitdir:").strip()
            git_dir = Path(target)
            if not git_dir.is_absolute():
                git_dir = parent / git_dir
            return git_dir
    return None


def _common_dir(git_dir: Path) -> Path:
    """Worktree gitdirs keep refs in the directory their ``commondir`` file names."""
    marker = git_dir / "commondir"
    if marker.is_file():
        common = Path(_read(marker))
        return common if common.is_absolute() else git_dir / common
    return git_dir


def _resolve_ref(ref: str, git_dir: Path) -> str | None:
    common = _common_dir(git_dir)
    for base in (git_dir, common):
        loose = base / ref
        if loose.is_file():
            value = _read(loose)
            if _valid(value):
                return value
    packed = common / "packed-refs"
    if packed.is_file():
        for line in packed.read_text(encoding="utf-8").splitlines():
            parts = line.split(" ", 1)
            if len(parts) == 2 and parts[1].strip() == ref and _valid(parts[0]):
                return parts[0]
    return None


def read_git_head_sha(start: Path) -> str | None:
    """HEAD sha of the checkout containing ``start``, or None when it cannot be read."""
    try:
        git_dir = _find_git_dir(start)
        if git_dir is None:
            return None
        head = _read(git_dir / "HEAD")
        if head.startswith("ref:"):
            return _resolve_ref(head.removeprefix("ref:").strip(), git_dir)
        return head if _valid(head) else None
    except (OSError, ValueError):
        return None


def resolve_commit_sha(env_value: str | None, start: Path) -> str:
    if env_value is not None and _valid(env_value):
        return env_value
    return read_git_head_sha(start) or UNKNOWN_SHA


COMMIT_SHA = resolve_commit_sha(os.environ.get("JULI_COMMIT_SHA"), Path(__file__).resolve().parent)
