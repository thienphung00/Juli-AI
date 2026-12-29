"""Read the tree-wide guard tests: fasttrack/guard_tests.txt (static) and guard_db_tests.txt (db).

Usage: ``python fasttrack/guard_list.py static|db|all [N M]`` prints one pytest node id per
line. With ``N M`` only shard N of M of the static entries is printed (every entry in exactly
one shard, packed by fasttrack/ci_shard.py), so the shards together run the whole list.

Two files, one format: whole-line ``#`` comments, blank lines, one node id per line.
``guard_tests.txt`` holds the static entries (no database), run by the unconditional
``guards`` job of fasttrack-pr.yml; ``guard_db_tests.txt`` holds the entries that need
Postgres, run in the python job's shard 1. fasttrack/bin/prepush.sh reads the same two files.
"""

from __future__ import annotations

import sys
from pathlib import Path

LIST = Path(__file__).resolve().parent / "guard_tests.txt"
DB_LIST = Path(__file__).resolve().parent / "guard_db_tests.txt"


def read_one(path: Path, root: Path | None = None) -> list[str]:
    """The entries of one list file, in file order.

    Raises ValueError for an entry with whitespace or an entry whose file does not exist under
    ``root`` (default: the repo root).
    """
    base = root or LIST.parent.parent
    entries: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if any(ch.isspace() for ch in line):
            raise ValueError(f"guard entry with whitespace: {line!r}")
        if not (base / line.split("::")[0]).is_file():
            raise ValueError(f"guard entry whose file does not exist: {line!r}")
        entries.append(line)
    return entries


def read(
    path: Path | None = None, root: Path | None = None, db_path: Path | None = None
) -> tuple[list[str], list[str]]:
    """The (static, db) entries: ``path`` (default guard_tests.txt) and ``db_path`` (default
    guard_db_tests.txt next to ``path``).

    Raises ValueError for an entry listed in both files, plus the errors of ``read_one``.
    """
    static_path = path or LIST
    db_file = db_path or static_path.parent / DB_LIST.name
    static = read_one(static_path, root)
    db = read_one(db_file, root) if db_file.is_file() else []
    both = sorted(set(static) & set(db))
    if both:
        raise ValueError(f"guard entry in both the static and the db list: {both}")
    return static, db


def static_shards(entries: list[str], m: int) -> list[list[str]]:
    """The static entries split in M shards (by file, a node id follows its file's weight)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ci_shard

    files = sorted({e.split("::")[0] for e in entries})
    by_file = ci_shard.shards(files, m)
    return [[e for e in entries if e.split("::")[0] in set(group)] for group in by_file]


def main(argv: list[str]) -> int:
    if len(argv) not in (2, 4) or argv[1] not in ("static", "db", "all"):
        print("usage: guard_list.py static|db|all [N M]", file=sys.stderr)
        return 2
    static, db = read()
    if len(argv) == 4:
        n, m = int(argv[2]), int(argv[3])
        if argv[1] != "static" or not 1 <= n <= m:
            print("N M needs 'static' and 1 <= N <= M", file=sys.stderr)
            return 2
        chosen = static_shards(static, m)[n - 1]
    else:
        chosen = {"static": static, "db": db, "all": static + db}[argv[1]]
    for entry in chosen:
        print(entry)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
