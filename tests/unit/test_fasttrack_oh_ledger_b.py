"""G-1228 orchestrator harness, track ledger-b (OH-1, OH-2, OH-7): session roles and the event
cursor, the goal block, the audit. Every test runs on a tmp state dir."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
BATCH = "fasttrack/batch-x"
OTHER = "fasttrack/batch-y"
GOALS = "G-SPEED:0 G-AUTO:0 G-NOBLOCK:0 G-REAL:0 G-LINKED:0 G-ONE-CALC:0"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


state = _load("oh_b_state", REPO / "fasttrack" / "state.py")


def _seed(batches: dict[str, str] | None = None) -> None:
    """Register batches without git: write them straight into a fresh STATE.json."""
    with state.locked_state() as st:
        for name, status in (batches or {BATCH: "building", OTHER: "building"}).items():
            st["batches"][name] = {"status": status, "notes": [], "updated_at": state.now()}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("JULI_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.setenv("JULI_DESIGN_DIR", str(tmp_path / "design"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.chdir(tmp_path)
    _seed()
    return tmp_path


def _state() -> dict:
    return json.loads((state.state_dir() / "STATE.json").read_text())


def _events() -> list[dict]:
    p = state.state_dir() / "events.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def _later_clock(monkeypatch) -> None:
    """A write in the same second as the setup would rewrite identical bytes; with now() moved
    on, any write changes updated_at, so a digest comparison catches it."""
    monkeypatch.setattr(state, "now", lambda: "2099-01-01T00:00:00Z")


def _digest() -> tuple[str, str]:
    d = state.state_dir()
    out = []
    for name in ("STATE.json", "events.jsonl"):
        p = d / name
        out.append(hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else "-")
    return out[0], out[1]


# ---- OH-1 role / seen / session id -----------------------------------------------------


def test_role_records_role_batches_and_session_id_with_one_event(env, capsys):
    rc = state.main(
        [
            "role",
            "orchestrator",
            "--session",
            "orch-a",
            "--batch",
            f"{BATCH},{OTHER}",
            "--session-id",
            "sid-123",
        ]
    )
    assert rc == 0
    s = _state()["sessions"]["orch-a"]
    assert s["harness_role"] == "orchestrator"
    assert s["harness_batches"] == [BATCH, OTHER]
    assert s["session_id"] == "sid-123"
    roles = [e for e in _events() if e["kind"] == "role"]
    assert len(roles) == 1
    assert roles[0]["session"] == "orch-a" and roles[0]["role"] == "orchestrator"
    assert "orch-a" in capsys.readouterr().out


def test_role_rerun_is_idempotent_and_writes_no_second_event(env):
    args = ["role", "executor", "--session", "ex-1", "--batch", BATCH]
    assert state.main(args) == 0
    before = _state()["sessions"]["ex-1"]
    assert state.main(args) == 0
    after = _state()["sessions"]["ex-1"]
    assert before == after
    assert len([e for e in _events() if e["kind"] == "role"]) == 1


def test_role_later_session_id_fills_the_binding(env):
    assert state.main(["role", "executor", "--session", "ex-1", "--batch", BATCH]) == 0
    assert "session_id" not in _state()["sessions"]["ex-1"]
    assert (
        state.main(
            ["role", "executor", "--session", "ex-1", "--batch", BATCH, "--session-id", "sid-9"]
        )
        == 0
    )
    assert _state()["sessions"]["ex-1"]["session_id"] == "sid-9"
    assert len([e for e in _events() if e["kind"] == "role"]) == 2


def test_second_orchestrator_on_a_batch_is_refused_with_the_holder_named(env, capsys):
    assert state.main(["role", "orchestrator", "--session", "orch-a", "--batch", BATCH]) == 0
    capsys.readouterr()
    rc = state.main(["role", "orchestrator", "--session", "orch-b", "--batch", f"{OTHER},{BATCH}"])
    assert rc == 1
    err = capsys.readouterr().err
    assert "REFUSED" in err and "orch-a" in err and BATCH in err
    assert "orch-b" not in _state()["sessions"]
    # an executor on the same batch is fine, and so is the orchestrator on another batch
    assert state.main(["role", "executor", "--session", "ex-1", "--batch", BATCH]) == 0
    assert state.main(["role", "orchestrator", "--session", "orch-b", "--batch", OTHER]) == 0


def test_orchestrator_holder_that_is_not_live_does_not_block(env):
    assert state.main(["role", "orchestrator", "--session", "orch-a", "--batch", BATCH]) == 0
    with state.locked_state() as st:
        st["sessions"]["orch-a"]["role_at"] = "2020-01-01T00:00:00Z"
        st["sessions"]["orch-a"]["seen_at"] = "2020-01-01T00:00:00Z"
    assert state.main(["role", "orchestrator", "--session", "orch-b", "--batch", BATCH]) == 0


def test_role_refuses_an_unknown_batch_and_a_bad_role(env, capsys):
    assert state.main(["role", "executor", "--session", "ex-1", "--batch", "fasttrack/nope"]) == 1
    assert "fasttrack/nope" in capsys.readouterr().err
    assert "ex-1" not in _state()["sessions"]
    with pytest.raises(SystemExit):
        state.main(["role", "owner", "--session", "ex-1", "--batch", BATCH])


def test_seen_sets_the_cursor_to_the_last_event_id(env):
    assert state.main(["role", "executor", "--session", "ex-1", "--batch", BATCH]) == 0
    state.main(["ask", "first question", "--batch", BATCH, "--session", "x"])
    state.main(["ask", "another unrelated thing", "--batch", BATCH, "--session", "x"])
    n = len(_events())
    assert _state()["sessions"]["ex-1"]["cursor"] < n
    assert state.main(["seen", "--session", "ex-1"]) == 0
    assert _state()["sessions"]["ex-1"]["cursor"] == n
    assert len(_events()) == n  # seen itself writes no event


def test_seen_refuses_a_session_with_no_role(env, capsys):
    assert state.main(["seen", "--session", "ghost"]) == 1
    assert "role" in capsys.readouterr().err
    assert "ghost" not in _state()["sessions"]


def test_role_session_resolves_a_name_or_a_bound_session_id(env):
    state.main(["role", "executor", "--session", "ex-1", "--batch", BATCH, "--session-id", "u-1"])
    st = _state()
    assert state.role_session(st, "ex-1")[0] == "ex-1"
    assert state.role_session(st, "u-1")[0] == "ex-1"
    assert state.role_session(st, "nobody") == (None, None)


# ---- OH-2 goal -------------------------------------------------------------------------


def _goal(session: str, capsys) -> str:
    capsys.readouterr()
    assert state.main(["goal", "--session", session]) == 0
    return capsys.readouterr().out


def _item(batch: str, item_id: str, *extra: str, text: str = "build it") -> None:
    assert state.main(["item", "add", batch, item_id, "--track", "t1", "--text", text, *extra]) == 0


SPEC = "G-0105-goal@v1"
SPEC_TEXT = """# G-0105-goal v1

