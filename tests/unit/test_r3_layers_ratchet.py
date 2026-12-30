"""R3 layers ratchet (R3-guards-meta, D603): upward imports may only shrink.

An upward import is a file at a lower level (L0 core .. L4 product) importing a file at a higher
one; ``scripts/arch/extract.py`` lists them as ``checks.upward_imports`` (ETL-V3). D603 (owner,
2026-12-23) makes that counter the baseline, counted by the same tool that enforces it: 412
imports across 31 module pairs on the deploy tip. The earlier hand count could not be
reproduced and is retired (closes GAP-upward-imports-grew).
A new upward import fails here; when a fix removes some, lower the baseline in the same change.
D646 (owner, 2026-12-25) raised it 412 -> 415 for the three imports w4-market (#2472) shipped
before this ratchet did: ``api/app.py -> api/routes/ops_competitor_pins.py`` (route
registration, stays) and ``services/ingest/{market,shopeeanalytics_market}.py ->
features/market/facade`` (w4-r4 GAP-market-upward-imports moves them; then 413).
D655 (owner, 2026-12-25) adds one of the same kind, 415 -> 416:
``services/ingest/shopeeanalytics_keyword.py -> features/market/facade`` (same item, same target).
w4-r4 GAP-market-upward-imports moves the three ``services/ingest -> features/market/facade``
imports (raw intake now lives at L0, ``services/ingest/market_raw.py``): 416 -> 413.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from eval.ratchet_base import base_tree, judge, pin_at_base, resolve_merge_base

REPO = Path(__file__).resolve().parents[2]
#: D646 + D655: 412 + 4 market-facade imports = 416; then 416 -> 417 (Q254, owner 2026-12-25, as
#: D646 did): SCA-B1's one new upward import, ``models/__init__.py`` (core) ->
#: ``models/sc_advisor.py`` (connector), the side-effect import that registers the five advisor
#: tables on ``Base.metadata``; then 417 -> 414: w4-r4 moves the 3 ingest -> features.market.facade
#: imports down (D646, D655); then 414 -> 311 (levels-1, DEBT-levels-upward-edges): ``level_paths``
#: in ``architecture.toml`` puts the core module's surface files that nothing lower imports at L6
#: (app wiring, the models package ``__init__``, three Ops routes, one Ops service). No import
#: changed and no upward import is new; 103 stop being counted as kernel -> product. Then 311 -> 308
#: (ETL-R6 R6-routes-dedupe-a): ``api/routes/ops.py`` no longer imports ``services.shop_inputs``,
#: ``services.shop_rules`` or ``models.run_changes``; the merged rules handler lives in demo_rules.
BASELINE_IMPORTS = 308
BASELINE_PAIRS = 29

pytestmark = pytest.mark.timeout(300)


def _upward(root: Path = REPO) -> list[dict]:
    spec = importlib.util.spec_from_file_location(
        "arch_extract_r3", root / "scripts/arch/extract.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["arch_extract_r3"] = mod
    spec.loader.exec_module(mod)
    return mod.extract(root)["checks"]["upward_imports"]


def _pairs(ups: list[dict]) -> set[tuple[str, str]]:
    return {(e["importer_module"], e["imported_module"]) for e in ups}


def _base_upward() -> list[dict] | None:
    """Upward imports on the merge-base tree (this change's own delta); None without one."""
    sha = resolve_merge_base(REPO)
    tree = base_tree(REPO, sha) if sha else None
    return _upward(tree) if tree else None


def test_upward_imports_never_grow_past_the_baseline() -> None:
    ups = _upward()
    base = _base_upward()
    sha = resolve_merge_base(REPO)
    this = "tests/unit/test_r3_layers_ratchet.py"
    imports = judge(
        len(ups),
        BASELINE_IMPORTS,
        None if base is None else len(base),
        what="upward imports",
        lower_to="(BASELINE_IMPORTS in tests/unit/test_r3_layers_ratchet.py)",
        base_pinned=pin_at_base(REPO, sha, this, "BASELINE_IMPORTS"),
    )
    pairs = judge(
        len(_pairs(ups)),
        BASELINE_PAIRS,
        None if base is None else len(_pairs(base)),
        what="upward import module pairs",
        base_pinned=pin_at_base(REPO, sha, this, "BASELINE_PAIRS"),
    )
    assert (imports.ok, pairs.ok) == (True, True), (imports.message, pairs.message)
    imports.warn_hint()
