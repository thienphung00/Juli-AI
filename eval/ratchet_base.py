"""Delta ratchets: count a pin against the PR's own merge base (batch-1228-egress CF-3).

A pinned ceiling ("27 literals", "311 upward imports") fails when ANOTHER merged PR raises the
count on the tip, and fails again when a PR lowers it without editing the pin. Both are noise:
the PR did nothing wrong. The comparison here is the PR's own delta:

* a merge base is found (``QUALITY_BASE_REF``, then ``origin/$GITHUB_BASE_REF``, then
  ``origin/fasttrack/optimize-product``), the same candidates ``quality_detectors`` uses;
* the count is taken on the merge-base tree and on the working tree; only a RISE over the base
  fails (``head > base``), however the pin moved on the tip meanwhile;
* when the count is below the pin, the verdict still passes and carries the one-line hint that
  lowers it;
* no merge base (shallow clone, ref missing, git missing) falls back to today's absolute check
  against the pin, so a guard never silently turns into a pass.

Nothing here weakens a check: a PR that adds one to the count still fails, in CI and locally.
"""

from __future__ import annotations

import ast
import io
import os
import shutil
import subprocess
import tarfile
import tempfile
import warnings
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

DEFAULT_BASE_REF = "origin/fasttrack/optimize-product"
BASE_ENV = "QUALITY_BASE_REF"


class RatchetHint(UserWarning):
    """A count fell below its pin: the pin can (and should) be lowered in the same change."""


