"""EG-5 (batch-1228-egress): the live-scope classifier always runs the live check when a deploy
touches a web-owned path (the demo app, the landing app, shared packages). Split from
tests/unit/test_fasttrack_eg45_live_scope.py, whose guard forbids web paths in tests/unit."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
BIN = REPO / "fasttrack" / "bin"


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


scope = _load("eg45_web_live_scope", BIN / "live_scope.py")


@pytest.mark.parametrize(
    "path",
    [
        "apps/demo/src/app/page.tsx",
        "apps/landing/package.json",
        "packages/ui/src/button.tsx",
        "apps/demo/README.md",
    ],
)
def test_any_web_path_runs(path: str) -> None:
    run, reason = scope.classify(["docs/a.md", path])
    assert run is True
    assert reason == f"metric or UI path changed: {path}"
