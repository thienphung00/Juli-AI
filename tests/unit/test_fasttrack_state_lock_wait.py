"""The state lock never hangs for good and names its holder (GAP-deploy-watch-holds-state-lock).

On 2026-12-25 the lock was stuck for 3.5 hours: the Mac slept with a holder frozen, and every
other session blocked without a message. A writer holds the lock for milliseconds, so a long
wait is a fault to report, not to sit out.
"""

from __future__ import annotations

import fcntl
import importlib.util
import json
import os
import sys
import time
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


state = _load("state_lock_wait", REPO / "fasttrack" / "state.py")


@pytest.fixture()
def state_dir(tmp_path, monkeypatch) -> Path:
    d = tmp_path / "state"
    d.mkdir()
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(d))
    return d


@pytest.fixture()
def held(state_dir):
    """Another open file description holds the lock, as a frozen process would."""
    other = open(state_dir / "STATE.lock", "w")  # noqa: SIM115 - held across the test
    fcntl.flock(other, fcntl.LOCK_EX)
    (state_dir / state.LOCK_HOLDER_FILE).write_text(
        json.dumps({"pid": 4242, "at": time.time() - 75, "cmd": "state.py item set"})
    )
    yield other
    fcntl.flock(other, fcntl.LOCK_UN)
    other.close()


def test_a_blocked_writer_stops_with_the_holder_and_its_age(held, state_dir, monkeypatch, capsys):
    monkeypatch.setenv("JULI_STATE_LOCK_WAIT_S", "0.3")
    monkeypatch.setattr(state, "LOCK_NOTICE_S", 0.05)
    before = (state_dir / "STATE.json").exists()
    with pytest.raises(SystemExit) as stop, state.locked_state() as st:
        st["facts"] = {"never": "written"}
    message = str(stop.value)
    assert "pid 4242 (state.py item set)" in message
    assert "held 7" in message  # 75 s and counting
    assert "Nothing was written" in message
    assert "waiting for the state lock, held by pid 4242" in capsys.readouterr().err
    assert (state_dir / "STATE.json").exists() is before


def test_the_hook_wait_stays_silent_and_short(held, capsys):
    start = time.monotonic()
    with pytest.raises(TimeoutError), state.locked_state(wait_s=0.1):
        pass
    assert time.monotonic() - start < 2
    assert capsys.readouterr().err == ""


def test_a_holder_without_a_note_is_still_reported(held, state_dir, monkeypatch):
    (state_dir / state.LOCK_HOLDER_FILE).unlink()
    monkeypatch.setenv("JULI_STATE_LOCK_WAIT_S", "0.1")
    with pytest.raises(SystemExit) as stop, state.locked_state():
        pass
    assert "an unknown process" in str(stop.value)


def test_the_holder_note_exists_only_while_the_lock_is_held(state_dir):
    note = state_dir / state.LOCK_HOLDER_FILE
    with state.locked_state() as st:
        st["facts"]["k"] = "v"
        seen = json.loads(note.read_text())
        assert seen["pid"] == os.getpid()
        assert f"pid {os.getpid()}" in state.lock_holder(state_dir)
    assert not note.exists()
    assert state.read_state()["facts"]["k"] == "v"


def test_the_note_is_cleared_when_the_body_raises(state_dir):
    with pytest.raises(RuntimeError), state.locked_state():
        raise RuntimeError("boom")
    assert not (state_dir / state.LOCK_HOLDER_FILE).exists()
    with state.locked_state(wait_s=0.5):  # and the lock itself is free again
        pass


def test_a_bad_wait_setting_falls_back_to_the_default(monkeypatch):
    monkeypatch.setenv("JULI_STATE_LOCK_WAIT_S", "soon")
    assert state._lock_max_wait() == state.LOCK_MAX_WAIT_S
    monkeypatch.delenv("JULI_STATE_LOCK_WAIT_S")
    assert state._lock_max_wait() == state.LOCK_MAX_WAIT_S == 120.0
