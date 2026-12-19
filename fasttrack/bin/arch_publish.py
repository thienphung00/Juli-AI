#!/usr/bin/env python3
"""fasttrack/bin/arch_publish.py status|stage|record — keep the architecture page current (ETL-V6).

The page is the claude.ai artifact "Juli Architecture". It is PUBLIC (D512: anyone with the
link can read it), so the file is name-checked before it is staged. Only a Claude session with
the claude-artifacts tools can publish, so this tool has no network code: it finds out whether
the page is behind, stages the deploy-branch file, and records the result.

  status                       regen sha = last commit on the deploy branch that changed
                               docs/architecture/generated/index.html. Print `CURRENT <sha>`
                               (exit 0) or `STALE published=<sha|none> regen=<sha>` (exit 1).
                               The published sha is the state fact `arch_page_published`
                               ("<sha> <version>"), read-only.
  stage                        write the deploy-branch blob (never the working tree) to
                               $JULI_WORK_DIR/_tools/arch-publish/<sha12>/index.html after the
                               public-repo name check (exit 1 on a hit). Print slug, path, label.
  record <sha> --version V     store "<sha> <V>" in the fact; refuses a sha that is not the
                               current regen sha.

Cost: none (git and state.py subprocesses, no network, no LLM).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "fasttrack"))
sys.path.insert(0, str(ROOT))
import paths  # noqa: E402

DEPLOY_REF = "origin/fasttrack/optimize-product"
PAGE_PATH = "docs/architecture/generated/index.html"
ARTIFACT_SLUG = "c1f35306-13cb-4695-b68c-4eb92849f44e"
ARTIFACT_TITLE = "Juli Architecture"
FACT_KEY = "arch_page_published"

Runner = Callable[[list[str]], str]


class PublishError(Exception):
    """A refusal the CLI prints and turns into exit 1."""


def run_cmd(argv: list[str]) -> str:
    done = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise PublishError(f"{' '.join(argv[:3])} failed: {done.stderr.strip()[:200]}")
    return done.stdout


def regen_sha(ref: str = DEPLOY_REF, runner: Runner = run_cmd) -> str:
    sha = runner(["git", "log", "-1", "--format=%H", ref, "--", PAGE_PATH]).strip()
    if not sha:
        raise PublishError(f"no commit on {ref} changed {PAGE_PATH}")
    return sha


def published(runner: Runner = run_cmd) -> tuple[str, str] | None:
    """(sha, version) from the state fact, or None when it was never recorded."""
    shown = json.loads(runner([sys.executable, "fasttrack/state.py", "--json", "show"]))
    value = str(shown.get("facts", {}).get(FACT_KEY, {}).get("value", "")).split()
    if not value:
        return None
    return value[0], " ".join(value[1:])


def status(ref: str = DEPLOY_REF, runner: Runner = run_cmd) -> tuple[bool, str, str | None]:
    """(is_current, regen sha, published sha or None)."""
    regen = regen_sha(ref, runner)
    pub = published(runner)
    pub_sha = pub[0] if pub else None
    return pub_sha == regen, regen, pub_sha


def stage(ref: str = DEPLOY_REF, runner: Runner = run_cmd, work: Path | None = None) -> Path:
    """Stage the deploy-branch file. Raises PublishError if it carries a listed name."""
    from tests.support import public_repo_names as names

    sha = regen_sha(ref, runner)
    text = runner(["git", "show", f"{sha}:{PAGE_PATH}"])
    if names.has_hit(text, names.load_hashes()):
        raise PublishError(f"REFUSED {PAGE_PATH}@{sha[:12]} contains a listed client name")
    out = (work or paths.tool_dir("arch-publish")) / sha[:12] / "index.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    return out


def record(
    sha: str, version: str, *, session: str, ref: str = DEPLOY_REF, runner: Runner = run_cmd
) -> None:
    regen = regen_sha(ref, runner)
    if sha != regen:
        raise PublishError(f"REFUSED {sha[:12]} is not the current regen sha {regen[:12]}")
    runner(
        [sys.executable, "fasttrack/state.py", "fact", FACT_KEY, f"{sha} {version}"]
        + ["--session", session]
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--ref", default=DEPLOY_REF)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("stage")
    rec = sub.add_parser("record")
    rec.add_argument("sha")
    rec.add_argument("--version", required=True)
    rec.add_argument("--session", default=os.environ.get("JULI_SESSION", "arch-publish"))
    a = ap.parse_args(argv)
    try:
        if a.cmd == "status":
            current, regen, pub = status(a.ref)
            line = (
                f"CURRENT {regen}" if current else f"STALE published={pub or 'none'} regen={regen}"
            )
            payload = {"current": current, "regen": regen, "published": pub}
            code = 0 if current else 1
        elif a.cmd == "stage":
            path = stage(a.ref)
            label = f"regen {path.parent.name}"
            line = f"slug={ARTIFACT_SLUG}\npath={path}\nlabel={label}"
            payload = {"slug": ARTIFACT_SLUG, "path": str(path), "label": label}
            code = 0
        else:
            record(a.sha, a.version, session=a.session, ref=a.ref)
            line, payload, code = f"RECORDED {a.sha} {a.version}", {"recorded": a.sha}, 0
    except PublishError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(payload) if a.json else line)
    return code


if __name__ == "__main__":
    sys.exit(main())
