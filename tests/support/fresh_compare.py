"""Fast-failing comparison of a committed generated file against a fresh render.

A bare ``assert committed == rendered`` on two huge strings makes pytest's assertion rewrite
build a difflib.ndiff of both. When the two differ inside one very long line (the architecture
page keeps its data on one ~600 KB line, ``const D={...}``) and pytest cannot trim the common
head and tail (a length change, or ``-v``), ndiff's character-level intraline diff on that line
effectively never finishes (180-900 s hangs, pytest-timeout kills, xdist "node down"). Tests
compare ``digest()`` values instead and build the failure text with ``stale_message()``; the
``assert`` stays in the test body:

    assert fc.digest(committed) == fc.digest(rendered), fc.stale_message(
        path, committed, rendered, REGEN
    )
"""

from __future__ import annotations

import hashlib

EXCERPT = 200
CONTEXT = 40  # characters shown before the first differing column of a long line


def digest(text: str) -> str:
    """sha256 plus length: a short string pytest can compare without a costly diff."""
    data = text.encode("utf-8")
    return f"sha256:{hashlib.sha256(data).hexdigest()}:len={len(data)}"


def _text_and_ending(line: str) -> tuple[str, str]:
    """Split one ``splitlines(keepends=True)`` item into its text and its line ending."""
    text = line.splitlines()[0] if line else ""
    return text, line[len(text) :]


def first_difference(committed: str, rendered: str) -> tuple[int, str, str, str]:
    """(1-based line, committed line, rendered line, note) of the first difference.

    ``note`` is "" when the line texts differ, "line endings differ" when only a line ending
    differs (CRLF vs LF, ...), "trailing newline differs" when only the final newline is
    missing on one side. Equal inputs give (0, "", "", "").
    """
    left = committed.splitlines(keepends=True)
    right = rendered.splitlines(keepends=True)
    for number in range(max(len(left), len(right))):
        a = left[number] if number < len(left) else None
        b = right[number] if number < len(right) else None
        if a == b:
            continue
        if a is None or b is None:
            a_text = "<end of file>" if a is None else _text_and_ending(a)[0]
            b_text = "<end of file>" if b is None else _text_and_ending(b)[0]
            return number + 1, a_text, b_text, ""
        (a_text, a_end), (b_text, b_end) = _text_and_ending(a), _text_and_ending(b)
        if a_text != b_text:
            return number + 1, a_text, b_text, ""
        last = number == len(left) - 1 == len(right) - 1
        trailing = last and "" in (a_end, b_end)
        note = "trailing newline differs" if trailing else "line endings differ"
        return number + 1, a, b, note
    return 0, "", "", ""


def _excerpt(a: str, b: str) -> tuple[int, str, str]:
    """(1-based first differing column, excerpt of a, excerpt of b), each at most EXCERPT long."""
    column = next((i for i, (x, y) in enumerate(zip(a, b, strict=False)) if x != y), None)
    if column is None:
        column = min(len(a), len(b))
    start = max(0, column - CONTEXT)
    return column + 1, a[start : start + EXCERPT], b[start : start + EXCERPT]


def stale_message(path: str, committed: str, rendered: str, regenerate: str) -> str:
    """A short failure text: path, both lengths, first difference, regenerate command."""
    line, a, b, note = first_difference(committed, rendered)
    column, a_part, b_part = _excerpt(a, b)
    where = f"line {line}, column {column}" + (f" ({note})" if note else "")
    return (
        f"{path} is stale (committed {len(committed)} chars, fresh render {len(rendered)} chars). "
        f"First difference at {where}:\n"
        f"  committed: {a_part!r}\n"
        f"  fresh:     {b_part!r}\n"
        f"Regenerate: {regenerate}"
    )
