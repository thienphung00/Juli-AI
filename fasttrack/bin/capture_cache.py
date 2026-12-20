#!/usr/bin/env python3
"""fasttrack/bin/capture_cache.py get|put <key> — reusable platform captures (W49 G4).

A PLATFORM acceptance row needs a real page capture or sandbox probe BEFORE the code. The
same Shopee / TikTok page is often needed by several slices, so captures are cached
OUTSIDE the repo (they can hold client data): <root>/<key-slug>/, root =
$JULI_CAPTURE_DIR or $JULI_WORK_DIR/_tools/captures (default ~/Juli-AI-v2/work). An entry that
exists only in the pre-C5 folder is still returned by `get` until it is moved.

  put <key> <file-or-dir>...   copy the files into the entry (mtimes are kept, so the entry
                               is as old as the capture) and stamp .meta.json
  get <key> [--max-days N]     print the entry's path and exit 0 if it is younger than N days
                               (default 14), else print nothing and exit 1

A cache hit's path is valid evidence for the PLATFORM row (`state.py ready` still checks
that it predates the slice's first commit). Cost: none (local files, no network, no LLM).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import paths  # noqa: E402

MAX_DAYS = 14
META = ".meta.json"


def cache_root() -> Path:
    env = os.environ.get("JULI_CAPTURE_DIR")
    return Path(env).expanduser() if env else paths.tool_dir("captures")


def slug(key: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", key.lower()).strip("-")
    if not s:
        raise ValueError("empty cache key")
    return s


def put(key: str, sources: list[Path], root: Path | None = None, now: float | None = None) -> Path:
    entry = (root or cache_root()) / slug(key)
    entry.mkdir(parents=True, exist_ok=True)
    for src in sources:
        dst = entry / src.name
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True, copy_function=shutil.copy2)
        else:
            shutil.copy2(src, dst)
    (entry / META).write_text(
        json.dumps({"key": key, "captured_at": now if now is not None else time.time()})
    )
    return entry


def _entries(key: str, root: Path | None) -> list[Path]:
    """The entry dirs holding a readable stamp, in lookup order: root, else the cache root, then
    the legacy dir (unless a root was named or JULI_CAPTURE_DIR is set)."""
    roots = [root] if root else [cache_root()]
    if not root and not os.environ.get("JULI_CAPTURE_DIR"):
        roots.append(paths.LEGACY_CAPTURES_DIR)
    out = []
    for r in roots:
        entry = r / slug(key)
        try:
            float(json.loads((entry / META).read_text())["captured_at"])
        except (OSError, ValueError, KeyError):
            continue
        out.append(entry)
    return out


def get(
    key: str, root: Path | None = None, now: float | None = None, max_days: float = MAX_DAYS
) -> Path | None:
    """The first entry younger than max_days. An expired entry in the first dir does not shadow
    a fresh one in the legacy dir (GAP capture-expired-shadow): the lookup falls through."""
    for entry in _entries(key, root):
        captured = float(json.loads((entry / META).read_text())["captured_at"])
        age_days = ((now if now is not None else time.time()) - captured) / 86400
        if 0 <= age_days < max_days:
            return entry
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("get")
    g.add_argument("key")
    g.add_argument("--max-days", type=float, default=MAX_DAYS)
    p = sub.add_parser("put")
    p.add_argument("key")
    p.add_argument("sources", nargs="+", type=Path)
    a = ap.parse_args(argv)
    if a.cmd == "put":
        missing = [s for s in a.sources if not s.exists()]
        if missing:
            print(f"REFUSED not found: {', '.join(map(str, missing))}", file=sys.stderr)
            return 1
        print(put(a.key, a.sources))
        return 0
    hit = get(a.key, max_days=a.max_days)
    if hit is None:
        return 1
    print(hit)
    return 0


if __name__ == "__main__":
    sys.exit(main())
