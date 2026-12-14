"""The ``[forbidden.market_forecast]`` block exists for the generic boundary checker."""

from __future__ import annotations

import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]


def test_forbidden_block_names_the_internals() -> None:
    data = tomllib.loads((REPO / ".importlinter.toml").read_text(encoding="utf-8"))
    block = data["forbidden"]["market_forecast"]
    forbidden = block["forbidden_modules"]
    base = "juli_backend.domains.market_forecast"
    assert f"{base}.services" in forbidden
    assert f"{base}.models" in forbidden
    assert f"{base}.api" in forbidden
    assert f"{base}.facade" not in forbidden
    assert block["allowed_importers"]
