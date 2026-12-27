"""Read fasttrack/guard_tests.txt, the one definition of the tree-wide guard tests.

Usage: ``python fasttrack/guard_list.py static|db|all [N M]`` prints one pytest node id per
line. With ``N M`` only shard N of M of the static entries is printed (every entry in exactly
one shard, packed by fasttrack/ci_shard.py), so the shards together run the whole list.

The file has whole-line ``#`` comments, blank lines and one marker line, ``# [db]``: entries
before it are static (no database), entries after it need Postgres.
"""

from __future__ import annotations

import sys
from pathlib import Path

LIST = Path(__file__).resolve().parent / "guard_tests.txt"
DB_MARKER = "# [db]"


def read(path: Path | None = None, root: Path | None = None) -> tuple[list[str], list[str]]:
    """The (static, db) entries of the list, in file order.

    Raises ValueError for a second ``# [db]`` marker, an entry with whitespace, or an entry whose
    file does not exist under ``root`` (default: the repo root).
    """
    base = root or LIST.parent.parent
    static: list[str] = []
    db: list[str] = []
    target = static
    seen_marker = False
    for raw in (path or LIST).read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line == DB_MARKER:
            if seen_marker:
                raise ValueError("a second '# [db]' marker")
            seen_marker = True
            target = db
        elif line and not line.startswith("#"):
            if any(ch.isspace() for ch in line):
                raise ValueError(f"guard entry with whitespace: {line!r}")
            if not (base / line.split("::")[0]).is_file():
                raise ValueError(f"guard entry whose file does not exist: {line!r}")
            target.append(line)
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
