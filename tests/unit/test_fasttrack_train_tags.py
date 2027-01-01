"""GAP-train-tags-backfill: the ledger records every deploy tag the train pushes from GitHub.

The train tags from GitHub Actions, where there is no ledger. `refresh` used to record only remote
tags NEWER than the newest recorded one, so a hand-recorded newer tag hid every older train tag,
and `deploy_watch` / `done` then refused or silently skipped it. The back-fill floor is now the
OLDEST recorded tag's time; a command that names a tag back-fills before refusing it; `tag-result`
on an unknown tag is refused and writes nothing. Fake tags, fake `git ls-remote` and fake GitHub
reads only: no network, no client data, no real state (fasttrack/state.py,
fasttrack/bin/deploy_watch.py)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[2]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


dw = _load("train_tags_deploy_watch", REPO / "fasttrack" / "bin" / "deploy_watch.py")
state = dw.state  # the state module deploy_watch itself uses

FIRST = "fasttrack-deploy-20261224T0100Z"  # the oldest recorded tag: the floor
HAND_NEWER = "fasttrack-deploy-20261226T0405Z"  # recorded by hand
TRAIN_OLDER = "fasttrack-deploy-20261225T0406Z"  # the train's tag, older, never recorded
BEFORE_FLOOR = "fasttrack-deploy-20261201T0000Z"  # history from before the ledger
OLD_HISTORY = "fasttrack-deploy-20261130T0000Z"  # pre-ledger too, later than BEFORE_FLOOR
GONE = "fasttrack-deploy-20261225T0900Z"  # origin does not have it
SHA = {
    FIRST: "1" * 40,
    HAND_NEWER: "2" * 40,
    TRAIN_OLDER: "3" * 40,
    BEFORE_FLOOR: "4" * 40,
    OLD_HISTORY: "5" * 40,
}


def _tag(tag: str, at: str) -> dict:
    return {
        "tag": tag,
        "sha": SHA[tag],
        "session": "s",
        "at": at,
        "conclusion": "success",
        "run_id": 1,
    }


def _hand_recorded_state() -> dict:
    """FIRST by the tag script; HAND_NEWER recorded by hand; TRAIN_OLDER never recorded."""
    return {
        **state.empty_state(),
        "tags": [
            _tag(FIRST, "2026-12-24T01:01:00Z"),
            _tag(HAND_NEWER, "2026-12-26T04:20:00Z"),
        ],
    }


class Box:
    """A temp state dir with fake origin tags and a fake GitHub deploy-run read."""

    def __init__(self, tmp_path: Path, monkeypatch, remote, runs=None):
        self.dir = tmp_path / "state"
        self.dir.mkdir()
        monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(self.dir))
        self.run_reads: list[str] = []
        self.runs = runs if runs is not None else {}
        monkeypatch.setattr(state, "remote_deploy_tags", remote)
        monkeypatch.setattr(state, "remote_tip", lambda: "f" * 40)
        monkeypatch.setattr(state, "deploy_run_for_tag", self._run)
        monkeypatch.setattr(
            state.subprocess,
            "run",
            lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr=""),
        )

    def _run(self, tag: str):
        self.run_reads.append(tag)
        return self.runs.get(tag)

    def put(self, st: dict) -> None:
        (self.dir / "STATE.json").write_text(json.dumps(st))

    def get(self) -> dict:
        return json.loads((self.dir / "STATE.json").read_text())

    def events(self) -> list[dict]:
        """The tag events (`refresh` also logs tip-moved, which is not about tags)."""
        p = self.dir / "events.jsonl"
        rows = [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []
        return [e for e in rows if e["kind"] in ("tag", "tag-result", "screen-due")]


def _remote(*tags: str):
    return lambda: {t: SHA[t] for t in tags}


def _success(run_id: int) -> dict:
    return {"id": run_id, "status": "completed", "conclusion": "success", "html_url": "u"}


# ---- (a) the floor -------------------------------------------------------------------------


def test_a_hand_recorded_newer_tag_no_longer_hides_an_older_train_tag():
    st = _hand_recorded_state()
    remote = {t: SHA[t] for t in (BEFORE_FLOOR, FIRST, TRAIN_OLDER, HAND_NEWER)}
    # TRAIN_OLDER is older than the newest recorded tag: the old rule left it out
    assert state.unrecorded_remote_tags(st, remote) == [(TRAIN_OLDER, SHA[TRAIN_OLDER])]


def test_tags_from_before_the_oldest_recorded_tag_stay_out():
    st = _hand_recorded_state()
    assert state.unrecorded_remote_tags(st, {BEFORE_FLOOR: SHA[BEFORE_FLOOR]}) == []
    # a tag a command names is recorded whatever its time: naming it is not importing history
    assert state.unrecorded_remote_tags(st, {BEFORE_FLOOR: SHA[BEFORE_FLOOR]}, BEFORE_FLOOR) == [
        (BEFORE_FLOOR, SHA[BEFORE_FLOOR])
    ]


def test_a_fresh_empty_state_imports_nothing(tmp_path, monkeypatch):
    box = Box(tmp_path, monkeypatch, _remote(FIRST, TRAIN_OLDER, HAND_NEWER))
    st = state.empty_state()
    assert state.unrecorded_remote_tags(st, {FIRST: SHA[FIRST]}) == []
    assert state.refresh(st) == []
    assert st["tags"] == [] and box.run_reads == []
    assert [e for e in box.events() if e["kind"] == "tag"] == []


def test_refresh_records_the_older_train_tag_once_with_one_run_read(tmp_path, monkeypatch):
    box = Box(
        tmp_path,
        monkeypatch,
        _remote(BEFORE_FLOOR, FIRST, TRAIN_OLDER, HAND_NEWER),
        runs={TRAIN_OLDER: _success(41)},
    )
    st = _hand_recorded_state()
    assert state.refresh(st) == []
    assert state.refresh(st) == []  # a second refresh records and reads nothing more
    assert [t["tag"] for t in state.tags_by_time(st)] == [FIRST, TRAIN_OLDER, HAND_NEWER]
    added = next(t for t in st["tags"] if t["tag"] == TRAIN_OLDER)
    assert added["sha"] == SHA[TRAIN_OLDER] and added["session"] == "refresh"
    assert box.run_reads == [TRAIN_OLDER]  # one deploy-run read per newly recorded tag
    kinds = [(e["kind"], e["tag"]) for e in box.events()]
    assert kinds == [("tag", TRAIN_OLDER), ("tag-result", TRAIN_OLDER)]


def test_a_tag_already_recorded_is_not_recorded_again(tmp_path, monkeypatch):
    box = Box(tmp_path, monkeypatch, _remote(FIRST, HAND_NEWER))
    st = _hand_recorded_state()
    assert state.refresh(st) == []
    assert [t["tag"] for t in st["tags"]] == [FIRST, HAND_NEWER]
    assert box.events() == [] and box.run_reads == []


# ---- (b) results of back-filled tags --------------------------------------------------------


def test_a_back_filled_tag_gets_its_result_when_the_run_concludes_later(tmp_path, monkeypatch):
    box = Box(tmp_path, monkeypatch, _remote(FIRST, TRAIN_OLDER, HAND_NEWER))
    st = _hand_recorded_state()
    state.refresh(st)  # no run yet: recorded pending
    t = next(t for t in st["tags"] if t["tag"] == TRAIN_OLDER)
    assert t["conclusion"] == "pending"
    box.runs[TRAIN_OLDER] = {"id": 42, "status": "in_progress", "conclusion": None}
    state.refresh(st)
    assert (t["conclusion"], t["run_id"]) == ("in_progress", 42)
    box.runs[TRAIN_OLDER] = _success(42)
    state.refresh(st)
    assert t["conclusion"] == "success"
    assert [e["kind"] for e in box.events()] == ["tag", "tag-result"]


# ---- network failure -------------------------------------------------------------------------


def test_a_network_failure_warns_and_writes_nothing(tmp_path, monkeypatch):
    def boom():
        raise RuntimeError("no route to origin")

    box = Box(tmp_path, monkeypatch, boom)
    st = _hand_recorded_state()
    warn = state.refresh(st)
    assert any("deploy tags" in w and "no route" in w for w in warn)
    assert [t["tag"] for t in st["tags"]] == [FIRST, HAND_NEWER]
    assert box.events() == [] and box.run_reads == []
    # the command-side back-fill too: a warning, no tag, no event
    box.put(_hand_recorded_state())
    warn = state.ensure_tag_recorded(TRAIN_OLDER)
    assert any("no route" in w for w in warn)
    assert [t["tag"] for t in box.get()["tags"]] == [FIRST, HAND_NEWER]
    assert box.events() == []


def test_git_ls_remote_failing_is_a_warning_not_a_crash(tmp_path, monkeypatch):
    box = Box(tmp_path, monkeypatch, state.remote_deploy_tags)
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=128, stdout="", stderr="x")
    )
    _, warn = state.backfill_tags(_hand_recorded_state())
    assert warn and "deploy tags" in warn[0]
    assert box.events() == []


# ---- (c) tag-result on an unknown tag --------------------------------------------------------


def test_tag_result_on_an_unknown_tag_exits_non_zero_and_writes_nothing(
    tmp_path, monkeypatch, capsys
):
    box = Box(tmp_path, monkeypatch, _remote())
    st = _hand_recorded_state()
    st["slices"] = {"b/s1": {"screen": "required", "at": "2026-12-20T00:00:00Z"}}
    box.put(st)
    before = (box.dir / "STATE.json").read_text()
    assert state.main(["tag-result", GONE, "--conclusion", "success"]) == 1
    err = capsys.readouterr().err
    assert f"REFUSED tag {GONE} is not recorded" in err and "nothing written" in err
    assert (box.dir / "STATE.json").read_text() == before  # no write, no screen-due
    assert box.events() == []


def test_tag_result_on_a_recorded_tag_still_works(tmp_path, monkeypatch):
    box = Box(tmp_path, monkeypatch, _remote())
    box.put(_hand_recorded_state())
    assert state.main(["tag-result", HAND_NEWER, "--conclusion", "failure", "--run-id", "9"]) == 0
    t = next(t for t in box.get()["tags"] if t["tag"] == HAND_NEWER)
    assert (t["conclusion"], t["run_id"]) == ("failure", 9)
    assert [e["kind"] for e in box.events()] == ["tag-result"]


# ---- (d)/(e) deploy_watch and done back-fill before refusing ---------------------------------


def _fake_live(monkeypatch):
    monkeypatch.setattr(
        state,
        "run_live_jobs",
        lambda run_id, **k: {"deploy": "success", "live_job": "skipped", "screen_job": "skipped"},
    )


def test_deploy_watch_on_the_older_train_tag_succeeds_without_a_hand_record(
    tmp_path, monkeypatch, capsys
):
    # the exact case: a hand-recorded NEWER tag, then an OLDER train tag on the remote
    box = Box(
        tmp_path,
        monkeypatch,
        _remote(FIRST, TRAIN_OLDER, HAND_NEWER),
        runs={TRAIN_OLDER: _success(77)},
    )
    _fake_live(monkeypatch)
    box.put(_hand_recorded_state())
    assert dw.main([TRAIN_OLDER, "--once"]) == 0
    t = next(t for t in box.get()["tags"] if t["tag"] == TRAIN_OLDER)
    assert (t["sha"], t["conclusion"], t["run_id"]) == (SHA[TRAIN_OLDER], "success", 77)
    assert [(e["kind"], e["tag"]) for e in box.events()] == [
        ("tag", TRAIN_OLDER),
        ("tag-result", TRAIN_OLDER),
    ]
    assert "REFUSED" not in capsys.readouterr().out
    assert box.run_reads == [TRAIN_OLDER]  # the watch's own read; the back-fill adds none


def test_deploy_watch_refuses_a_tag_origin_does_not_have_and_records_nothing(
    tmp_path, monkeypatch, capsys
):
    box = Box(tmp_path, monkeypatch, _remote(FIRST, HAND_NEWER), runs={GONE: _success(5)})
    _fake_live(monkeypatch)
    box.put(_hand_recorded_state())
    before = (box.dir / "STATE.json").read_text()
    assert dw.main([GONE, "--once"]) == 4
    assert "origin has no such tag" in capsys.readouterr().err
    assert (box.dir / "STATE.json").read_text() == before  # not even updated_at
    assert box.events() == []


def test_deploy_watch_asks_to_re_run_when_origins_tags_are_unreadable(
    tmp_path, monkeypatch, capsys
):
    def boom():
        raise RuntimeError("no route to origin")

    box = Box(tmp_path, monkeypatch, boom, runs={TRAIN_OLDER: _success(5)})
    _fake_live(monkeypatch)
    box.put(_hand_recorded_state())
    before = (box.dir / "STATE.json").read_text()
    assert dw.main([TRAIN_OLDER, "--once"]) == 3
    out = capsys.readouterr().out
    assert "no route" in out and "could not read origin tags: not a deploy failure" in out
    assert box.events() == []
    assert (box.dir / "STATE.json").read_text() == before


def test_deploy_watch_on_a_recorded_tag_reads_no_remote_tags(tmp_path, monkeypatch):
    def boom():
        raise AssertionError("a recorded tag needs no ls-remote")

    box = Box(tmp_path, monkeypatch, boom, runs={HAND_NEWER: _success(8)})
    _fake_live(monkeypatch)
    box.put(_hand_recorded_state())
    assert dw.main([HAND_NEWER, "--once"]) == 0
    assert [e["kind"] for e in box.events()] == ["tag-result"]


@pytest.fixture()
def gitdir(tmp_path, monkeypatch):
    r = tmp_path / "r"
    r.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=r, check=True)
    monkeypatch.chdir(r)
    return r


def _report(tmp_path: Path) -> Path:
    p = tmp_path / "report.md"
    p.write_text(
        "## Acceptance\n| id | check | expected | evidence |\n|---|---|---|---|\n"
        "| A1 | x | y | ok |\n| LIVE | live | match | numbers match |\n"
    )
    return p


def _done(tmp_path: Path, tag: str) -> int:
    rep = _report(tmp_path)
    return state.main(["done", "s1", "--report", str(rep), "--tag", tag, "--batch", "main"])


def test_done_back_fills_the_train_tag_before_refusing(gitdir, tmp_path, monkeypatch, capsys):
    box = Box(
        tmp_path,
        monkeypatch,
        _remote(FIRST, TRAIN_OLDER, HAND_NEWER),
        runs={TRAIN_OLDER: _success(55)},
    )
    box.put(_hand_recorded_state())
    _done(tmp_path, TRAIN_OLDER)  # refused for other reasons (no `ready`), not for the tag
    err = capsys.readouterr().err
    assert "no recorded 'ready'" in err
    assert "not recorded" not in err and "not success" not in err
    t = next(t for t in box.get()["tags"] if t["tag"] == TRAIN_OLDER)
    assert (t["conclusion"], t["run_id"]) == ("success", 55)
    assert box.run_reads == [TRAIN_OLDER]


def test_done_refuses_only_a_tag_origin_does_not_have(gitdir, tmp_path, monkeypatch, capsys):
    box = Box(tmp_path, monkeypatch, _remote(FIRST, HAND_NEWER))
    box.put(_hand_recorded_state())
    before = (box.dir / "STATE.json").read_text()
    assert _done(tmp_path, GONE) == 1
    assert f"tag {GONE} is not recorded and origin has no such tag" in capsys.readouterr().err
    assert (box.dir / "STATE.json").read_text() == before
    assert box.events() == []


# ---- round 2: the floor is stored and never lowered; the cap; refusals write nothing -------


def test_the_floor_is_stored_once_and_a_hand_recorded_pre_floor_tag_does_not_lower_it(
    tmp_path, monkeypatch
):
    box = Box(tmp_path, monkeypatch, _remote(BEFORE_FLOOR, OLD_HISTORY, FIRST, HAND_NEWER))
    box.put(_hand_recorded_state())
    assert state.main(["tag-record", BEFORE_FLOOR, SHA[BEFORE_FLOOR], "--session", "s"]) == 0
    floor = box.get()["deploy_branch"]["tags_floor"]
    assert floor == state.tag_time_key({"tag": FIRST})  # pinned before the older record
    st = box.get()
    assert state.refresh(st) == []
    assert OLD_HISTORY not in {t["tag"] for t in st["tags"]}  # 0 imported
    assert st["deploy_branch"]["tags_floor"] == floor
    refresh_tags = [e for e in box.events() if e["kind"] == "tag" and e["session"] == "refresh"]
    assert refresh_tags == []  # the hand record's own event only


def test_naming_a_pre_floor_tag_to_deploy_watch_does_not_open_the_history(tmp_path, monkeypatch):
    box = Box(
        tmp_path,
        monkeypatch,
        _remote(BEFORE_FLOOR, OLD_HISTORY, FIRST, HAND_NEWER),
        runs={BEFORE_FLOOR: _success(3)},
    )
    _fake_live(monkeypatch)
    box.put(_hand_recorded_state())
    assert dw.main([BEFORE_FLOOR, "--once"]) == 0  # named: recorded whatever its time
    st = box.get()
    assert st["deploy_branch"]["tags_floor"] == state.tag_time_key({"tag": FIRST})
    assert state.refresh(st) == []
    assert OLD_HISTORY not in {t["tag"] for t in st["tags"]}
    assert box.run_reads == [BEFORE_FLOOR]


def test_one_back_fill_records_at_most_the_cap_newest_first_and_warns(tmp_path, monkeypatch):
    many = [f"fasttrack-deploy-20261225T0{h}00Z" for h in range(10)] + [
        f"fasttrack-deploy-20261225T1{h}00Z" for h in range(3)
    ]  # 13 unrecorded tags between FIRST and HAND_NEWER
    remote = {FIRST: SHA[FIRST], HAND_NEWER: SHA[HAND_NEWER]}
    remote.update({t: f"{i + 16:040x}" for i, t in enumerate(many)})
    box = Box(tmp_path, monkeypatch, lambda: remote)
    st = _hand_recorded_state()
    warn = state.refresh(st)
    added = [t["tag"] for t in st["tags"][2:]]
    assert added == sorted(many)[-state.BACKFILL_CAP :]  # the newest 10, oldest first
    assert any("3 more unrecorded deploy tags" in w for w in warn)
    assert len(box.run_reads) == state.BACKFILL_CAP
    assert state.refresh(st) == []  # the next refresh records the other 3
    assert {t["tag"] for t in st["tags"]} >= set(many)


def test_tag_result_back_fills_a_train_tag_first(tmp_path, monkeypatch):
    box = Box(tmp_path, monkeypatch, _remote(FIRST, TRAIN_OLDER, HAND_NEWER))
    box.put(_hand_recorded_state())
    assert state.main(["tag-result", TRAIN_OLDER, "--conclusion", "success", "--run-id", "6"]) == 0
    t = next(t for t in box.get()["tags"] if t["tag"] == TRAIN_OLDER)
    assert (t["conclusion"], t["run_id"], t["session"]) == ("success", 6, "refresh")
    assert box.run_reads == []  # tag-result sets the result itself
    assert [e["kind"] for e in box.events()] == ["tag", "tag-result"]


def test_live_result_refusal_leaves_the_state_file_as_it_was(tmp_path, monkeypatch, capsys):
    box = Box(tmp_path, monkeypatch, _remote(FIRST, HAND_NEWER))
    box.put(_hand_recorded_state())
    before = (box.dir / "STATE.json").read_text()
    args = ["live-result", GONE, "--new", "0", "--pre", "0", "--metrics", "1", "--run-id", "1"]
    assert state.main(args) == 1
    assert "origin has no such tag" in capsys.readouterr().err
    assert (box.dir / "STATE.json").read_text() == before
