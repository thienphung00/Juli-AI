"""A batch that ships in two PRs: `autotag_problems` is judged for the PR being labelled, a track
of a later PR is deferred on purpose (`state.py batch B --later-track T`), and an auto-tag approval
covers the PR it was given for (switch `AUTOTAG_APPROVAL_SCOPE`). Temporary state, no network."""

from __future__ import annotations

import argparse
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


state = _load("autotag_two_prs_state", REPO / "fasttrack" / "state.py")
B = "fasttrack/batch-x"


@pytest.fixture(autouse=True)
def _tmp_state(tmp_path, monkeypatch):
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(tmp_path / "state"))


def _approve(st, pr=None, *, legacy=False):
    """The approval as `autotag approve` records it, or an old fact without a `pr` key."""
    if legacy:
        st["facts"][f"autotag:{B}"] = {"value": "approved", "decision": 1}
        return
    args = argparse.Namespace(batch=B, approved_by="owner 2026-12-27", quote="ship it")
    if pr is not None:
        st["batches"].setdefault(B, {})["pr"] = pr
    assert state.autotag_approve(st, args) == 0


def _slice(st, track, state_="ready", pr=41, *, with_pr=True):
    rec = {"state": state_}
    if with_pr:
        rec["pr"] = pr
    st["slices"][f"{B}/{track}"] = rec


def _item(st, track, status="verified"):
    st["items"].append({"id": f"I-{track}", "batch": B, "track": track, "status": status})


def _two_pr_batch(st, *, defer=True, approve=True):
    """PR 41 carries t1 + t2 (ready); owner-screen ships in a later PR and has no ready line."""
    st["batches"][B] = {"pr": 41, "notes": []}
    for t in ("t1", "t2"):
        _item(st, t)
        _slice(st, t)
    _item(st, "owner-screen")
    if defer:
        st["batches"][B]["later_tracks"] = ["owner-screen"]
    if approve:
        _approve(st)


def test_two_pr_batch_labels_the_first_pr_with_the_later_track_deferred():
    with state.locked_state() as st:
        _two_pr_batch(st)
        assert state.autotag_problems(st, B) == []
        assert state.deferred_tracks(st, B) == ["owner-screen"]


def test_a_track_of_the_same_pr_that_is_unready_still_refuses():
    with state.locked_state() as st:
        _two_pr_batch(st)
        del st["slices"][f"{B}/t2"]
        probs = state.autotag_problems(st, B)
    assert len(probs) == 1 and "slice t2 has no recorded ready line" in probs[0]


def test_a_track_without_ready_line_and_without_later_track_refuses_and_names_the_command():
    with state.locked_state() as st:
        _two_pr_batch(st, defer=False)
        probs = state.autotag_problems(st, B)
    assert len(probs) == 1 and "owner-screen" in probs[0]
    assert f"state.py batch {B} --later-track owner-screen" in probs[0]


def test_the_deferred_mark_clears_when_the_track_records_ready(tmp_path):
    with state.locked_state() as st:
        _two_pr_batch(st)
        # the second PR: its track records ready; `ready` clears the mark
        state.clear_later_track(st, B, "owner-screen")
        assert st["batches"][B].get("later_tracks") in (None, [])
        probs = state.autotag_problems(st, B)  # PR 41: owner-screen is now simply unready
    assert any("owner-screen" in p for p in probs)


def test_second_pr_earlier_tracks_done_for_the_first_pr_do_not_block():
    with state.locked_state() as st:
        _two_pr_batch(st, approve=False)
        for t in ("t1", "t2"):
            _slice(st, t, "done", pr=41)
        st["batches"][B]["pr"] = 42
        st["batches"][B]["later_tracks"] = []
        _slice(st, "owner-screen", "ready", pr=42)
        _approve(st)  # re-approved for the second PR
        assert state.autotag_problems(st, B) == []


def test_second_pr_with_its_own_track_unready_refuses():
    with state.locked_state() as st:
        _two_pr_batch(st, approve=False)
        for t in ("t1", "t2"):
            _slice(st, t, "done", pr=41)
        st["batches"][B]["pr"] = 42
        st["batches"][B]["later_tracks"] = []
        _approve(st)
        probs = state.autotag_problems(st, B)
    assert len(probs) == 1
    assert "slice owner-screen has no recorded ready line" in probs[0]


