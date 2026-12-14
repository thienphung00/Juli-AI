"""``contracts/banned-patterns.json``: the banned seller-copy patterns the repo enforces.

The source of truth stays ``packages/contracts/seller-copy-banned-patterns.json`` (read by the
TypeScript guard and the Python agent guard); this producer republishes it unchanged.
"""

from __future__ import annotations

import json

OUTPUT = "banned-patterns.json"


def build() -> dict:
    from juli_backend.services.agent.sanitize import BANNED_PATTERNS_JSON_PATH

    return json.loads(BANNED_PATTERNS_JSON_PATH.read_text(encoding="utf-8"))
