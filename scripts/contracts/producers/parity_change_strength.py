"""Parity producer: the change-strength table and its seller-facing labels.

The backend helper is the source of truth; the web's ``changeStrength`` and
``CHANGE_STRENGTH_LABELS`` are checked against these cases by a vitest file (split Phase 2, a3).
"""

from __future__ import annotations

import json
from pathlib import Path

OUTPUT = "parity/change_strength.json"
_CASES = (
    Path(__file__).resolve().parents[3] / "tests/fixtures/web_parity/change-strength-cases.json"
)


def build() -> dict | list:
    from juli_backend.services import change_strength

    cases = json.loads(_CASES.read_text(encoding="utf-8"))["cases"]
    return {"cases": cases, "labels": dict(change_strength.STRENGTH_LABELS_VI)}