## 11. Items and orchestration order
| Item | What | Acceptance | Wave |
|---|---|---|---|
| GL-1 | one | — | W1 |
| GL-2 | two | — | W1 |
| GL-3 | three | — | W2 |
"""


def _spec(env: Path) -> None:
    d = env / "design" / "grills" / "G-0105-goal"
    d.mkdir(parents=True)
    (d / "v1.md").write_text(SPEC_TEXT)


def test_goal_lists_every_section_in_order(env, capsys):
    _spec(env)
    state.main(["role", "orchestrator", "--session", "orch-a", "--batch", BATCH])
    _item(BATCH, "GL-1", "--spec", SPEC, "--row", "GL-1", "--wave", "1", text="first item")
    _item(BATCH, "R-1", text="under review")
    state.main(["item", "set", "R-1", "--status", "review"])
    _item(OTHER, "X-1", text="other batch item")
    state.main(["ask", "which colour for the badge", "--batch", BATCH, "--session", "orch-a"])
    with state.locked_state() as st:
        st["tags"].append(
            {
                "tag": "fasttrack-deploy-1",
                "sha": "a" * 40,
                "at": "2026-01-01T00:00:00Z",
                "conclusion": "success",
                "live_job": "success",
            }
        )
    out = _goal("orch-a", capsys)
    heads = [
        "goal orch-a: orchestrator",
        "next items:",
        "unclaimed spec rows (wave):",
        "in review, no verifier report:",
        "deployed, no live result:",
        "open asks:",
        "new since you last looked:",
    ]
    pos = [out.index(h) for h in heads]
    assert pos == sorted(pos)
    assert "GL-1 (batch-x) first item" in out
    assert "X-1" not in out  # another batch's item
    assert f"{SPEC} W1: GL-2" in out and "GL-3" not in out  # only the session's wave
    assert "R-1 (batch-x)" in out
    assert "fasttrack-deploy-1" in out
    assert "Q1 (batch-x) which colour for the badge" in out
    assert len(out.rstrip("\n")) <= state.GOAL_MAX_CHARS


def test_goal_is_read_only_and_does_not_move_the_cursor(env, capsys, monkeypatch):
    state.main(["role", "executor", "--session", "ex-1", "--batch", BATCH])
    state.main(["ask", "which colour for the badge", "--batch", BATCH, "--session", "b"])
    state.main(["answer", "Q1", "blue"])
    before = _digest()
    cursor = _state()["sessions"]["ex-1"]["cursor"]
    _later_clock(monkeypatch)
    _goal("ex-1", capsys)
    _goal("ex-1", capsys)
    capsys.readouterr()
    assert state.main(["goal", "--session", "ex-1", "--full"]) == 0
    assert _digest() == before
    assert _state()["sessions"]["ex-1"]["cursor"] == cursor


def test_h3_answer_by_another_session_shows_until_seen(env, capsys):
    state.main(["role", "orchestrator", "--session", "orch-a", "--batch", BATCH])
    state.main(["ask", "may the export tab ship now", "--batch", BATCH, "--session", "orch-a"])
    state.main(["seen", "--session", "orch-a"])
    # session B records the owner's answer after A's cursor
    assert state.main(["answer", "Q1", "yes, ship the export tab"]) == 0
    out = _goal("orch-a", capsys)
    new = out[out.index("new since you last looked:") :]
    assert "Q1 answered: yes, ship the export tab" in new
    assert not any(m["kind"] == "msg" for m in _events())  # no message sent
    assert state.main(["seen", "--session", "orch-a"]) == 0
    out = _goal("orch-a", capsys)
    assert "Q1 answered" not in out[out.index("new since you last looked:") :]


def test_goal_new_since_shows_decisions_closed_items_gaps_tags_and_live(env, capsys):
    state.main(["role", "executor", "--session", "ex-1", "--batch", BATCH])
    _item(BATCH, "A-1")
    state.main(["seen", "--session", "ex-1"])
    state.main(
        [
            "decide",
            "ship the badge in blue",
            "--batch",
            BATCH,
            "--goals",
            GOALS,
            "--component",
            "all",
            "--consistent",
        ]
    )
    state.main(["item", "set", "A-1", "--status", "done"])
    _item(BATCH, "GAP-new-thing")
    _item(OTHER, "GAP-elsewhere")
    state.main(["tag-record", "fasttrack-deploy-2", "b" * 40, "--session", "x"])
    state.main(["live-result", "fasttrack-deploy-2", "--new", "0", "--pre", "0", "--metrics", "3"])
    out = _goal("ex-1", capsys)
    new = out[out.index("new since you last looked:") :]
    assert "D1: ship the badge in blue" in new
    assert "closed A-1 (batch-x)" in new
    assert "new gap GAP-new-thing (batch-x)" in new
    assert "GAP-elsewhere" not in new
    assert "tag fasttrack-deploy-2" in new
    assert "live fasttrack-deploy-2: new 0" in new


def test_goal_new_since_caps_at_ten_lines_then_a_count(env, capsys):
    state.main(["role", "executor", "--session", "ex-1", "--batch", BATCH])
    for n in range(13):
        state.main(["tag-record", f"fasttrack-deploy-t{n}", f"{n:040x}", "--session", "x"])
    out = _goal("ex-1", capsys)
    new = out[out.index("new since you last looked:") :].splitlines()
    assert len([x for x in new if x.startswith("  tag ")]) == 10
    assert "  … +3 more (goal --full)" in new
    capsys.readouterr()
    assert state.main(["goal", "--session", "ex-1", "--full"]) == 0
    full = capsys.readouterr().out
    assert all(f"tag fasttrack-deploy-t{n}" in full for n in range(13)) and "more" not in full


def test_goal_new_since_puts_an_answer_ahead_of_twelve_earlier_events(env, capsys):
    state.main(["role", "orchestrator", "--session", "orch-a", "--batch", BATCH])
    state.main(["ask", "may the export tab ship now", "--batch", BATCH, "--session", "orch-a"])
    state.main(["seen", "--session", "orch-a"])
    for n in range(12):
        state.main(
            ["tag-record", f"fasttrack-deploy-e{n:02d}", f"{n + 200:040x}", "--session", "x"]
        )
    assert state.main(["answer", "Q1", "yes, ship the export tab"]) == 0
    new = _goal("orch-a", capsys).split("new since you last looked:\n", 1)[1].splitlines()
    assert new[0] == "  Q1 answered: yes, ship the export tab"  # ranked first, though newest
    assert new[1] == "  tag fasttrack-deploy-e00"  # then the rest by time
    assert new[-1] == "  … +3 more (goal --full)"


def test_goal_cap_on_a_large_ledger_trims_the_lowest_section_first(env, capsys):
    state.main(["role", "orchestrator", "--session", "orch-a", "--batch", BATCH])
    _busy("orch-a")
    out = _goal("orch-a", capsys).rstrip("\n")
    assert len(out) <= state.GOAL_MAX_CHARS
    assert "…" in out
    # every header survives; the lowest sections lose their lines before the higher ones
    for h in ("next items:", "open asks:", "new since you last looked:"):
        assert h in out
    asks = out[out.index("open asks:") :]
    assert "Q1 " not in asks.split("new since")[0]
    assert "T-000" in out


def _busy(session: str) -> None:
    """A batch as busy as the real ledger's busiest: 300 next items, 79 open asks, 20 tags."""
    with state.locked_state() as st:
        for n in range(300):
            st["items"].append(
                {
                    "id": f"T-{n:03d}",
                    "batch": BATCH,
                    "track": "t1",
                    "status": "todo",
                    "text": "a long synthetic item text " * 3,
                    "at": state.now(),
                }
            )
        for n in range(1, 80):
            st["asks"].append(
                {
                    "id": n,
                    "batch": BATCH,
                    "session": session,
                    "status": "open",
                    "text": f"synthetic question number {n} " * 3,
                    "at": state.now(),
                }
            )
        st["tags"] += [
            {
                "tag": f"fasttrack-deploy-busy{n:02d}",
                "sha": f"{n:040x}",
                "at": f"2026-01-{n + 1:02d}T00:00:00Z",
                "conclusion": "success",
                "live_job": "success",
                **({"live": {"new": 0}} if n == 0 else {}),
            }
            for n in range(20)
        ]


