"""A stale generated page must fail fast with a short message (never an ndiff of two pages)."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from tests.support import fresh_compare as fc

REPO = Path(__file__).resolve().parents[2]
PAGE = REPO / "docs" / "architecture" / "generated" / "index.html"
REGEN = "python3 scripts/arch/extract.py && python3 scripts/arch/render.py"


def _stale(fresh: str) -> str:
    """The real page, full size, with a few lines changed in the middle."""
    lines = fresh.split("\n")
    mid = len(lines) // 2
    for i in range(mid, mid + 3):
        lines[i] = lines[i] + " STALE-EDIT-" + str(i)
    return "\n".join(lines)


def test_a_stale_full_size_page_fails_fast_with_a_short_message() -> None:
    fresh = PAGE.read_text(encoding="utf-8")
    assert len(fresh) > 100_000, "the page must be full size for this check to mean anything"
    committed = _stale(fresh)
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
    assert f"line {len(fresh.split(chr(10))) // 2 + 1}" in message
    assert "STALE-EDIT-" in message
    assert REGEN in message
    assert len(message) < 2_000, "the message must stay short, not carry the pages"


def test_an_identical_page_passes_the_digest_comparison() -> None:
    fresh = PAGE.read_text(encoding="utf-8")
    assert fc.digest(fresh) == fc.digest(fresh + "")


def test_the_excerpt_is_capped_and_a_missing_tail_is_named() -> None:
    long_line = "x" * 1000
    message = fc.stale_message("f.txt", "a\n" + long_line, "a\n", "regen-cmd")
    assert "line 2" in message and "<end of file>" in message
    assert "x" * (fc.EXCERPT + 1) not in message
    assert "regen-cmd" in message


def test_the_digest_includes_the_length_so_a_prefix_differs() -> None:
    assert fc.digest("abc") != fc.digest("abc\n")
