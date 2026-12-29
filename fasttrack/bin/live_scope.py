#!/usr/bin/env python3
"""fasttrack/bin/live_scope.py --head <sha> --tag <tag> [--github-output F]

EG-4 / EG-5 (batch-1228-egress). Run by the `live-scope` job of fasttrack-deploy.yml after the deploy:
did this deploy change a metric or UI path, and which rotation number is it?

  skip=true|false   true: every path changed between the previous deploy tag and this tag is a
                    non-metric path, so the live check and screen walk log "unchanged - skipped"
  reason=<text>     one line, no file names of private data (paths of this public repo only)
  rotation=<N>      this tag's number among the deploy tags (live_check.py --rotate N); empty for a
                    dispatch (no deploy tag): a full check

Fails open: no previous tag, an empty or unreadable diff, a tag that is not a deploy tag: skip=false.
The path lists live here and nowhere else (SKIP_ALLOW_*, ALWAYS_RUN_*): an allowlist, so a path not
on it runs the check, and the always-run rules beat the allowlist. Stdlib only (the runner has
no venv)."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

DEPLOY_TAG_GLOB = "fasttrack-deploy-*"
_STAMP_RE = re.compile(r"^fasttrack-deploy-(\d{8}T\d{4,6}Z)")

#: ALLOWLIST (skip only when EVERY changed file is on it): pipeline, docs and test paths that cannot
#: change a dashboard number or a screen. Anything not listed runs the check, including a path
#: nobody foresaw.
SKIP_ALLOW_PREFIXES = ("docs/", "tests/", "design/", "work/", "fasttrack/")
SKIP_ALLOW_SUFFIXES = (".md",)
#: ALWAYS RUN, even when an allowlist pattern also matches (fasttrack/ and *.md above): the app and
#: its infra, every migrations folder, and the live check itself.
ALWAYS_RUN_PREFIXES = ("backend/", "apps/", "packages/", "infra/")
ALWAYS_RUN_PARTS = ("alembic/", "migrations/")
ALWAYS_RUN_FILES = (
    "fasttrack/bin/live_check.py",
    "fasttrack/bin/live_scope.py",
    "infra/scripts/live-check-vps.sh",
)


def is_skippable(path: str) -> bool:
    """True only for a path on the allowlist that no always-run rule claims."""
    p = path.removeprefix("./")
    if p in ALWAYS_RUN_FILES or p.startswith(ALWAYS_RUN_PREFIXES):
        return False
    if any(part in p for part in ALWAYS_RUN_PARTS):
        return False
    return p.startswith(SKIP_ALLOW_PREFIXES) or p.endswith(SKIP_ALLOW_SUFFIXES)


def is_metric_path(path: str) -> bool:
    """True when the check must run for this path (the default for an unknown path)."""
    return not is_skippable(path)


def classify(paths: list[str]) -> tuple[bool, str]:
    """(run, reason): run is False only when there are changed paths and none is a metric path."""
    if not paths:
        return True, "no changed paths found: running the check"
    for path in paths:
        if is_metric_path(path):
            return True, f"metric or UI path changed: {path}"
    return False, f"no metric or UI path changed ({len(paths)} file(s))"


def _tag_key(tag: str) -> tuple[str, str]:
    m = _STAMP_RE.match(tag)
    return (m.group(1) if m else "", tag)


def sorted_tags(tags: list[str]) -> list[str]:
    """Deploy tags, oldest first by the UTC stamp in the name."""
    return sorted((t for t in tags if _STAMP_RE.match(t)), key=_tag_key)


def previous_tag(tags: list[str], tag: str) -> str | None:
    ordered = sorted_tags(tags)
    if tag not in ordered or ordered.index(tag) == 0:
        return None
    return ordered[ordered.index(tag) - 1]


def rotation_for(tags: list[str], tag: str) -> int | None:
    """The 1-based position of `tag` among the deploy tags (the deploy count), or None."""
    ordered = sorted_tags(tags)
    return ordered.index(tag) + 1 if tag in ordered else None


def git_tags() -> list[str]:
    out = subprocess.run(
        ["git", "tag", "--list", DEPLOY_TAG_GLOB],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return out.stdout.split()


def git_changed(base: str, head: str) -> list[str]:
    out = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", "-z", base, head],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return [x for x in out.stdout.split("\0") if x]


def decide(tag: str, head: str) -> tuple[bool, str, int | None]:
    """(skip, reason, rotation) for this deploy."""
    try:
        tags = git_tags()
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"could not list tags ({type(exc).__name__}): full check", None
    rotation = rotation_for(tags, tag)
    if rotation is None:
        return False, "not a deploy tag: full check", None
    prev = previous_tag(tags, tag)
    if prev is None:
        return False, "no previous deploy tag: running the check", rotation
    try:
        run, reason = classify(git_changed(prev, head))
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        return False, f"could not diff against the previous tag ({type(exc).__name__})", rotation
    return not run, reason, rotation


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--head", required=True, help="the deployed full SHA")
    ap.add_argument("--tag", default="", help="the deploy tag (empty or other: a full check)")
    ap.add_argument("--github-output", help="append the key=value lines to this file")
    a = ap.parse_args(argv)
    skip, reason, rotation = decide(a.tag, a.head)
    lines = [
        f"skip={'true' if skip else 'false'}",
        f"reason={reason}",
        f"rotation={'' if rotation is None else rotation}",
    ]
    print("\n".join(lines))
    if a.github_output:
        with Path(a.github_output).open("a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