def test_h3_new_answer_survives_the_cap_on_a_busy_batch(env, capsys):
    state.main(["role", "orchestrator", "--session", "orch-a", "--batch", BATCH])
    _busy("orch-a")
    state.main(["ask", "may the export tab ship now", "--batch", BATCH, "--session", "orch-a"])
    state.main(["seen", "--session", "orch-a"])
    for n in range(7):  # seven more news lines after the cursor: eight in all, under the 10
        state.main(["tag-record", f"fasttrack-deploy-new{n}", f"{n + 100:040x}", "--session", "x"])
    assert state.main(["answer", "Q80", "yes, ship the export tab"]) == 0
    capsys.readouterr()
    assert state.main(["goal", "--session", "orch-a", "--full"]) == 0
    assert len(capsys.readouterr().out) > state.GOAL_MAX_CHARS  # the cap really bites
    out = _goal("orch-a", capsys).rstrip("\n")
    assert len(out) <= state.GOAL_MAX_CHARS
    new = out[out.index("new since you last looked:") :]
    assert "Q80 answered: yes, ship the export tab" in new
    # the other sections gave way first: every news line is shown, none hidden
    assert all(f"tag fasttrack-deploy-new{n}" in new for n in range(7))
    assert "more" not in new
    # every trimmed section says how much it hid and how to see it
    assert "more (goal --full)" in out.split("new since")[0]


