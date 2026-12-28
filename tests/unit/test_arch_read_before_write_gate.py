"""V4 gate: no beat job reads a table before the job that writes it has run, unless waived.

The real-tree test runs the extractor over this repo. The planted tests feed the SAME assertion
function (``extract.read_before_write_problems``) a synthetic pair, so a red there proves the
real gate can go red. Waivers live in architecture.toml ``[[read_before_write_waiver]]``.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
# The fresh extract reads ~6000 tracked files (about 10 s): more than 30 s when the box is loaded.
pytestmark = pytest.mark.timeout(180)

JOBS = {"reader-job", "writer-job"}


def _pair() -> dict:
    return dict(
        reader="reader-job",
        reader_vn="01:00",
        table="widgets",
        writer="writer-job",
        writer_vn="05:00",
    )


def _waiver(**over) -> dict:
    return (
        dict(
            reader="reader-job",
            writer="writer-job",
            table="widgets",
            reason="the reader rewrites widgets itself in the same run",
            evidence="services/x.py:10",
        )
        | over
    )


@pytest.fixture(scope="module")
def extract_mod():
    spec = importlib.util.spec_from_file_location(
        "arch_extract_rbw", REPO / "scripts" / "arch" / "extract.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["arch_extract_rbw"] = mod
    spec.loader.exec_module(mod)
    return mod


def _problems(extract_mod, pairs: list[dict], waivers: list[dict]) -> list[str]:
    stale = extract_mod.apply_rbw_waivers(pairs, waivers, JOBS)
    checks = dict(read_before_write=pairs, stale_waivers=stale)
    return extract_mod.read_before_write_problems(checks)


def test_real_tree_has_no_unwaived_pair_and_no_stale_waiver(extract_mod):
    checks = extract_mod.extract(REPO)["checks"]
    problems = extract_mod.read_before_write_problems(checks)
    assert problems == [], (
        "read-before-write: fix the beat times, or add a [[read_before_write_waiver]] to "
        "architecture.toml with a reason and the evidence line, or remove a stale waiver:\n"
        + "\n".join(problems)
    )


def test_planted_pair_without_waiver_is_red(extract_mod):
    problems = _problems(extract_mod, [_pair()], [])
    assert len(problems) == 1
    assert problems[0].startswith("unwaived: reader-job (01:00) reads widgets")


def test_planted_pair_with_matching_waiver_is_green(extract_mod):
    pairs = [_pair()]
    problems = _problems(extract_mod, pairs, [_waiver()])
    assert problems == []
    assert pairs[0]["waived"] is True
    assert pairs[0]["evidence"] == "services/x.py:10"


def test_waiver_is_keyed_by_names_not_times(extract_mod):
    pair = _pair() | dict(reader_vn="03:00", writer_vn="09:30")
    assert _problems(extract_mod, [pair], [_waiver()]) == []


def test_waiver_matching_no_pair_is_stale_and_red(extract_mod):
    problems = _problems(extract_mod, [], [_waiver()])
    assert problems == ["stale waiver: reader-job / writer-job / widgets matches no pair"]


def test_waiver_for_another_table_leaves_the_pair_red_and_is_stale(extract_mod):
    problems = _problems(extract_mod, [_pair()], [_waiver(table="gadgets")])
    assert len(problems) == 2
    assert problems[0].startswith("unwaived:")
    assert problems[1].startswith("stale waiver:")


@pytest.mark.parametrize("field", ["reason", "evidence"])
def test_waiver_without_reason_or_evidence_is_an_error(extract_mod, field):
    with pytest.raises(ValueError) as excinfo:
        extract_mod.apply_rbw_waivers([_pair()], [_waiver(**{field: "  "})], JOBS)
    assert f"missing {field}" in str(excinfo.value)


def test_waiver_naming_an_unknown_job_is_an_error(extract_mod):
    with pytest.raises(ValueError) as excinfo:
        extract_mod.apply_rbw_waivers([_pair()], [_waiver(reader="ghost-job")], JOBS)
    assert "'ghost-job' is not a beat entry" in str(excinfo.value)


def test_duplicate_waiver_is_an_error(extract_mod):
    with pytest.raises(ValueError) as excinfo:
        extract_mod.apply_rbw_waivers([_pair()], [_waiver(), _waiver()], JOBS)
    assert "duplicate" in str(excinfo.value)
