#!/usr/bin/env python3
"""Rebuild fasttrack/ci/test-durations.json (seconds per test file) for fasttrack/ci_shard.py.

The unit shards of fasttrack-pr.yml upload junit XML (artifact ``junit-unit-<shard>``). Refresh
the file OCCASIONALLY (when shards drift apart by more than ~1.3x), never per branch, so it does
not become a new merge-conflict file:

    python fasttrack/bin/update_test_durations.py --run <run id> [<run id> ...] --write
    python fasttrack/bin/update_test_durations.py --junit a.xml b.xml --write   # local files

``--run`` downloads the run's ``junit-unit-*`` artifacts (fasttrack-pr.yml or fasttrack-gate.yml, both
upload them) with GITHUB_TOKEN (or ``gh auth token``) through the REST API. Give several green runs
and each file gets the mean over them. Files the junit does not mention keep their old figure. Without ``--write``
the new JSON is printed. Stdlib only.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DURATIONS = ROOT / "fasttrack" / "ci" / "test-durations.json"
sys.path.insert(0, str(ROOT / "fasttrack"))
from github_repo import resolve_repo  # noqa: E402

REPO = resolve_repo()  # default for importers; main() re-resolves with --repo


def _file_for(classname: str, known: set[str]) -> str | None:
    parts = classname.split(".")
    for end in range(len(parts), 0, -1):
        cand = "/".join(parts[:end]) + ".py"
        if cand in known:
            return cand
    return None


def durations_from_junit(junit_paths: list[Path], known_files: list[str]) -> dict[str, float]:
    """Sum of testcase seconds per known test file found in the junit files."""
    known = set(known_files)
    out: dict[str, float] = {}
    for path in junit_paths:
        for case in ET.parse(path).getroot().iter("testcase"):
            f = _file_for(case.get("classname", ""), known)
            if f:
                out[f] = round(out.get(f, 0.0) + float(case.get("time", 0) or 0), 3)
    return out


def average_durations(runs: list[dict[str, float]]) -> dict[str, float]:
    """Mean seconds per file over the runs that measured it (one noisy run must not skew a shard)."""
    seen: dict[str, list[float]] = {}
    for run in runs:
        for name, secs in run.items():
            seen.setdefault(name, []).append(secs)
    return {name: round(sum(v) / len(v), 3) for name, v in seen.items()}


def _token() -> str:
    tok = os.environ.get("GITHUB_TOKEN", "")
    if not tok:
        tok = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True).stdout.strip()
    if not tok:
        raise SystemExit("no GitHub token (set GITHUB_TOKEN or log in with gh)")
    return tok


def _get(url: str, tok: str) -> bytes:
    """GET via curl (as fasttrack/state.py does); curl drops the header on the cross-host redirect."""
    cmd = ["curl", "-sSfL", "-H", f"Authorization: Bearer {tok}", url]
    out = subprocess.run(cmd, capture_output=True, timeout=300)
    if out.returncode != 0:
        raise SystemExit(f"GET {url}: {out.stderr.decode()[:200]}")
    return out.stdout


def junit_from_run(run_id: int, dest: Path, repo: str | None = None) -> list[Path]:
    tok = _token()
    api = (
        f"https://api.github.com/repos/{repo or REPO}/actions/runs/{run_id}/artifacts?per_page=100"
    )
    arts = json.loads(_get(api, tok))["artifacts"]
    paths: list[Path] = []
    for art in arts:
        if not art["name"].startswith("junit-unit-"):
            continue
        blob = _get(art["archive_download_url"], tok)
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            for name in z.namelist():
                target = dest / f"{art['name']}-{Path(name).name}"
                target.write_bytes(z.read(name))
                paths.append(target)
    if not paths:
        raise SystemExit(f"run {run_id} has no junit-unit-* artifacts")
    return paths


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument(
        "--run", nargs="+", type=int, help="run id(s) (pr or gate) to read junit artifacts from"
    )
    p.add_argument("--junit", nargs="+", type=Path, help="local junit XML files")
    p.add_argument(
        "--repo", help="GitHub owner/name (default: env JULI_GITHUB_REPO, GITHUB_REPOSITORY)"
    )
    p.add_argument("--write", action="store_true", help=f"write {DURATIONS.relative_to(ROOT)}")
    a = p.parse_args(argv)
    try:
        repo = resolve_repo(a.repo)
    except ValueError as exc:
        p.error(str(exc))
    if bool(a.run) == bool(a.junit):
        p.error("give exactly one of --run or --junit")
    known = sorted(
        str(f.relative_to(ROOT)) for d in ("tests",) for f in (ROOT / d).rglob("test_*.py")
    )
    if a.run:
        import tempfile

        measured = []
        for run_id in a.run:
            with tempfile.TemporaryDirectory() as tmp:
                measured.append(
                    durations_from_junit(junit_from_run(run_id, Path(tmp), repo), known)
                )
        fresh = average_durations(measured)
        source = "mean of junit of runs " + ", ".join(str(r) for r in a.run)
    else:
        fresh = durations_from_junit(a.junit, known)
        source = "junit " + ", ".join(x.name for x in a.junit)
    try:
        old = json.loads(DURATIONS.read_text()).get("files", {})
    except (OSError, ValueError):
        old = {}
    files = {k: v for k, v in {**old, **fresh}.items() if k in set(known)}
    doc = {
        "source": f"{source} ({len(fresh)} files measured, rest kept)",
        "generated": date.today().isoformat(),
        "files": dict(sorted(files.items())),
    }
    text = json.dumps(doc, indent=1) + "\n"
    if a.write:
        DURATIONS.write_text(text, encoding="utf-8")
        print(f"wrote {DURATIONS} ({len(files)} files)")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
