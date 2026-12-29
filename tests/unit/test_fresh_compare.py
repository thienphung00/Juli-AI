"""A stale generated page must fail fast with a short message (never an ndiff of two pages).

The slow kind of difference, measured (t4 v2 report): one edit inside the page's ~600 KB data
line (``const D={...}``) that changes the length. pytest trims a common head and tail only when
the lengths are equal, so a bare ``==`` hands ndiff the rest of that line and its
character-level intraline diff did not finish in 30 s. Three edited short lines, many edited
lines, or a same-length edit inside the data line each failed in well under 1 s.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from tests.support import fresh_compare as fc

REPO = Path(__file__).resolve().parents[2]
PAGE = REPO / "docs" / "architecture" / "generated" / "index.html"
REGEN = "python3 scripts/arch/extract.py && python3 scripts/arch/render.py"
NEW_TABLE = "stale_new_table"


def _stale(fresh: str) -> tuple[str, int]:
    """The real page with one realistic edit inside its data line: a job reads one more table.

    Returns the stale page and the 1-based number of the edited line.
    """
    lines = fresh.split("\n")
    data = max(range(len(lines)), key=lambda i: len(lines[i]))
    assert lines[data].startswith("const D=") and len(lines[data]) > 100_000, (
        "the page no longer keeps its data on one long line; this check needs that shape"
    )
    anchor = '"reads": ["'
    at = lines[data].index(anchor) + len(anchor)
    lines[data] = f'{lines[data][:at]}{NEW_TABLE}", "{lines[data][at:]}'
    return "\n".join(lines), data + 1


def test_a_stale_full_size_page_fails_fast_with_a_short_message() -> None:
    fresh = PAGE.read_text(encoding="utf-8")
    committed, line = _stale(fresh)
    assert len(committed) != len(fresh), "the edit must change the length (pytest's slow case)"
    started = time.monotonic()
    with pytest.raises(AssertionError) as caught:
        assert fc.digest(committed) == fc.digest(fresh), fc.stale_message(
            "docs/architecture/generated/index.html", committed, fresh, REGEN
        )
    elapsed = time.monotonic() - started
    message = str(caught.value)
    assert elapsed < 5, f"the stale-page failure took {elapsed:.1f}s"
    assert "docs/architecture/generated/index.html is stale" in message
    assert f"committed {len(committed)} chars" in message
    assert f"fresh render {len(fresh)} chars" in message
    assert f"First difference at line {line}, column " in message
    assert NEW_TABLE in message, "the excerpt must show the edit, not the line's first chars"
    assert REGEN in message
    assert len(message) < 2_000, "the message must stay short, not carry the pages"


def test_the_digest_is_short_and_never_the_text_itself() -> None:
    fresh = PAGE.read_text(encoding="utf-8")
    assert len(fc.digest(fresh)) < 100
    assert fc.digest(fresh) == fc.digest(fresh + "")


def test_the_excerpt_is_capped_and_a_missing_tail_is_named() -> None:
    long_line = "x" * 1000
    message = fc.stale_message("f.txt", "a\n" + long_line, "a\n", "regen-cmd")
    assert "line 2," in message and "<end of file>" in message
    assert "x" * (fc.EXCERPT + 1) not in message
    assert "regen-cmd" in message


def test_the_digest_includes_the_length_so_a_prefix_differs() -> None:
    assert fc.digest("abc") != fc.digest("abc\n")


def test_crlf_only_difference_names_the_line_and_the_line_endings() -> None:
    assert fc.first_difference("a\nb\r\nc\n", "a\nb\nc\n") == (
        2,
        "b\r\n",
        "b\n",
        "line endings differ",
    )
    message = fc.stale_message("f.txt", "a\nb\r\nc\n", "a\nb\nc\n", "regen-cmd")
    assert "line 2, column 2 (line endings differ)" in message
    assert "line 0" not in message


def test_a_missing_final_newline_names_the_last_line() -> None:
    assert fc.first_difference("a\nb", "a\nb\n") == (2, "b", "b\n", "trailing newline differs")
    message = fc.stale_message("f.txt", "a\nb", "a\nb\n", "regen-cmd")
    assert "line 2, column 2 (trailing newline differs)" in message
    assert "line 0" not in message


def test_equal_texts_have_no_difference() -> None:
    assert fc.first_difference("a\nb\n", "a\nb\n") == (0, "", "", "")
