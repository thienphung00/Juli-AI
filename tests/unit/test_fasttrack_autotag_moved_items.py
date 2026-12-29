"""autotag_problems: an item re-filed in another batch (done, evidence "moved: <target>") stops
counting its track only when the target resolves in the state. Pure functions on a hand-built
state dict with synthetic ids."""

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
OTHER = "fasttrack/batch-y"
MOVED = f"moved: {OTHER}"
NO_READY = (
    "slice {0} has no recorded ready line (state.py ready); if it ships in a later PR: "
    f"state.py batch {BATCH} --later-track {{0}}"
)


def _item(
    track: str, status: str, evidence: Any = "", batch: str = BATCH, iid: str = "I1"
) -> dict[str, Any]:
    return {
        "id": iid,
        "batch": batch,
        "track": track,
        "status": status,
        "evidence": evidence,
    }


def _st(
    items: list[dict[str, Any]], slices: dict[str, dict[str, Any]] | None = None
) -> dict[str, Any]:
    fact = {"value": "approved", "decision": 1}
    return {
        "facts": {f"autotag:{BATCH}": fact},
        "items": items,
        "slices": slices or {},
        "batches": {BATCH: {}, OTHER: {}},
    }


READY_A = {f"{BATCH}/a": {"state": "ready"}}


def _problems_for_moved(evidence: Any, extra: list[dict[str, Any]] | None = None) -> list[str]:
    items = [_item("a", "done", iid="A1"), _item("b", "done", evidence, iid="B1"), *(extra or [])]
    return state.autotag_problems(_st(items, dict(READY_A)), BATCH)


def test_a_track_whose_only_item_moved_to_an_existing_batch_does_not_block() -> None:
    assert _problems_for_moved(MOVED) == []


def test_a_batch_name_without_the_prefix_and_inside_text_resolves() -> None:
    assert _problems_for_moved("moved to batch-y: see (batch-y)") == []
    assert _problems_for_moved(f"moved: ({OTHER}), B1 re-filed") == []


def test_a_target_item_id_in_another_batch_resolves() -> None:
    other = _item("z", "todo", batch=OTHER, iid="NEW-1")
    assert _problems_for_moved("moved: NEW-1", [other]) == []
    assert _problems_for_moved("moved to NEW-1 (re-filed)", [other]) == []


def test_the_same_id_re_filed_in_another_batch_resolves() -> None:
    refiled = _item("z", "todo", batch=OTHER, iid="B1")
    assert _problems_for_moved("moved: B1", [refiled]) == []


@pytest.mark.parametrize(
    "evidence",
    [
        "moved tomorrow",
        "moved the test",
        "moved:",
        "moved to",
        "moved to prod",
        f"removed: {OTHER}",
    ],
)
def test_text_without_a_resolving_target_still_blocks(evidence: str) -> None:
    assert _problems_for_moved(evidence) == [NO_READY.format("b")]


def test_only_the_first_name_after_the_prefix_counts() -> None:
    assert _problems_for_moved(f"moved to prod, see {OTHER}") == [NO_READY.format("b")]
    assert _problems_for_moved(f"moved: () {OTHER}") == [NO_READY.format("b")]


def test_a_first_target_dropped_elsewhere_is_not_rescued_by_a_later_batch() -> None:
    dropped = _item("z", "dropped", batch=OTHER, iid="NEW-1")
    ev = f"moved: NEW-1 ({OTHER})"
    assert _problems_for_moved(ev, [dropped]) == [NO_READY.format("b")]


def test_the_items_own_batch_is_not_a_target() -> None:
    assert _problems_for_moved(f"moved: {BATCH}") == [NO_READY.format("b")]


def test_a_target_item_that_exists_only_dropped_does_not_resolve() -> None:
    dropped = _item("z", "dropped", batch=OTHER, iid="NEW-1")
    assert _problems_for_moved("moved: NEW-1", [dropped]) == [NO_READY.format("b")]


def test_the_same_id_in_the_same_batch_only_does_not_resolve() -> None:
    twin = _item("c", "todo", batch=BATCH, iid="B1")
    assert _problems_for_moved("moved: B1", [twin]) == [NO_READY.format("b"), NO_READY.format("c")]


def test_non_string_evidence_is_not_moved_and_does_not_raise() -> None:
    assert _problems_for_moved(["moved: x"]) == [NO_READY.format("b")]
    assert _problems_for_moved(None) == [NO_READY.format("b")]


def test_a_done_item_with_other_evidence_still_blocks_its_track() -> None:
    assert _problems_for_moved("tests green") == [NO_READY.format("b")]


def test_a_moved_item_next_to_an_open_item_still_blocks() -> None:
    open_b = _item("b", "todo", iid="B2")
    assert _problems_for_moved(MOVED, [open_b]) == [NO_READY.format("b")]


def test_a_moved_item_with_a_recorded_unready_slice_still_blocks() -> None:
    slices = {**READY_A, f"{BATCH}/b": {"state": "building"}}
    items = [_item("a", "done", iid="A1"), _item("b", "done", MOVED, iid="B1")]
    assert state.autotag_problems(_st(items, slices), BATCH) == [NO_READY.format("b")]


def test_every_item_moved_and_no_slices_reads_as_no_slices_recorded() -> None:
    items = [_item("a", "done", MOVED, iid="A1"), _item("b", "done", MOVED, iid="B1")]
    assert state.autotag_problems(_st(items), BATCH) == [f"batch {BATCH} has no slices recorded"]


def test_dropped_items_are_still_excluded() -> None:
    items = [_item("a", "done", iid="A1"), _item("b", "dropped", iid="B1")]
    assert state.autotag_problems(_st(items, dict(READY_A)), BATCH) == []


@pytest.mark.parametrize(
    ("status", "evidence", "expected"),
    [
        ("done", f"moved: {OTHER}", True),
        ("done", f" Moved to {OTHER}", True),
        ("done", f"MOVED : {OTHER} item 3", True),
        ("done", f"removed: {OTHER}", False),
        ("done", f"unmoved: {OTHER}", False),
        ("done", "", False),
        ("todo", f"moved: {OTHER}", False),
        ("dropped", f"moved: {OTHER}", False),
    ],
)
def test_is_moved(status: str, evidence: str, expected: bool) -> None:
    item = _item("b", status, evidence)
    assert state.is_moved(item, _st([item])) is expected
