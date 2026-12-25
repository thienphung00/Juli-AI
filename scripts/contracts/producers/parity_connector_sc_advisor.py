"""Parity producer: the SCA-P0 Seller Centre advisor reader fixtures, as the backend keeps them.

The backend's SCA-B1 ingest tests build their post bodies from these files, so the backend copy is
the source of truth; the Connector package's vitest file compares its own reader fixture folder
with this output (split Phase 2 pattern, like ``parity_connector_contract_bodies``).
"""

from __future__ import annotations

import json
from pathlib import Path

OUTPUT = "parity/connector_sc_advisor.json"
_DIR = Path(__file__).resolve().parents[3] / "tests/fixtures/web_parity/sc_advisor"


def build() -> dict | list:
    return {
        path.name: json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(_DIR.glob("*.json"))
    }
