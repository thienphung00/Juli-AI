"""Find names that must not appear in this public repo, from their sha256 hashes only (D340).

The names themselves live in a local list outside the repo; the repo holds only
``tests/fixtures/public_repo_name_hashes.txt`` (sha256 of each lowercase name, and of each
word of a multi-word name). Text is cut into word tokens, each token is lower-cased and
hashed, and a token whose hash is listed is a hit.

Tokenizing: split on every character that is not a letter or digit (so ``_``, ``-``, ``.``
and ``/`` separate words), then split ASCII runs again at camelCase and letter/digit
boundaries (``FooBarConfig`` -> foo, bar, config; ``FOO02`` -> foo, 02). Whole Unicode
words are hashed too, so a non-ASCII name is still caught.

Known blind spot (accepted by the owner, W50c B9): a name glued into an all-lowercase or
all-uppercase compound with no boundary (``xyzNAMEabc``) is not caught.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from collections.abc import Iterable, Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HASHES_FILE = ROOT / "tests/fixtures/public_repo_name_hashes.txt"

_WORD = re.compile(r"[^\W_]+")
_ASCII_PIECE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+")


def load_hashes(path: Path = HASHES_FILE) -> frozenset[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return frozenset(s.strip().lower() for s in lines if s.strip() and not s.startswith("#"))


def sha(token: str) -> str:
    return hashlib.sha256(token.lower().encode("utf-8")).hexdigest()


def tokens(text: str) -> set[str]:
    """Every lower-cased word token of ``text`` (whole words plus camel/digit pieces)."""
    out: set[str] = set()
    for word in _WORD.findall(text):
        out.add(word.lower())
        out.update(piece.lower() for piece in _ASCII_PIECE.findall(word))
    return out


def has_hit(text: str, hashes: frozenset[str]) -> bool:
    return any(sha(t) in hashes for t in tokens(text))


def line_hits(text: str, hashes: frozenset[str]) -> Iterator[int]:
    """1-based numbers of the lines holding a listed token."""
    for number, line in enumerate(text.splitlines(), start=1):
        if has_hit(line, hashes):
            yield number


def tracked_paths(root: Path = ROOT) -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True
    ).stdout
    return [p for p in out.decode("utf-8").split("\0") if p]


def _read(root: Path, rel: str) -> bytes | None:
    path = root / rel
    if path.is_file():
        return path.read_bytes()
    if path.exists():  # a directory (submodule) or socket: nothing to scan
        return None
    # Not checked out (sparse worktree): read the index blob.
    shown = subprocess.run(["git", "show", f":{rel}"], cwd=root, capture_output=True)
    return shown.stdout if shown.returncode == 0 else None


def as_text(data: bytes) -> str | None:
    """Decoded text, or None for a binary file (NUL in the first 8 KB or not UTF-8)."""
    if b"\0" in data[:8192]:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def find_hits(paths: Iterable[str], hashes: frozenset[str], root: Path = ROOT) -> list[str]:
    """``path`` for a hit in a file name, ``path:line`` for a hit in a text file's content."""
    hits: list[str] = []
    for rel in paths:
        if has_hit(rel, hashes):
            hits.append(rel)
        data = _read(root, rel)
        if data is None:
            continue
        text = as_text(data)
        if text is None or not has_hit(text, hashes):
            continue
        hits.extend(f"{rel}:{n}" for n in line_hits(text, hashes))
    return hits
