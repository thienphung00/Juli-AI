"""Load the contract parity producers and render their output (split Phase 2, a3).

A producer is ``scripts/contracts/producers/parity_<name>.py`` with
``OUTPUT = "parity/<name>.json"`` and ``build() -> dict | list``. Until the contract generator
(``scripts/contracts/generate.py``) drives them, this helper loads and writes them:
``PYTHONPATH=backend/src:. python -m tests.support.parity_producers`` rewrites ``contracts/parity``.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[2]
PRODUCERS_DIR = ROOT / "scripts" / "contracts" / "producers"
CONTRACTS_DIR = ROOT / "contracts"


def producer_paths() -> list[Path]:
    return sorted(PRODUCERS_DIR.glob("parity_*.py"))


def load(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def render(obj: dict | list) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def write_all() -> list[Path]:
    written = []
    for path in producer_paths():
        module = load(path)
        target = CONTRACTS_DIR / module.OUTPUT
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(render(module.build()), encoding="utf-8")
        written.append(target)
    return written


if __name__ == "__main__":
    for item in write_all():
        print(item.relative_to(ROOT))