def test_old_slice_records_without_a_pr_behave_as_before():
    with state.locked_state() as st:
        st["batches"][B] = {"notes": []}
        _approve(st, legacy=True)
        _item(st, "t1")
        _slice(st, "t1", with_pr=False)
        assert state.autotag_problems(st, B) == []
        _item(st, "t2")  # no ready line: refuses exactly as before
        assert [p for p in state.autotag_problems(st, B) if "t2" in p]
        _slice(st, "t2", "done", with_pr=False)
        assert state.autotag_problems(st, B) == []


def test_every_track_deferred_and_none_ready_still_refuses():
    with state.locked_state() as st:
        st["batches"][B] = {"pr": 41, "later_tracks": ["t1", "t2"], "notes": []}
        _item(st, "t1")
        _item(st, "t2")
        _approve(st)
        probs = state.autotag_problems(st, B)
    assert probs == [f"batch {B} has no ready slice for PR #41"]


def test_the_approval_condition_is_untouched_in_every_case():
    with state.locked_state() as st:
        _two_pr_batch(st, approve=False)
        probs = state.autotag_problems(st, B)
        assert len(probs) == 1 and "owner has not approved auto-tag" in probs[0]
        st["batches"][B]["later_tracks"] = []
        probs = state.autotag_problems(st, B)
        assert any("owner has not approved auto-tag" in p for p in probs)
        assert any("owner-screen" in p for p in probs)
        st["facts"][f"autotag:{B}"] = {"value": "pending", "decision": 1}  # not 'approved'
        assert any("owner has not approved" in p for p in state.autotag_problems(st, B))
        st["facts"][f"autotag:{B}"] = {"value": "approved"}  # no decision behind it
        assert any("owner has not approved" in p for p in state.autotag_problems(st, B))


# ---- --later-track command ------------------------------------------------------------------


def test_later_track_refused_for_a_track_that_already_has_a_ready_line():
    with state.locked_state() as st:
        _two_pr_batch(st)
        msg = state.later_track_problem(st, B, "t1")
    assert msg and "t1" in msg and "ready" in msg
    with state.locked_state() as st:
        _two_pr_batch(st)
        assert state.later_track_problem(st, B, "owner-screen") is None


def monkeypatch_argv(argv):
    sys.argv = argv


def test_the_batch_command_records_refuses_and_prints_later_tracks(capsys):
    with state.locked_state() as st:
        _two_pr_batch(st, defer=False)
    monkeypatch_argv(["state.py", "batch", B, "--later-track", "owner-screen,t3"])
    assert state.main() == 0
    assert "later tracks of" in capsys.readouterr().out
    with state.locked_state(write=False) as st:
        assert state.deferred_tracks(st, B) == ["owner-screen", "t3"]
    monkeypatch_argv(["state.py", "batch", B, "--later-track", "t1"])  # t1 is ready for PR 41
    assert state.main() == 1
    assert "already has a ready line" in capsys.readouterr().err


def test_ledger_and_autotag_check_show_the_deferred_tracks(capsys):
    with state.locked_state() as st:
        _two_pr_batch(st)
        text = state.render_ledger(st, B)
    assert "later tracks (deferred to a later PR): owner-screen" in text
    monkeypatch_argv(["state.py", "autotag", "check", B])
    assert state.main() == 0
    out = capsys.readouterr().out
    assert f"autotag: OK {B}" in out and "deferred: owner-screen" in out


# ---- approval scope ---------------------------------------------------------------------------


def _first_pr_done_then_second_pr(st):
    _two_pr_batch(st)
    for t in ("t1", "t2"):
        _slice(st, t, "done", pr=41)
    st["batches"][B]["pr"] = 42
    st["batches"][B]["later_tracks"] = []
    _slice(st, "owner-screen", "ready", pr=42)


def test_scope_pr_a_later_pr_needs_the_approval_again(monkeypatch):
    monkeypatch.setattr(state, "AUTOTAG_APPROVAL_SCOPE", "pr")
    with state.locked_state() as st:
        _two_pr_batch(st)
        assert st["facts"][f"autotag:{B}"]["pr"] == 41  # bound at approve time
        _first_pr_done_then_second_pr(st)
        probs = state.autotag_problems(st, B)
        assert len(probs) == 1
        assert "PR #41" in probs[0] and f"state.py autotag approve {B}" in probs[0]
        _approve(st)  # recorded again for PR 42
        assert st["facts"][f"autotag:{B}"]["pr"] == 42
        assert state.autotag_problems(st, B) == []