def _git(repo_root: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(
            ["git", *args], cwd=repo_root, capture_output=True, text=True, check=False
        )
    except OSError:  # git is not installed
        return None
    return done.stdout.strip() if done.returncode == 0 and done.stdout.strip() else None


def resolve_merge_base(repo_root: Path, explicit: str | None = None) -> str | None:
    """The merge-base sha of HEAD with the base ref, or None when no candidate resolves."""
    candidates = [explicit, os.environ.get(BASE_ENV)]
    if os.environ.get("GITHUB_BASE_REF"):
        candidates.append(f"origin/{os.environ['GITHUB_BASE_REF']}")
    candidates.append(DEFAULT_BASE_REF)
    for ref in candidates:
        if ref:
            base = _git(Path(repo_root), "merge-base", "HEAD", ref)
            if base and base == _git(Path(repo_root), "rev-parse", "HEAD"):
                # HEAD is the base or an ancestor of it (a run on the tip): the delta would
                # always be 0 and a real rise would pass, so fall back to the absolute pin.
                return None
            if base:
                return base
    return None


#: The union of every path a pin ratchet scans, so one extraction serves all of them.
BASE_PATHS = (
    "backend",
    "tests",
    "scripts",
    "eval",
    "architecture.toml",
    "CLAUDE.md",
    ".cursor",
)
_TREES: dict[tuple[str, str], Path] = {}


def _cache_root() -> Path:
    return Path(tempfile.gettempdir()) / "juli-ratchet-base"


def base_tree(repo_root: Path, sha: str, paths: Sequence[str] = BASE_PATHS) -> Path | None:
    """``paths`` of commit ``sha`` extracted once, cached under the temp dir by sha.

    The cache survives the process (a sha's tree never changes), so later tests and sessions
    reuse it. The result is a git repository (index only, no commit) so tools that call
    ``git ls-files`` work on it. None when the archive cannot be made: the caller falls back
    to the pin.
    """
    key = (str(Path(repo_root).resolve()), sha)
    if key in _TREES:
        return _TREES[key]
    dest = _cache_root() / sha
    if not (dest / ".complete").exists():
        present = [
            p for p in paths if _git(Path(repo_root), "ls-tree", "--name-only", sha, "--", p)
        ]
        try:
            archive = subprocess.run(
                ["git", "archive", "--format=tar", sha, "--", *present],
                cwd=repo_root,
                capture_output=True,
                check=True,
            ).stdout
            _cache_root().mkdir(parents=True, exist_ok=True)
            tmp = Path(tempfile.mkdtemp(prefix=f"{sha[:12]}-", dir=_cache_root()))
            with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
                tar.extractall(tmp, filter="data")
            subprocess.run(["git", "init", "-q"], cwd=tmp, check=False, capture_output=True)
            subprocess.run(["git", "add", "-A"], cwd=tmp, check=False, capture_output=True)
            (tmp / ".complete").write_text(sha, encoding="utf-8")
        except (OSError, subprocess.CalledProcessError, tarfile.TarError):
            return None
        try:
            tmp.rename(dest)  # atomic; a concurrent winner's tree is identical
        except OSError:
            shutil.rmtree(tmp, ignore_errors=True)
            if not (dest / ".complete").exists():
                return None
    _TREES[key] = dest
    return dest


def pin_at_base(repo_root: Path, sha: str | None, relpath: str, name: str) -> int | dict | None:
    """The module-level literal ``name`` of ``relpath`` at commit ``sha`` (None if unreadable)."""
    if not sha:
        return None
    source = _git_raw(Path(repo_root), "show", f"{sha}:{relpath}")
    if source is None:
        return None
    try:
        for node in ast.parse(source).body:
            target = (
                node.targets[0]
                if isinstance(node, ast.Assign) and len(node.targets) == 1
                else getattr(node, "target", None)
            )
            if isinstance(target, ast.Name) and target.id == name and node.value is not None:
                return ast.literal_eval(node.value)
    except (SyntaxError, ValueError):
        return None
    return None


def _git_raw(repo_root: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(
            ["git", *args], cwd=repo_root, capture_output=True, text=True, check=False
        )
    except OSError:
        return None
    return done.stdout if done.returncode == 0 else None


@dataclass(frozen=True)
class Verdict:
    ok: bool
    message: str
    hint: str | None = None

    def warn_hint(self) -> None:
        """Surface the lowering hint as a warning (callers assert ``ok`` themselves)."""
        if self.hint:
            warnings.warn(self.hint, RatchetHint, stacklevel=2)


def judge(
    head: int,
    pinned: int,
    base: int | None,
    *,
    what: str,
    lower_to: str = "",
    base_pinned: int | None = None,
) -> Verdict:
    """The delta verdict of one count (see the module docstring).

    An owner-approved raise (D646-style) is a rise this change also writes into the pin:
    it passes when the pin went up over ``base_pinned`` and the count stays within the pin.
    """
    hint = None
    if head < pinned:
        hint = f"{what} fell to {head} (pin {pinned}): lower the pin to {head}. {lower_to}".strip()
    if base is None:
        ok = head <= pinned
        msg = f"{what}: {head} > pin {pinned} (no merge base, absolute check)"
        return Verdict(ok, msg, hint)
    raised_pin = base_pinned is not None and pinned > base_pinned
    ok = head <= base or (raised_pin and head <= pinned)
    msg = f"{what}: {head} > {base} at the merge base (this change raised it; pin {pinned})"
    return Verdict(ok, msg, hint)


def judge_mapping(
    head: Mapping[str, int],
    pinned: Mapping[str, int],
    base: Mapping[str, int] | None,
    *,
    what: str,
    base_pinned: Mapping[str, int] | None = None,
) -> Verdict:
    """Per-key delta verdict: a key fails only where this change raised it over the base.

    Without a base, a key fails where it exceeds its pin (a key absent from the pin has pin 0).
    """
    reference = pinned if base is None else base
    grew = {k: (head[k], reference.get(k, 0)) for k in head if head[k] > reference.get(k, 0)}
    if base is not None and base_pinned is not None:  # raised pins in this change are waived
        grew = {
            k: v
            for k, v in grew.items()
            if not (pinned.get(k, 0) > base_pinned.get(k, 0) and head[k] <= pinned.get(k, 0))
        }
    where = "pin" if base is None else "merge base"
    hint = None
    fell = {k: head.get(k, 0) for k in pinned if head.get(k, 0) < pinned[k]}
    if fell:
        hint = f"{what}: counts fell below their pins; lower the pin(s) to {fell}"
    return Verdict(not grew, f"{what}: grew over the {where} (found, {where}): {grew}", hint)
