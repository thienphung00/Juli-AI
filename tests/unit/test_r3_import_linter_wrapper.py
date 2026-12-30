"""The L0-L6 layers contract runs in the unit job (R3-guards-meta, D603, D608).

``.importlinter.layers.ini`` holds the import-linter ``layers`` contract. Its layers are
rendered from ``architecture.toml`` by ``scripts/arch/layers_contract.py`` (so the file cannot
drift from the one level list); its ``ignore_imports`` are today's upward imports as
import-linter reports them (``unmatched_ignore_imports_alerting = error``: an entry whose import
was fixed fails the run, so the list only shrinks). ``.importlinter.toml`` is the other,
custom edge contract and is not touched.

Why the ignore count is not the ratchet's 412 (tests/unit/test_r3_layers_ratchet.py counts file
pairs): import-linter ignores one edge per chain (a package import such as
``repositories -> repositories.x`` stands for every file that goes through it), it cannot see
``juli_backend/workers`` (no ``__init__.py``), and it resolves no shim aliases. Both numbers
only shrink. D646 (owner, 2026-12-25) raised this one 303 -> 306 for the same three w4-market
imports as the ratchet (w4-r4 GAP-market-upward-imports brings it to 304); D655 adds
``services.ingest.shopeeanalytics_keyword -> features.market.facade`` (306 -> 307).
w4-r4 GAP-market-upward-imports removes the three ``services.ingest.* -> features.market.facade``
ignores (raw intake now lives at L0, ``services/ingest/market_raw.py``): 307 -> 304.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
CONFIG = REPO / ".importlinter.layers.ini"
# 304 (D646 + D655, less the 3 ingest moves, w4-r4), less 70 from levels-1 ``level_paths``,
# less 3 ops.py ignores ETL-R6 R6-routes-dedupe-a made unmatched (shop_inputs, shop_rules,
# models.run_changes).
BASELINE_IGNORES = 231

pytestmark = pytest.mark.timeout(300)


def _tool():
    spec = importlib.util.spec_from_file_location(
        "arch_layers_contract", REPO / "scripts/arch/layers_contract.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["arch_layers_contract"] = mod
    spec.loader.exec_module(mod)
    return mod


def _lint_imports() -> str:
    found = shutil.which("lint-imports") or str(Path(sys.executable).parent / "lint-imports")
    assert Path(found).is_file(), "import-linter is not installed (backend[dev], D608)"
    return found


def test_lint_imports_keeps_the_layers_contract() -> None:
    env = {**os.environ, "PYTHONPATH": str(REPO / "backend/src")}
    proc = subprocess.run(
        [_lint_imports(), "--config", str(CONFIG), "--no-cache"],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-1000:]
    assert "1 kept, 0 broken" in proc.stdout


def test_layers_are_what_architecture_toml_says() -> None:
    text = CONFIG.read_text(encoding="utf-8")
    assert _tool().render_layers(REPO) in text, (
        "layers are stale: run python scripts/arch/layers_contract.py --update"
    )


def test_ignore_imports_only_shrink() -> None:
    ignores = _tool().read_ignores(CONFIG.read_text(encoding="utf-8"))
    assert len(ignores) == len(set(ignores))
    assert 0 < len(ignores) <= BASELINE_IGNORES, (
        f"{len(ignores)} ignore_imports > baseline {BASELINE_IGNORES}: import downward instead"
    )


def test_shop_keywords_roles_keeps_its_own_entries() -> None:
    """D582: the two upward imports of shop_keywords.roles stay listed on their own."""
    ignores = _tool().read_ignores(CONFIG.read_text(encoding="utf-8"))
    roles = sorted(e for e in ignores if e.endswith("-> juli_backend.services.shop_keywords.roles"))
    assert roles == [
        "juli_backend.services.ingest.gateway -> juli_backend.services.shop_keywords.roles",
        "juli_backend.services.ingest.market -> juli_backend.services.shop_keywords.roles",
    ]