def test_goal_new_since_is_trimmed_last_and_keeps_its_first_lines():
    secs = [
        ["head"],
        ["a:"] + [f"  a{n}" for n in range(30)],
        ["new:"] + [f"  n{n}" for n in range(30)],
    ]
    out = state.cap_sections(secs, 90, order=(1, 2), keep={2: 3}, limits={2: 10})
    assert len(out) <= 90
    # "a" lost every line before "new" went below its limit, and "new" kept its first three
    assert "new:\n  n0\n  n1\n  n2\n" in out and out.endswith("more (goal --full)")
    assert "a:\n  … +30 more (goal --full)" in out and "  a0" not in out


def test_cap_sections_keeps_short_blocks_whole():
    secs = [["head"], ["a:", "  1", "  2"], ["b:", "  3"]]
    assert state.cap_sections(secs, 100) == "head\na:\n  1\n  2\nb:\n  3"
    capped = state.cap_sections(secs, 20)
    assert len(capped) <= 20 and capped.startswith("head\na:") and "…" in capped


def test_goal_without_a_role_prints_a_hint_and_exits_zero(env, capsys):
    out = _goal("nobody", capsys)
    assert len(out.strip().splitlines()) == 1 and "role" in out


def test_goal_finds_the_session_by_its_bound_session_id(env, capsys):
    state.main(["role", "executor", "--session", "ex-1", "--batch", BATCH, "--session-id", "u-7"])
    assert "goal ex-1: executor" in _goal("u-7", capsys)


