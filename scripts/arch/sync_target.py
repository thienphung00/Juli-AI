"""Copy the workspace target (design/architecture/target.toml) into the repo as a snapshot.

Usage: python scripts/arch/sync_target.py [--src <target.toml>] [--check]

The architecture extractor reads only the snapshot docs/architecture/generated/target.snapshot.toml,
so CI (which has no workspace repo) regenerates the same output. The snapshot is the source file
under one header line. --check exits 1 when the snapshot differs from the source, and exits 0 with a
note when the source is absent (CI). Stdlib only.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

HEADER = "# generated from design/architecture/target.toml, do not edit"
SNAPSHOT = "docs/architecture/generated/target.snapshot.toml"
SOURCE_REL = Path("design/architecture/target.toml")


def find_source(root: Path) -> Path | None:
    """The workspace file: the first ``design/architecture/target.toml`` above ``root``."""
    for parent in Path(root).resolve().parents:
        cand = parent / SOURCE_REL
        if cand.is_file():
            return cand
    return None


def render(src: Path) -> str:
    return HEADER + "\n" + Path(src).read_text(encoding="utf-8")


def sync(src: Path, dst: Path) -> None:
    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    Path(dst).write_text(render(src), encoding="utf-8")


def check(src: Path, dst: Path) -> int:
    if not Path(src).is_file():
        print(f"sync_target: workspace target {src} is absent, nothing to compare")
        return 0
    if not Path(dst).is_file() or Path(dst).read_text(encoding="utf-8") != render(src):
        print(f"sync_target: {dst} differs from {src}. Run: python scripts/arch/sync_target.py")
        return 1
    print("sync_target: snapshot matches the workspace target")
    return 0


def main() -> int:
    root = Path(__file__).resolve().parents[2]
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--src", default=None)
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    src = Path(a.src) if a.src else (find_source(root) or root / SOURCE_REL)
    dst = root / SNAPSHOT
    if a.check:
        return check(src, dst)
    if not src.is_file():
        print(f"sync_target: {src} not found", file=sys.stderr)
        return 2
    sync(src, dst)
    print(f"wrote {dst}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
