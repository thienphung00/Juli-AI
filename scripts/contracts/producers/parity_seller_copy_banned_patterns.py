"""Parity producer: the shared seller-copy banned-pattern source.

The backend file is the source of truth; the web guard's JSON copy must equal it (a vitest file in
the contracts package compares them; split Phase 2, a3).
"""

from __future__ import annotations

import json

OUTPUT = "parity/seller_copy_banned_patterns.json"


def build() -> dict | list:
    from juli_backend.services.agent.sanitize.banned_patterns import BANNED_PATTERNS_JSON_PATH

    return json.loads(BANNED_PATTERNS_JSON_PATH.read_text(encoding="utf-8"))