# ---- OH-7 audit ------------------------------------------------------------------------

OLD = "2020-01-01T00:00:00Z"


def _audit_ledger(env: Path) -> None:
    """One finding of every class (and some non-findings), written straight into the state."""
    _spec(env)
    _seed(
        {
            "fasttrack/batch-merged": "merged",
            "fasttrack/batch-gone": "abandoned",
            "fasttrack/batch-old": "merged",
        }
    )
    with state.locked_state() as st:
        items = st["items"]

        def add(item_id: str, batch: str, status: str, **kw) -> None:
            items.append(
                {
                    "id": item_id,
                    "batch": batch,
                    "track": "t1",
                    "status": status,
                    "text": "x",
                    "at": OLD,
                    "updated_at": kw.pop("updated_at", OLD),
                    **kw,
                }
            )

        add("S-1", BATCH, "doing")  # 1 stale
        add("S-2", BATCH, "doing", updated_at=state.now())  # fresh: not stale
        add("D-1", BATCH, "done")  # 2 done, no verifier report
        add("D-2", BATCH, "done", report="/r.md")  # has one
        add("D-3", BATCH, "done", evidence=f"moved: {OTHER}")  # moved, not built here
        add("D-4", BATCH, "done", evidence="Triage: covered by D-1")
        add("D-5", BATCH, "done", evidence="superseded by D-1")
        add("GL-1", BATCH, "todo", spec=SPEC, row="GL-1", wave=1)  # 4 GL-2 unclaimed in W1
        add("LIVE-0101T0000Z", BATCH, "todo")  # 5 duplicate LIVE rows
        add("LIVE-0101T0000Z", OTHER, "todo")
        add("M-1", "fasttrack/batch-merged", "todo")  # 6 open in a merged batch
        add("M-2", "fasttrack/batch-merged", "done")
        add("LIVE-0101T0000Z", "fasttrack/batch-merged", "todo")  # copy: reported once (5)
        add("LIVE-0101T0000Z", "fasttrack/batch-old", "todo")  # its batch's only open row
        st["tags"] += [
            {
                "tag": "fasttrack-deploy-old",
                "sha": "1" * 40,
                "at": "2019-01-01T00:00:00Z",
                "conclusion": "success",
            },  # before live checks existed: not a finding
            {
                "tag": "fasttrack-deploy-a",
                "sha": "2" * 40,
                "at": "2020-01-01T00:00:00Z",
                "conclusion": "success",
                "live_job": "success",
                "live": {"new": 0},
            },
            {
                "tag": "fasttrack-deploy-b",
                "sha": "3" * 40,
                "at": "2020-01-02T00:00:00Z",
                "conclusion": "success",
                "live_job": "success",
            },  # 3b live check ran, no live result recorded
            {
                "tag": "fasttrack-deploy-d",
                "sha": "5" * 40,
                "at": "2020-01-04T00:00:00Z",
                "conclusion": "success",
            },  # 3 no live check recorded
            {
                "tag": "fasttrack-deploy-c",
                "sha": "4" * 40,
                "at": "2020-01-03T00:00:00Z",
                "conclusion": "success",
                "live_waiver": {"approved_by": "owner"},
            },
        ]
        st["asks"] += [
            {"id": 1, "batch": BATCH, "status": "open", "text": "old question", "at": OLD},  # 7
            {"id": 2, "batch": BATCH, "status": "open", "text": "new one", "at": state.now()},
            {
                "id": 3,
                "batch": BATCH,
                "status": "answered",
                "text": "scope?",
                "at": OLD,
                "answer": "add the tab",
                "scope_answer": True,
            },  # 8 no spec cites Q3
            {
                "id": 4,
                "batch": BATCH,
                "status": "answered",
                "text": "scope too",
                "at": OLD,
                "answer": "cited",
                "scope_answer": True,
            },
        ]
    (env / "design" / "grills" / "G-0105-goal" / "v2.md").write_text("Carries Q4 and OH-Q3.\n")


