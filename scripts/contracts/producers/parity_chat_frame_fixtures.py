"""Parity producer: the Chat page's frame fixtures (the frames the backend emits).

The backend's frame tests pin these; the demo's juli component tests render the same file, so a
vitest file next to them compares its copy with this output (split Phase 2, a3).
"""

from __future__ import annotations

import json
from pathlib import Path

OUTPUT = "parity/chat_frame_fixtures.json"
_FILE = Path(__file__).resolve().parents[3] / "tests/fixtures/web_parity/frame-fixtures.json"


def build() -> dict | list:
    return json.loads(_FILE.read_text(encoding="utf-8"))