def test_scope_batch_one_approval_covers_every_pr(monkeypatch):
    monkeypatch.setattr(state, "AUTOTAG_APPROVAL_SCOPE", "batch")
    with state.locked_state() as st:
        _two_pr_batch(st)
        _first_pr_done_then_second_pr(st)
        assert state.autotag_problems(st, B) == []


def test_old_approval_without_a_pr_keeps_working_for_a_single_pr_batch(monkeypatch):
    monkeypatch.setattr(state, "AUTOTAG_APPROVAL_SCOPE", "pr")
    with state.locked_state() as st:
        st["batches"][B] = {"pr": 41, "notes": []}
        _approve(st, legacy=True)
        _item(st, "t1")
        _slice(st, "t1")
        assert state.autotag_problems(st, B) == []
        _slice(st, "t1", "done")
        assert state.autotag_problems(st, B) == []


def test_an_approval_before_any_pr_binds_to_the_first_pr_that_records_ready(monkeypatch):
    monkeypatch.setattr(state, "AUTOTAG_APPROVAL_SCOPE", "pr")
    with state.locked_state() as st:
        st["batches"][B] = {"notes": []}
        _approve(st)
        assert st["facts"][f"autotag:{B}"]["pr"] is None
        state.bind_approval_to_pr(st, B, 41)
        assert st["facts"][f"autotag:{B}"]["pr"] == 41
        state.bind_approval_to_pr(st, B, 42)  # only the first
        assert st["facts"][f"autotag:{B}"]["pr"] == 41
        # an old fact (no pr key) is never bound
        st["facts"][f"autotag:{B}"] = {"value": "approved", "decision": 1}
        state.bind_approval_to_pr(st, B, 42)
        assert "pr" not in st["facts"][f"autotag:{B}"]


def test_scope_pr_is_strict_the_approval_for_a_not_yet_done_pr_does_not_cover_another(
    monkeypatch,
):
    monkeypatch.setattr(state, "AUTOTAG_APPROVAL_SCOPE", "pr")
    with state.locked_state() as st:
        _two_pr_batch(st)  # approved for 41, tracks ready (not done)
        st["batches"][B]["pr"] = 43
        for t in ("t1", "t2"):
            _slice(st, t, "ready", pr=43)
        probs = state.autotag_problems(st, B)
        assert len(probs) == 1 and "was for PR #41; PR #43 needs it recorded again" in probs[0]
        # one of A's slices done, one ready: still refused (not "any done")
        _slice(st, "t1", "done", pr=41)
        _slice(st, "t2", "ready", pr=41)
        st["batches"][B]["pr"] = 42
        assert any("was for PR #41" in p for p in state.autotag_problems(st, B))


def test_an_old_approval_without_a_pr_key_refuses_once_the_batch_has_a_second_pr(monkeypatch):
    monkeypatch.setattr(state, "AUTOTAG_APPROVAL_SCOPE", "pr")
    with state.locked_state() as st:
        st["batches"][B] = {"pr": 42, "notes": []}
        _approve(st, legacy=True)
        _item(st, "t1")
        _item(st, "owner-screen")
        _slice(st, "t1", "done", pr=41)
        _slice(st, "owner-screen", "ready", pr=42)
        probs = state.autotag_problems(st, B)
    assert len(probs) == 1
    assert "no PR recorded and the batch has slices for PR #41" in probs[0]


# ---- readiness is tied to the current PR ------------------------------------------------------


def test_no_track_ready_for_this_pr_refuses_even_if_an_earlier_pr_is_done():
    with state.locked_state() as st:
        st["batches"][B] = {"pr": 42, "later_tracks": ["t2"], "notes": []}
        _item(st, "t1")
        _item(st, "t2")
        _slice(st, "t1", "done", pr=41)
        _approve(st)
        probs = state.autotag_problems(st, B)
    assert probs == [f"batch {B} has no ready slice for PR #42"]


