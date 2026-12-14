"""contracts/ is generated from the backend code and must never be stale (split Phase 2, D453).

`scripts/contracts/generate.py --check` is the one gate: every committed file under
`contracts/` must equal what its producer builds now, and no file may lack a producer.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
GENERATE = REPO_ROOT / "scripts" / "contracts" / "generate.py"


def _load_generate():
    assert GENERATE.exists(), "scripts/contracts/generate.py is missing"
    spec = importlib.util.spec_from_file_location("contracts_generate", GENERATE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_contracts_are_fresh() -> None:
    generate = _load_generate()
    problems = generate.check()
    assert problems == [], "contracts/ is stale; run python scripts/contracts/generate.py"


def test_the_four_contracts_exist_and_are_non_empty() -> None:
    generate = _load_generate()
    outputs = {p.OUTPUT for p in generate.load_producers()}
    assert {
        "openapi.json",
        "metric-registry.json",
        "agent-events.json",
        "banned-patterns.json",
    } <= outputs
    for name in (
        "openapi.json",
        "metric-registry.json",
        "agent-events.json",
        "banned-patterns.json",
    ):
        data = json.loads((REPO_ROOT / "contracts" / name).read_text(encoding="utf-8"))
        assert data, name


def test_output_is_deterministic() -> None:
    generate = _load_generate()
    first = {p.OUTPUT: generate.render(p.build()) for p in generate.load_producers()}
    second = {p.OUTPUT: generate.render(p.build()) for p in generate.load_producers()}
    assert first == second
