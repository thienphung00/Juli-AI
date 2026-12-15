"""The route list in docs/architecture/generated/architecture.json is the app's real route set.

A module that moves into ``domains/`` (split Phase 2) must not make the documentation drop or
invent a route: the generator reads the sources, the app is what is served.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
_METHODS = {"get", "post", "put", "patch", "delete"}
# The one gap that predates the split: a webhook whose path is a constant the generator cannot
# resolve is documented as ``{?}``. Anything beyond it is a drop or an invention.
_KNOWN_UNRESOLVED = ([("POST", "{?}")], [("POST", "/webhooks/tiktok")])

pytestmark = pytest.mark.timeout(180)


def test_architecture_routes_equal_the_served_routes() -> None:
    from juli_backend.api.app import create_app

    served = {
        (method.upper(), path)
        for path, item in create_app().openapi()["paths"].items()
        for method in item
        if method in _METHODS
    }
    committed = json.loads(
        (REPO / "docs/architecture/generated/architecture.json").read_text(encoding="utf-8")
    )
    documented = {(r["method"], r["path"]) for r in committed["routes"]}
    assert (sorted(documented - served), sorted(served - documented)) == _KNOWN_UNRESOLVED
