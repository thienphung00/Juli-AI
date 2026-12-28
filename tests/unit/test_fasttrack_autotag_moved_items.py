"""autotag_problems: an item re-filed in another batch (done, evidence "moved: ...") does not
keep its track in the batch's track set. Pure functions on a hand-built state dict."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("moved_state", REPO / "fasttrack" / "state.py")
assert _spec and _spec.loader
state = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(state)

BATCH = "fasttrack/batch-x"
MOVED = "moved: fasttrack/other"
NO_READY = "slice {} has no recorded ready line (state.py ready)"


def _st(items: list[dict[str, Any]], slices: dict[str, dict[str, Any]]) -> dict[str, Any]:
    fact = {"value": "approved", "decision": 1}
    return {"facts": {f"autotag:{BATCH}": fact}, "items": items, "slices": slices}


def _item(track: str, status: str, evidence: str = "") -> dict[str, Any]:
    return {"batch": BATCH, "track": track, "status": status, "evidence": evidence}


READY_A = {f"{BATCH}/a": {"state": "ready"}}


def test_a_track_whose_only_item_moved_away_does_not_block() -> None:
    st = _st([_item("a", "done"), _item("b", "done", MOVED)], dict(READY_A))
    assert state.autotag_problems(st, BATCH) == []


def test_a_done_item_with_other_evidence_still_blocks_its_track() -> None:
    st = _st([_item("a", "done"), _item("b", "done", "tests green")], dict(READY_A))
    assert state.autotag_problems(st, BATCH) == [NO_READY.format("b")]


def test_a_moved_item_next_to_an_open_item_still_blocks() -> None:
    items = [_item("a", "done"), _item("b", "done", MOVED), _item("b", "todo")]
    assert state.autotag_problems(_st(items, dict(READY_A)), BATCH) == [NO_READY.format("b")]


def test_a_moved_item_with_a_recorded_unready_slice_still_blocks() -> None:
    slices = {**READY_A, f"{BATCH}/b": {"state": "building"}}
    st = _st([_item("a", "done"), _item("b", "done", MOVED)], slices)
    assert state.autotag_problems(st, BATCH) == [NO_READY.format("b")]


def test_every_item_moved_and_no_slices_reads_as_no_slices_recorded() -> None:
    st = _st([_item("a", "done", MOVED), _item("b", "done", MOVED)], {})
    assert state.autotag_problems(st, BATCH) == [f"batch {BATCH} has no slices recorded"]


def test_dropped_items_are_still_excluded() -> None:
    st = _st([_item("a", "done"), _item("b", "dropped")], dict(READY_A))
    assert state.autotag_problems(st, BATCH) == []


@pytest.mark.parametrize(
    ("status", "evidence", "expected"),
    [
        ("done", "moved: x", True),
        ("done", " Moved to y", True),
        ("done", "MOVED: fasttrack/other item 3", True),
        ("done", "removed: x", False),
        ("done", "unmoved: x", False),
        ("done", "", False),
        ("todo", "moved: x", False),
        ("dropped", "moved: x", False),
    ],
)
def test_is_moved(status: str, evidence: str, expected: bool) -> None:
    assert state.is_moved({"status": status, "evidence": evidence}) is expected
