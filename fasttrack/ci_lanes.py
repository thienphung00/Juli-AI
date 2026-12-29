#!/usr/bin/env python3
"""fasttrack/ci_lanes.py: which lanes of the full gate (fasttrack-gate.yml) could fail on this diff.

Lanes decided here: ``frontend`` (pnpm checks), ``unit`` (tests/unit + tests/domains shards) and
``check`` (fasttrack/check.sh shards). ``heads`` and ``static`` always run. A lane is skipped only
when every changed path is known and none of them is an input of that lane; an unknown path, an
empty diff or a failed git call runs everything. Rules, per path:

  docs        docs/** and root *.md that no Python test or script names: no lane
  ui-only     apps/connector/**: frontend only
  ui-pinned   apps/demo, apps/landing, packages/**, root pnpm files: frontend + check (Python tests in
              tests/web_owned scan these trees); not unit
  backend     backend/, tests/, fasttrack/, infra/, scripts/, eval/, contracts/, migrations, python
              dependency files: unit + check
  contracts   packages/contracts/: frontend + unit + check (Python<->TS contract tests)
  anything else (.github/, ios/, an unlisted root file): every lane

Usage:
  ci_lanes.py classify --base REF --head REF [--github-output FILE]
  ci_lanes.py verdict   (env: CLASSIFY_RESULT, LANE_*_RESULT, LANE_*_DECISION, LANE_*_REASON,
                         HEADS_RESULT, STATIC_RESULT); exit 0 = gate passed, writes JSON to stdout
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Iterable

LANES = ("frontend", "unit", "check")
ALWAYS = ("heads", "static")
ROOT = Path(__file__).resolve().parents[1]

BACKEND_PREFIXES = (
    "backend/", "tests/", "fasttrack/", "infra/", "scripts/", "eval/", "contracts/",
)  # fmt: skip
BACKEND_FILES = (
    "alembic.ini", "pytest.ini", "ruff.toml", "requirements.txt", "architecture.toml",
    "pyproject.toml", "constraints.txt", "conftest.py",
)  # fmt: skip
CONTRACTS_PREFIX = "packages/contracts/"
UI_ONLY_PREFIXES = ("apps/connector/",)
UI_PINNED_PREFIXES = ("apps/", "packages/")
UI_PINNED_FILES = (
    "package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "turbo.json", ".nvmrc", "skills-lock.json",
)  # fmt: skip
CORPUS_DIRS = ("tests", "fasttrack", "backend/src", "scripts", "infra", ".github")
CORPUS_SUFFIXES = (".py", ".sh", ".yml", ".yaml", ".toml")


def _corpus(root: Path = ROOT) -> str:
    parts: list[str] = []
    for d in CORPUS_DIRS:
        for p in (root / d).rglob("*"):
            if p.is_file() and p.suffix in CORPUS_SUFFIXES and "node_modules" not in p.parts:
                try:
                    parts.append(p.read_text(encoding="utf-8", errors="ignore"))
                except OSError:
                    continue
    return "\n".join(parts)


def is_inert_doc(path: str, corpus: str) -> bool:
    """A doc is inert when it is under docs/ (any type) or a root *.md AND no Python test or script
    names it: not its path, not a directory above it below docs/, not its file name or any
    directory name as a quoted string or path piece (tests build docs paths in pieces)."""
    parts = path.split("/")
    if parts[0] == "docs" and len(parts) > 1:
        pass
    elif len(parts) == 1 and path.endswith(".md"):
        pass
    else:
        return False
    needles = {path, parts[-1]}
    needles.update("/".join(parts[:i]) for i in range(2, len(parts)))
    for name in parts[1:] if parts[0] == "docs" else parts:
        needles.update({f'"{name}"', f"'{name}'", f"/{name}"})
    return not any(n in corpus for n in needles)


def classify_path(path: str, corpus: str) -> tuple[set[str], str] | None:
    """(lanes this path feeds, label), or None for an unknown path (run everything)."""
    if is_inert_doc(path, corpus):
        return set(), "docs"
    if path.startswith(CONTRACTS_PREFIX):
        return {"frontend", "unit", "check"}, "contracts"
    if (
        path.startswith(BACKEND_PREFIXES)
        or path in BACKEND_FILES
        or path.endswith(("pyproject.toml", "constraints.txt", "requirements.txt"))
    ):
        return {"unit", "check"}, "backend"
    if path.startswith(UI_ONLY_PREFIXES):
        return {"frontend"}, "ui-only"
    if path.startswith(UI_PINNED_PREFIXES) or path in UI_PINNED_FILES:
        return {"frontend", "check"}, "ui-pinned"
    return None


def classify(paths: Iterable[str], corpus: str | None = None) -> dict[str, tuple[str, str]]:
    """{lane: ("run"|"skip", reason)} for the changed paths. Empty input or any unknown path runs
    every lane."""
    names = sorted({p for p in paths if p})
    if not names:
        return {lane: ("run", "no changed paths found: running everything") for lane in LANES}
    text = _corpus() if corpus is None else corpus
    needed: dict[str, list[str]] = {lane: [] for lane in LANES}
    for p in names:
        got = classify_path(p, text)
        if got is None:
            return {lane: ("run", f"unknown path {p}: running everything") for lane in LANES}
        lanes, label = got
        for lane in lanes:
            needed[lane].append(f"{p} ({label})")
    out: dict[str, tuple[str, str]] = {}
    for lane in LANES:
        if needed[lane]:
            out[lane] = (
                "run",
                f"{len(needed[lane])} changed path(s) feed it, e.g. {needed[lane][0]}",
            )
        else:
            out[lane] = ("skip", f"skipped, no change feeds it ({len(names)} changed path(s))")
    return out


def changed_paths(base: str, head: str) -> list[str] | None:
    """Names changed on head since it left base (three-dot, --no-renames so a rename lists both
    sides); None when git fails."""
    cmd = ["git", "diff", "--name-only", "--no-renames", "-z", f"{base}...{head}"]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        return None
    return [p for p in res.stdout.split("\0") if p]


def decide(base: str, head: str) -> dict[str, tuple[str, str]]:
    paths = changed_paths(base, head)
    if paths is None:
        return {lane: ("run", "git diff failed: running everything") for lane in LANES}
    return classify(paths)


def verdict(env: dict[str, str]) -> tuple[bool, dict[str, object]]:
    """The gate's verdict. A lane counts when it succeeded, or when it was skipped AND the classify
    job succeeded AND decided skip for it. Any other state (skipped without that decision, failed,
    cancelled, empty) fails the gate."""
    problems: list[str] = []
    lanes: dict[str, dict[str, str]] = {}
    classify_ok = env.get("CLASSIFY_RESULT") == "success"
    for job in ALWAYS:
        res = env.get(f"{job.upper()}_RESULT", "")
        lanes[job] = {"result": res}
        if res != "success":
            problems.append(f"{job}: {res or 'no result'}")
    for lane in LANES:
        res = env.get(f"LANE_{lane.upper()}_RESULT", "")
        decision = env.get(f"LANE_{lane.upper()}_DECISION", "")
        reason = env.get(f"LANE_{lane.upper()}_REASON", "")
        entry = {"result": res, "decision": decision, "reason": reason}
        if res == "success":
            pass
        elif res == "skipped" and classify_ok and decision == "skip" and reason:
            entry["decided_by"] = "classifier"
        else:
            problems.append(f"{lane}: {res or 'no result'} (decision {decision or 'none'})")
        lanes[lane] = entry
    return not problems, {"lanes": lanes, "problems": problems}


def _main_classify(a: argparse.Namespace) -> int:
    decisions = decide(a.base, a.head)
    lines = []
    for lane, (what, why) in decisions.items():
        lines.append(f"{lane}={what}")
        lines.append(f"reason_{lane}={why}")
        print(f"{lane}: {what} ({why})")
    if a.github_output:
        with Path(a.github_output).open("a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("classify")
    c.add_argument("--base", required=True)
    c.add_argument("--head", default="HEAD")
    c.add_argument("--github-output")
    sub.add_parser("verdict")
    a = p.parse_args(argv)
    if a.cmd == "classify":
        return _main_classify(a)
    ok, rec = verdict(dict(os.environ))
    print(json.dumps(rec, sort_keys=True))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
