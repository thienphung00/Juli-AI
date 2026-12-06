"""Split a list of test files into M shards of similar run time; print shard N's files.

Usage: ``python fasttrack/ci_shard.py N M [--durations FILE] < files.txt`` (1 <= N <= M).
Every input file lands in exactly one shard (the union of shards 1..M is the input, no file
twice), so a sharded gate runs the same tests as an unsharded one.

Balance (deterministic: the same input gives the same split, on any machine):

* durations mode (default when ``fasttrack/ci/test-durations.json`` exists and has files):
  greedy longest-first bin packing over the recorded seconds per file; a file with no record
  gets the median of the recorded ones.
* size mode (fallback): the same packing over file size in bytes.

The durations file is refreshed occasionally, never per branch, with
``fasttrack/bin/update_test_durations.py`` (documented there).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

DURATIONS_PATH = Path(__file__).resolve().parent / "ci" / "test-durations.json"


def load_durations(path: Path | None = None) -> dict[str, float]:
    """Seconds per test file from the durations file; empty when absent or malformed."""
    p = path or DURATIONS_PATH
    try:
        files = json.loads(p.read_text(encoding="utf-8")).get("files", {})
        return {k: float(v) for k, v in files.items()}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def median_duration(durations: dict[str, float]) -> float:
    vals = sorted(durations.values())
    if not vals:
        return 1.0
    mid = len(vals) // 2
    return vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2


def _pack(weighted: list[tuple[float, str]], m: int) -> list[list[str]]:
    ordered = sorted(weighted, key=lambda item: (-item[0], item[1]))
    bins: list[list[str]] = [[] for _ in range(m)]
    loads = [0.0] * m
    for weight, path in ordered:
        k = min(range(m), key=lambda i: (loads[i], i))
        bins[k].append(path)
        loads[k] += max(weight, 1e-9)
    return [sorted(b) for b in bins]


def shards_by_duration(paths: list[str], m: int, durations: dict[str, float]) -> list[list[str]]:
    """The M shards of ``paths`` packed by recorded seconds (unknown files get the median)."""
    unique = sorted({p.strip() for p in paths if p.strip()})
    fallback = median_duration(durations)
    return _pack([(durations.get(p, fallback), p) for p in unique], m)


def shards(
    paths: list[str], m: int, durations_path: Path | None = None
) -> list[list[str]]:
    """The M shards of ``paths``: by recorded duration when a durations file exists, else size."""
    durations = load_durations(durations_path)
    if durations:
        return shards_by_duration(paths, m, durations)
    unique = sorted({p.strip() for p in paths if p.strip()})
    return _pack([(float(os.path.getsize(p)) if os.path.exists(p) else 0.0, p) for p in unique], m)


def main(argv: list[str]) -> int:
    args = list(argv[1:])
    durations_path: Path | None = None
    if "--durations" in args:
        i = args.index("--durations")
        if i + 1 >= len(args):
            print("--durations needs a file", file=sys.stderr)
            return 2
        durations_path = Path(args[i + 1])
        del args[i : i + 2]
    if len(args) != 2:
        print("usage: ci_shard.py N M [--durations FILE] < files", file=sys.stderr)
        return 2
    n, m = int(args[0]), int(args[1])
    if not 1 <= n <= m:
        print(f"shard {n} of {m} is out of range", file=sys.stderr)
        return 2
    for path in shards(sys.stdin.read().splitlines(), m, durations_path)[n - 1]:
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
