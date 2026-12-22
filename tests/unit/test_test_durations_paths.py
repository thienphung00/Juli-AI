"""A2: every entry of fasttrack/ci/test-durations.json names a test file that exists."""

from __future__ import annotations

import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
DURATIONS = ROOT / "fasttrack" / "ci" / "test-durations.json"


def test_every_durations_entry_names_an_existing_test_file():
    files = json.loads(DURATIONS.read_text(encoding="utf-8"))["files"]
    assert files, "the durations file lists no tests"
    missing = sorted(p for p in files if not (ROOT / p).is_file())
    assert missing == []
