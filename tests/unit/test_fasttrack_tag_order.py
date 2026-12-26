"""GAP-train-does-not-record-tags: tag readers order by tag time; refresh records train tags.

`tags` in state is in RECORD order. A tag recorded late (by hand, after newer tags) used to become
"the last tag" for the live gate, `check`, `show` and the ledger header. Fake tags only: no client
data, no network, no real state."""

from __future__ import annotations

import datetime as dt
import importlib.util
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[2]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


state = _load("tag_order_state", REPO / "fasttrack" / "state.py")

OLD = "fasttrack-deploy-20261225T1114Z"
NEW = "fasttrack-deploy-20261226T0405Z"
NOW = dt.datetime(2026, 12, 26, 6, 0, tzinfo=dt.UTC)


def _tag(tag: str, at: str, **extra) -> dict:
    return {"tag": tag, "sha": "a" * 40, "at": at, "conclusion": "success", "run_id": 1, **extra}


def _clean(new: int = 0) -> dict:
    return {
        "deploy_conclusion": "success",
        "live_job": "success",
        "live": {"new": new, "pre": 0, "metrics": 24, "run_id": 1},
    }


def _late_record_state(newest_new: int = 0) -> dict:
    """The newest tag was recorded first; an older tag was recorded by hand afterwards."""
    return {
        "tags": [
            _tag(NEW, "2026-12-26T04:20:52Z", **_clean(newest_new)),
            _tag(OLD, "2026-12-26T05:14:37Z", live_job="success"),
        ],
        "batches": {},
        "migrations": {},
        "facts": {},
    }


def test_tags_sort_by_the_stamp_in_the_tag_name_not_by_record_order():
    st = _late_record_state()
    assert [t["tag"] for t in state.tags_by_time(st)] == [OLD, NEW]
    assert state.tag_time_key({"tag": "fasttrack-deploy-20261226T040530Z"}) == "20261226T040530"
    # a tag without a stamp falls back to its record time
    assert state.tag_time_key({"tag": "odd", "at": "2026-12-26T04:20:52Z"}) == "20261226T042052"


def test_the_live_gate_judges_the_newest_tag_when_an_older_tag_was_recorded_later():
    problems, notes = state.live_gate(_late_record_state(), now_ts=NOW)
    assert problems == []
    assert NEW in notes[0] and OLD not in notes[0]


def test_the_live_gate_refuses_on_the_newest_tags_mismatches_despite_a_later_clean_record():
    st = _late_record_state(newest_new=2)
    st["tags"][1].update(_clean(0))
    problems, _ = state.live_gate(st, now_ts=NOW)
    assert problems and NEW in problems[0]


def test_the_live_gate_counts_its_wait_from_the_tag_time_not_the_record_time():
    # tagged 04:05Z, recorded five hours later: at 09:30Z the 60 minutes are long over
    st = {"tags": [_tag(NEW, "2026-12-26T09:20:00Z", live_job="success")]}
    late = dt.datetime(2026, 12, 26, 9, 30, tzinfo=dt.UTC)
    problems, _ = state.live_gate(st, now_ts=late)
    assert problems and "no live result" in problems[0]


def test_show_and_the_ledger_header_name_the_newest_tag():
    st = _late_record_state()
    assert any(NEW in line for line in state._header_extras(st, "fasttrack/x"))
    assert not any(OLD in line for line in state._header_extras(st, "fasttrack/x"))


def test_check_warns_about_a_pending_newest_tag_hidden_behind_a_later_record():
    st = {**state.empty_state(), **_late_record_state()}
    st["tags"][0]["conclusion"] = "pending"
    st["deploy_branch"] = {"tip": "b" * 40}
    block, _ = state.blockers(st, session=None, branch=None, batch=None)
    assert any(NEW in line and "no result yet" in line for line in block)


def test_the_previous_deployed_tag_is_the_older_one_by_tag_time(monkeypatch):
    st = _late_record_state()
    st["tags"][0]["sha"] = "c" * 40  # the newest tag; the late-recorded older one keeps "a" * 40
    st["batches"] = {"fasttrack/x": {"status": "merged", "head": "d" * 40, "base": "e" * 40}}
    asked: list[tuple[str, str]] = []

    def is_ancestor(a: str, b: str) -> bool:
        asked.append((a, b))
        return b == "c" * 40

    monkeypatch.setattr(state, "is_ancestor", is_ancestor)
    contained, fresh = state.batches_in_tag(st, NEW)
    # in the newest tag, not in the older tag before it: fresh. Before the fix no tag came
    # "before" the newest one in list order, so the older tag was never asked about.
    assert contained == ["fasttrack/x"] and fresh == ["fasttrack/x"]
    assert ("d" * 40, "a" * 40) in asked


def test_refresh_would_record_only_remote_tags_newer_than_the_newest_recorded_one():
    st = _late_record_state()
    remote = {
        OLD: "1" * 40,
        NEW: "2" * 40,
        "fasttrack-deploy-20261224T0100Z": "3" * 40,  # older and unrecorded: history stays out
        "fasttrack-deploy-20261226T0700Z": "4" * 40,
        "fasttrack-deploy-20261226T0600Z": "5" * 40,
        "fasttrack-deploy-20261226T0800Z": "short",  # not a full sha
        "v1.0": "6" * 40,  # not a deploy stamp
    }
    assert state.unrecorded_remote_tags(st, remote) == [
        ("fasttrack-deploy-20261226T0600Z", "5" * 40),
        ("fasttrack-deploy-20261226T0700Z", "4" * 40),
    ]


def test_a_state_without_tags_imports_no_remote_history():
    assert state.unrecorded_remote_tags({"tags": []}, {NEW: "2" * 40, OLD: "1" * 40}) == []


def test_remote_deploy_tags_prefers_the_peeled_sha_of_an_annotated_tag(monkeypatch):
    out = (
        f"{'1' * 40}\trefs/tags/{OLD}\n"
        f"{'2' * 40}\trefs/tags/{NEW}\n"
        f"{'3' * 40}\trefs/tags/{NEW}^{{}}\n"
    )
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout=out, stderr=""),
    )
    assert state.remote_deploy_tags() == {OLD: "1" * 40, NEW: "3" * 40}