def _audit(capsys, *extra: str) -> str:
    capsys.readouterr()
    assert state.main(["audit", *extra]) == 0
    return capsys.readouterr().out


def test_audit_reports_each_class_with_stable_keys(env, capsys):
    _audit_ledger(env)
    out = _audit(capsys)
    for cls, _title in state.AUDIT_CLASSES:
        assert f"{cls} (" in out
    for key in (
        f"[stale:S-1@{BATCH}]",
        f"[done-no-verifier:{BATCH}]",
        "[tag-live-unrecorded:fasttrack-deploy-b]",
        "[tag-no-live:fasttrack-deploy-d]",
        f"[unclaimed-rows:{SPEC}@W1]",
        "[live-dupes:LIVE-0101T0000Z]",
        "[open-in-closed:fasttrack/batch-merged]",
        "[ask-open:Q1]",
        "[scope-no-spec:Q3]",
    ):
        assert key in out, key
    for absent in (
        "S-2",
        "D-2",
        "D-3",
        "D-4",
        "D-5",
        "[open-in-closed:fasttrack/batch-old]",
        "fasttrack-deploy-old",
        "fasttrack-deploy-c",
        "Q2]",
        "Q4]",
        "batch-gone",
    ):
        assert absent not in out, absent
    assert "audit: 9 findings" in out
    assert f"[done-no-verifier:{BATCH}] 1 items: D-1\n" in out
    assert "[open-in-closed:fasttrack/batch-merged] fasttrack/batch-merged (merged): M-1\n" in out
    assert "LIVE-0101T0000Z: 4 open rows, 2 in closed batches" in out
    assert "live_job success, no live result recorded" in out
    assert "fasttrack-deploy-d (2020-01-04T00:00:00Z): no live check recorded" in out
    keys = [f.key for f in state.audit_findings(_state())]
    assert keys == [f.key for f in state.audit_findings(_state())]  # stable


README = """| Spec | Title | Current | Status | Ledger batch |
|---|---|---|---|---|
| G-0105-goal | Goal | v2 | approved (owner) | — |
| G-0106-draft | Draft | v3 | draft | — |
"""


