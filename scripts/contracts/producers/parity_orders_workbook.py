"""Parity producer: the golden of the Shopee orders export parser.

Two synthetic workbooks and the rows and summaries the backend parser produces from them. The demo's
browser parser must give the same JSON from the same workbooks; a vitest file next to it checks the
workbooks' hashes and the expected JSON against this output (split Phase 2, a3).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

OUTPUT = "parity/orders_workbook.json"
_DIR = Path(__file__).resolve().parents[3] / "tests/fixtures/web_parity/orders"


def build() -> dict | list:
    return {
        "expected": json.loads(
            (_DIR / "orders-synthetic.expected.json").read_text(encoding="utf-8")
        ),
        "workbook_sha256": {
            name: hashlib.sha256((_DIR / name).read_bytes()).hexdigest()
            for name in ("orders-poisoned.xlsx", "orders-synthetic.xlsx")
        },
    }
