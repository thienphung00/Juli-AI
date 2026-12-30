"""A2: every entry of fasttrack/ci/test-durations.json names a test file that exists."""

from __future__ import annotations

import importlib.util
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
DURATIONS = ROOT / "fasttrack" / "ci" / "test-durations.json"


def test_every_durations_entry_names_an_existing_test_file():
    files = json.loads(DURATIONS.read_text(encoding="utf-8"))["files"]
    assert files, "the durations file lists no tests"
    missing = sorted(p for p in files if not (ROOT / p).is_file())
    assert missing == []


def _load(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


_update = _load(
    "update_test_durations_tp4", ROOT / "fasttrack" / "bin" / "update_test_durations.py"
)
_shard = _load("ci_shard_tp4", ROOT / "fasttrack" / "ci_shard.py")


def test_average_durations_takes_the_mean_over_the_runs_that_measured_a_file():
    runs = [{"a.py": 10.0, "b.py": 4.0}, {"a.py": 20.0}, {"a.py": 30.0, "c.py": 1.0}]
    assert _update.average_durations(runs) == {"a.py": 20.0, "b.py": 4.0, "c.py": 1.0}


def test_average_durations_of_no_runs_is_empty():
    assert _update.average_durations([]) == {}


def _unit_gate_files() -> list[str]:
    """What the backend-unit job of fasttrack-gate.yml feeds ci_shard.py."""
    return sorted(
        str(p.relative_to(ROOT))
        for d in ("tests/unit", "tests/domains")
        for p in (ROOT / d).rglob("test_*.py")
    )


def test_unit_gate_shards_are_within_twenty_percent_of_the_mean():
    durations = _shard.load_durations(DURATIONS)
    parts = _shard.shards_by_duration(_unit_gate_files(), 8, durations)
    fallback = _shard.median_duration(durations)  # a file added since the refresh gets the median
    totals = [sum(durations.get(f, fallback) for f in part) for part in parts]
    mean = sum(totals) / len(totals)
    assert max(totals) <= mean * 1.2
