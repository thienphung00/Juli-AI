"""Parity producer: the Connector's contract fixture bodies, as the backend keeps them.

The backend's ingest tests post these files through the gateway, so the backend copy is the source
of truth; the Connector package's vitest file compares its own ``test/fixtures/contract`` folder
with this output (split Phase 2, a3).
"""

from __future__ import annotations

import json
from pathlib import Path

OUTPUT = "parity/connector_contract_bodies.json"
_DIR = Path(__file__).resolve().parents[3] / "tests/fixtures/web_parity/connector_contract"


def build() -> dict | list:
    return {
        path.name: json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(_DIR.glob("*.body.json"))
    }
