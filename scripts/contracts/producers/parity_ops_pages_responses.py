"""Parity producer: the answers of the seller's Ops pages, from the real serializers.

The integration test ``test_demo_shopee_pages_db`` regenerates this file through the real routes;
the demo's Ops page tests parse the same bodies, so a vitest file next to them compares its copy
with this output (split Phase 2, a3).
"""

from __future__ import annotations

import json
from pathlib import Path

OUTPUT = "parity/ops_pages_responses.json"
_FILE = Path(__file__).resolve().parents[3] / "tests/fixtures/web_parity/p92-real-responses.json"


def build() -> dict | list:
    return json.loads(_FILE.read_text(encoding="utf-8"))