def test_audit_reports_an_item_on_a_superseded_spec_version_not_as_missing_rows(env, capsys):
    _spec(env)
    (env / "design" / "grills" / "G-0105-goal" / "v2.md").write_text(
        SPEC_TEXT.replace("v1", "v2").replace("| GL-1 |", "| GL-9 |")
    )
    (env / "design" / "README.md").write_text(README)
    assert state.current_specs() == {"G-0105-goal": 2}  # a draft row is not current
    _item(BATCH, "GL-1", "--spec", SPEC, "--row", "GL-1", "--wave", "1")  # cites v1
    _item(BATCH, "GL-2", "--spec", "G-0105-goal@v2", "--row", "GL-2", "--wave", "1")
    out = _audit(capsys)
    assert "[cites-superseded-spec:G-0105-goal@v1] 1 open items cite G-0105-goal@v1" in out
    assert "current is v2: GL-1" in out
    assert "unclaimed-rows:G-0105-goal@v1" not in out  # not flagged as missing
    assert "[unclaimed-rows:G-0105-goal@v2@W1] G-0105-goal@v2 W1: GL-9" in out
    state.main(["role", "executor", "--session", "ex-1", "--batch", BATCH])
    goal = _goal("ex-1", capsys)
    assert "G-0105-goal@v1 W1" not in goal and "G-0105-goal@v2 W1: GL-9" in goal


def test_audit_without_file_is_read_only(env, capsys, monkeypatch):
    _audit_ledger(env)
    before = _digest()
    _later_clock(monkeypatch)
    _audit(capsys)
    assert _digest() == before


def test_audit_file_files_each_finding_once_and_a_second_run_files_nothing(env, capsys):
    _audit_ledger(env)
    out = _audit(capsys, "--file")
    assert "audit --file: filed 9, already filed 0" in out
    st = _state()
    gaps = [i for i in st["items"] if i.get("audit_key")]
    assert len(gaps) == 9 and len({i["audit_key"] for i in gaps}) == 9
    assert all(i["id"].startswith("GAP-audit-") and i["severity"] for i in gaps)
    by_key = {i["audit_key"]: i for i in gaps}
    # a finding that names an open batch is filed there; others in the holding batch
    assert by_key[f"stale:S-1@{BATCH}"]["batch"] == BATCH
    assert by_key["open-in-closed:fasttrack/batch-merged"]["batch"] == state.AUDIT_BATCH
    assert by_key["tag-no-live:fasttrack-deploy-d"]["batch"] == state.AUDIT_BATCH
    assert st["batches"][state.AUDIT_BATCH]["status"] == "building"
    adds = [e for e in _events() if e["kind"] == "item-add" and e.get("audit_key")]
    assert len(adds) == 9
    n_items, n_events = len(st["items"]), len(_events())
    out = _audit(capsys, "--file")
    assert "audit --file: filed 0, already filed 9" in out
    assert len(_state()["items"]) == n_items and len(_events()) == n_events


# ---- GAP-audit-later-track -------------------------------------------------------------


def _closed_with_open_item(track: str, later: list[str] | None, status: str = "todo") -> None:
    _seed({"fasttrack/batch-shut": "merged"})
    with state.locked_state() as st:
        st["items"].append(
            {
                "id": "I-1",
                "batch": "fasttrack/batch-shut",
                "track": track,
                "status": status,
                "text": "x",
                "at": OLD,
                "updated_at": OLD,
            }
        )
        if later is not None:
            st["batches"]["fasttrack/batch-shut"]["later_tracks"] = later


def _open_in_closed() -> list:
    return [f for f in state.audit_findings(_state()) if f.cls == "open-in-closed"]


def test_audit_treats_an_item_on_a_later_track_as_deferred(env):
    _closed_with_open_item("harness", ["harness"])
    assert _open_in_closed() == []


def test_audit_still_reports_an_open_item_on_a_normal_track(env):
    _closed_with_open_item("t1", ["harness"])
    assert [f.subject for f in _open_in_closed()] == ["fasttrack/batch-shut"]


def test_audit_reports_a_track_that_was_un_deferred(env):
    _closed_with_open_item("harness", ["harness"])
    with state.locked_state() as st:
        assert state.clear_later_track(st, "fasttrack/batch-shut", "harness")
    assert len(_open_in_closed()) == 1


@pytest.mark.parametrize("status", ["doing", "review"])
def test_audit_still_reports_work_in_flight_on_a_later_track(env, status):
    _closed_with_open_item("harness", ["harness"], status)
    assert len(_open_in_closed()) == 1
