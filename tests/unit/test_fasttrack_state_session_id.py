"""batch-1221-ledger-cost C1/C2: every ledger event carries the writing Claude Code session's id
when one is set, the field stays optional, and the ledger keeps working on a mixed events.jsonl
(older worktree copies of state.py write events without it). No network, no database."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
BATCH = "fasttrack/batch-x"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


state = _load("sid_state", REPO / "fasttrack" / "state.py")


@pytest.fixture()
def sdir(tmp_path, monkeypatch):
    d = tmp_path / "state"
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(d))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    return d


def _events(d: Path) -> list[dict]:
    return [json.loads(x) for x in (d / "events.jsonl").read_text().splitlines()]


def test_event_stamps_the_session_id_when_the_environment_has_one(sdir, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-1")
    state.event("item-status", batch=BATCH, id="I1", status="doing")
    assert _events(sdir)[-1]["session_id"] == "sess-1"


def test_event_without_a_session_has_no_session_id_field(sdir, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "  ")  # blank counts as unset
    state.event("item-status", batch=BATCH, id="I1", status="doing")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    state.event("item-status", batch=BATCH, id="I1", status="done")
    assert all("session_id" not in e for e in _events(sdir))


def test_an_explicit_session_id_is_never_overwritten(sdir, monkeypatch):
    """record_session (the SessionStart hook) passes the session it registers."""
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "the-caller")
    state.event("session-seen", session_id="the-registered-one", batch=None)
    assert _events(sdir)[-1]["session_id"] == "the-registered-one"


def test_the_ledger_works_on_a_mixed_events_log(sdir, monkeypatch, capsys):
    """An older copy writes without session_id, a new one with it; every reader still runs."""
    assert state.main(["batch", BATCH, "--session", "s"]) == 0
    assert state.main(["item", "add", BATCH, "I1", "--track", "t1", "--text", "x"]) == 0
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-2")
    assert state.main(["item", "set", "I1", "--status", "doing"]) == 0
    with open(sdir / "events.jsonl", "a") as f:  # a line from a pre-change copy, by hand
        f.write(
            json.dumps(
                {
                    "at": state.now(),
                    "kind": "item-status",
                    "batch": BATCH,
                    "id": "I1",
                    "status": "doing",
                }
            )
            + "\n"
        )
    assert state.main(["item", "set", "I1", "--status", "done", "--evidence", "e"]) == 0
    ev = [e for e in _events(sdir) if e["kind"] == "item-status"]
    assert [e.get("session_id") for e in ev] == ["sess-2", None, "sess-2"]
    for cmd in (["ledger", "--batch", BATCH], ["show"], ["check", "--batch", BATCH]):
        assert state.main(cmd) == 0, cmd
    assert "I1" in capsys.readouterr().out
