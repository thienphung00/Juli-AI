"""Fast-failing comparison of a committed generated file against a fresh render.

A bare ``assert committed == rendered`` on two huge strings makes pytest's assertion rewrite
build a difflib.ndiff of both, which effectively never finishes on a stale page (180-900 s
hangs, pytest-timeout kills, xdist "node down"). Tests compare ``digest()`` values instead and
build the failure text with ``stale_message()``; the ``assert`` stays in the test body:

    assert fc.digest(committed) == fc.digest(rendered), fc.stale_message(
        path, committed, rendered, REGEN
    )
"""

from __future__ import annotations

import hashlib

EXCERPT = 200


def digest(text: str) -> str:
    """sha256 plus length: a short string pytest can compare without a costly diff."""
    data = text.encode("utf-8")
    return f"sha256:{hashlib.sha256(data).hexdigest()}:len={len(data)}"


def first_difference(committed: str, rendered: str) -> tuple[int, str, str]:
    """(1-based line number, committed line, rendered line) of the first differing line."""
    left, right = committed.splitlines(), rendered.splitlines()
    for number in range(max(len(left), len(right))):
        a = left[number] if number < len(left) else "<end of file>"
        b = right[number] if number < len(right) else "<end of file>"
        if a != b:
            return number + 1, a, b
    return 0, "", ""  # same lines, differing only in line endings / final newline


def stale_message(path: str, committed: str, rendered: str, regenerate: str) -> str:
    """A short failure text: path, both lengths, first differing line, regenerate command."""
    line, a, b = first_difference(committed, rendered)
    return (
        f"{path} is stale (committed {len(committed)} chars, fresh render {len(rendered)} chars). "
        f"First difference at line {line}:\n"
        f"  committed: {a[:EXCERPT]!r}\n"
        f"  fresh:     {b[:EXCERPT]!r}\n"
        f"Regenerate: {regenerate}"
    )
