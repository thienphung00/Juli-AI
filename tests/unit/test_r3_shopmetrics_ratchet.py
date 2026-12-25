"""R3 (D456): ShopMetrics is retired as a read model; the registry is the only one.

The window's totals are ``PeriodView.window_totals`` (``shopee_analytics.metrics.WindowTotals``),
whose AOV / CTR / CTOR are metrics-registry reads. ``ShopMetrics`` and ``PeriodView.metrics``
stay only as a shim for the exports until w4-r4 moves them. This ratchet names exactly the files
that still read the shim: a new reader fails, and a reader that moved off fails as stale (delete
its row), so the list can only shrink. When it is empty, w4-r4 deletes the shim and this test.
"""

from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "backend" / "src" / "juli_backend"

#: the shim itself: the alias and the old property
SHIM_FILES = frozenset(
    {"services/shopee_analytics/metrics.py", "services/shopee_analytics/compute.py"}
)
#: the files outside R3's paths that still read ``view.metrics`` (R4: w4-r4 t3 moves them)
SHIM_READERS = frozenset(
    {"domains/exports/services/profit_bridge.py", "domains/exports/services/collect.py"}
)
#: a migration is history: its prose may name the old model
SKIP_PREFIX = "database/migrations/"

#: ``view.metrics`` / ``pview.metrics`` / ``view30.metrics`` / ``now.metrics`` / ``env.metrics``
READ = re.compile(r"\b(?:[a-z_0-9]*view[a-z_0-9]*|now|before|env)\.metrics\b")
NAME = re.compile(r"\bShopMetrics\b")


def _sources() -> dict[str, str]:
    return {
        p.relative_to(SRC).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted(SRC.rglob("*.py"))
        if not p.relative_to(SRC).as_posix().startswith(SKIP_PREFIX)
    }


def shim_readers(sources: dict[str, str]) -> set[str]:
    return {f for f, text in sources.items() if f not in SHIM_FILES and READ.search(text)}


def name_users(sources: dict[str, str]) -> set[str]:
    return {f for f, text in sources.items() if NAME.search(text)}


def test_only_the_named_exports_still_read_the_shopmetrics_shim() -> None:
    assert shim_readers(_sources()) == set(SHIM_READERS), (
        "PeriodView.metrics / RecoEnv.metrics is the retired ShopMetrics shim: read "
        "view.window_totals and the registry (services/metrics) instead. If a listed reader "
        "moved off, delete it from SHIM_READERS."
    )


def test_the_shopmetrics_name_lives_only_in_the_shim() -> None:
    assert name_users(_sources()) <= set(SHIM_FILES)


def test_the_ratchet_sees_a_new_reader_and_the_old_name() -> None:
    src = {
        "services/x.py": "def f(view):\n    return view.metrics.gmv\n",
        "services/y.py": "def g(env):\n    return env.metrics.aov\n",
        "services/z.py": "from a import ShopMetrics\n",
        "services/ok.py": "def h(view):\n    return view.window_totals.gmv\n",
    }
    assert shim_readers(src) == {"services/x.py", "services/y.py"}
    assert name_users(src) == {"services/z.py"}