def test_a_track_ready_for_another_pr_must_be_recorded_ready_for_this_one():
    with state.locked_state() as st:
        _two_pr_batch(st, approve=False)
        st["batches"][B]["pr"] = 42
        _approve(st)  # approved for 42
        _slice(st, "t1", "ready", pr=41)  # ready for the other PR, not done
        _slice(st, "t2", "ready", pr=42)
        probs = state.autotag_problems(st, B)
        assert probs == [
            "slice t1 is ready for PR #41, not PR #42: record it ready for PR #42 "
            "(state.py ready t1 --pr 42)"
        ]
        _slice(st, "t1", "done", pr=41)  # done for an earlier PR: ignored
        assert state.autotag_problems(st, B) == []


def test_slice_records_without_a_pr_count_for_any_pr_as_before():
    with state.locked_state() as st:
        st["batches"][B] = {"pr": 42, "notes": []}
        _item(st, "t1")
        _slice(st, "t1", "ready", with_pr=False)
        _approve(st)
        assert state.autotag_problems(st, B) == []


def test_pr_numbers_are_compared_as_ints_and_garbage_is_refused():
    with state.locked_state() as st:
        _two_pr_batch(st)
        st["slices"][f"{B}/t1"]["pr"] = "41"  # hand-edited string
        st["facts"][f"autotag:{B}"]["pr"] = "41"
        assert state.autotag_problems(st, B) == []
        st["slices"][f"{B}/t1"]["pr"] = "forty-one"
        probs = state.autotag_problems(st, B)
        assert probs == ["slice t1 has an unreadable PR number 'forty-one' (state.py ready)"]
        st["slices"][f"{B}/t1"]["pr"] = 41
        st["facts"][f"autotag:{B}"]["pr"] = "x"
        assert any("was for PR #x" in p for p in state.autotag_problems(st, B))


# ---- `ready` through the command --------------------------------------------------------------


@pytest.fixture()
def ready_env(tmp_path, monkeypatch):
    r = tmp_path / "r"
    r.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(r)], check=True)
    monkeypatch.chdir(r)
    monkeypatch.setattr(state, "ready_gate_check", lambda *a, **k: (None, "a" * 40, "fast"))
    rep = tmp_path / "report.md"
    rep.write_text(
        "## Acceptance\n| id | requirement | source | verification | evidence |\n"
        "|---|---|---|---|---|\n| A1 | req | src | ver | test_x passes |\n"
    )

    def ready(track: str, pr: int) -> int:
        return state.main(
            [
                "ready",
                track,
                "--report",
                str(rep),
                "--pr",
                str(pr),
                "--batch",
                B,
                "--branch",
                "main",
            ]
        )

    return ready


def test_ready_clears_the_later_track_mark_and_binds_the_pending_approval(ready_env, capsys):
    with state.locked_state() as st:
        st["batches"][B] = {"pr": 41, "later_tracks": ["owner-screen", "t9"], "notes": []}
        _item(st, "owner-screen")
        _approve(st)
        st["facts"][f"autotag:{B}"]["pr"] = None  # approved before any PR
    assert ready_env("owner-screen", 41) == 0
    out = capsys.readouterr().out
    assert "later tracks (deferred to a later PR): t9" in out
    with state.locked_state(write=False) as st:
        assert st["batches"][B]["later_tracks"] == ["t9"]
        assert st["facts"][f"autotag:{B}"]["pr"] == 41
        assert st["slices"][f"{B}/owner-screen"]["pr"] == 41


def test_ready_for_a_different_pr_than_the_batch_record_is_refused(ready_env, capsys):
    with state.locked_state() as st:
        st["batches"][B] = {"pr": 41, "notes": []}
    assert ready_env("t1", 42) == 1
    err = capsys.readouterr().err
    assert "--pr 42 differs from the batch record's PR #41" in err
    assert f"state.py batch {B} --pr 42" in err
    with state.locked_state(write=False) as st:
        assert f"{B}/t1" not in st["slices"]


def test_ready_sets_the_batch_pr_when_the_record_has_none(ready_env):
    with state.locked_state() as st:
        st["batches"][B] = {"notes": []}
    assert ready_env("t1", 41) == 0
    with state.locked_state(write=False) as st:
        assert st["batches"][B]["pr"] == 41
