"""R3 layers ratchet (R3-guards-meta): upward imports may only shrink.

An upward import is a file at a lower level (L0 core .. L4 product) importing a file at a higher
one; ``scripts/arch/extract.py`` lists them as ``checks.upward_imports`` (ETL-V3). The counter
behind D469's 278 could not be found, so the baseline is this counter's count on the deploy tip
2de870514 (2026-12-20): 416 imports across 31 module pairs (gap GAP-upward-imports-grew).
A new upward import fails here; when a fix removes some, lower the baseline in the same change.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
#: 416 -> 417 (Q254, owner 2026-12-25, as D646 did): SCA-B1's one new upward import,
#: ``models/__init__.py`` (core) -> ``models/sc_advisor.py`` (connector), the side-effect import
#: that registers the five advisor tables on ``Base.metadata``.
BASELINE_IMPORTS = 417
BASELINE_PAIRS = 31

pytestmark = pytest.mark.timeout(300)


def _upward() -> list[dict]:
    spec = importlib.util.spec_from_file_location(
        "arch_extract_r3", REPO / "scripts/arch/extract.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["arch_extract_r3"] = mod
    spec.loader.exec_module(mod)
    return mod.extract(REPO)["checks"]["upward_imports"]


def test_upward_imports_never_grow_past_the_baseline() -> None:
    ups = _upward()
    pairs = {(e["importer_module"], e["imported_module"]) for e in ups}
    assert len(ups) <= BASELINE_IMPORTS, (
        f"{len(ups)} upward imports > baseline {BASELINE_IMPORTS}: import downward instead "
        "(scripts/arch/extract.py checks.upward_imports lists each one)"
    )
    assert len(pairs) <= BASELINE_PAIRS, sorted(pairs)
