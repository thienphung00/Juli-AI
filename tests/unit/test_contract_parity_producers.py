"""The committed ``contracts/parity/*.json`` is exactly what each backend producer builds today.

The web side compares its own constants against these files (vitest), so a backend change that is
not re-emitted must fail here, on the backend, first (split Phase 2, a3).
"""

from __future__ import annotations

import pytest

from tests.support import fresh_compare as fc
from tests.support import parity_producers as pp

PATHS = pp.producer_paths()


def test_the_producers_exist():
    assert len(PATHS) >= 12


@pytest.mark.parametrize("path", PATHS, ids=[p.stem for p in PATHS])
def test_producer_output_equals_the_committed_parity_json(path):
    module = pp.load(path)
    assert module.OUTPUT == f"parity/{path.stem.removeprefix('parity_')}.json"
    committed = pp.CONTRACTS_DIR / module.OUTPUT
    assert committed.is_file(), (
        f"{module.OUTPUT} missing: run python -m tests.support.parity_producers"
    )
    text = committed.read_text(encoding="utf-8")
    rendered = pp.render(module.build())
    assert fc.digest(text) == fc.digest(rendered), fc.stale_message(
        f"contracts/{module.OUTPUT}", text, rendered, "python -m tests.support.parity_producers"
    )


def test_every_parity_json_has_a_producer():
    expected = {pp.load(p).OUTPUT for p in PATHS}
    on_disk = {f"parity/{f.name}" for f in (pp.CONTRACTS_DIR / "parity").glob("*.json")}
    assert on_disk == expected
