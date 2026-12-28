"""G-1228 orchestrator harness, track ledger-a (OH-8..OH-11): inbox, item move, answered-ask
search, scope answers, live evidence before verified. Every test runs on a tmp state dir."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
BATCH = "fasttrack/batch-x"
OTHER = "fasttrack/batch-y"
SPEC = "G-0103-live@v1"
SPEC_TEXT = """# G-0103-live v1

## 10. Acceptance table
| Row | Check | Expected | Evidence path |
|---|---|---|---|
| L1 | `live:` dashboard GMV vs read-only query, sample shop and client shop A, 1 % | match | e/l1 |
| L2 | unit test | passes | e/l2 |

## 11. Items and orchestration order
| Item | What | Acceptance | Wave |
|---|---|---|---|
| LV-1 | gmv | L1 | W1 |
| LV-2 | plain | L2 | W1 |
"""


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


state = _load("oh_a_state", REPO / "fasttrack" / "state.py")
brief_rules = _load("oh_a_brief_rules", REPO / "fasttrack" / "bin" / "brief_rules.py")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    design = tmp_path / "design" / "grills" / "G-0103-live"
    design.mkdir(parents=True)
    (design / "v1.md").write_text(SPEC_TEXT)
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("JULI_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.setenv("JULI_DESIGN_DIR", str(tmp_path / "design"))
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _state() -> dict:
    return json.loads((state.state_dir() / "STATE.json").read_text())


def _events() -> list[dict]:
    p = state.state_dir() / "events.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def _item(item_id: str) -> dict:
    return next(i for i in _state()["items"] if i["id"] == item_id)


def _ask(text: str, *extra: str, batch: str = BATCH, session: str = "s1") -> int:
    return state.main(["ask", text, "--batch", batch, "--session", session, *extra])


# ---- OH-8 inbox --------------------------------------------------------------------------


def test_inbox_lists_open_asks_of_three_sessions_oldest_first(env, capsys):
    assert (
        _ask(
            "which colour for the badge",
            "--rec",
            "blue",
            "--goals",
            "G-SPEED:0 G-AUTO:0 G-NOBLOCK:0 G-REAL:0 G-LINKED:0 G-ONE-CALC:0",
            session="a",
        )
        == 0
    )
    assert _ask("order of the waves", batch=OTHER, session="b") == 0
    assert _ask("migration number to claim", session="c") == 0
    assert state.main(["answer", "Q2", "wave one first"]) == 0
    capsys.readouterr()
    assert state.main(["inbox"]) == 0
    out = capsys.readouterr().out
    assert "inbox: 2 open" in out
    assert out.index("Q1") < out.index("Q3") and "Q2" not in out
    assert "recommend: blue" in out and f"batch={BATCH}" in out and "session=c" in out


def test_inbox_run_is_one_cmdlint_clean_script_with_a_result_write_per_command(env, capsys):
    cmd = "cd /tmp && echo hello"
    assert _ask("run the hello check", "--run", cmd, "--expect", "hello", session="a") == 0
    assert _ask("second check", "--run", "echo two", "--expect", "two", session="b") == 0
    assert _ask("plain question without a command", session="c") == 0
    capsys.readouterr()
    assert state.main(["inbox", "--run"]) == 0
    out = capsys.readouterr().out
    lines = [x for x in out.splitlines() if x and not x.startswith("#")]
    assert len(lines) == 4  # two commands, each followed by its result write
    assert lines[0] == cmd and "state.py answer Q1" in lines[1]
    assert lines[2] == "echo two" and "state.py answer Q2" in lines[3]
    lint = _load("oh_a_cmdlint", REPO / "fasttrack" / "bin" / "cmdlint.py")
    assert [lint.lint(x) for x in lines] == [[], [], [], []]
    assert "Q3" not in out


def test_ask_run_refuses_a_command_that_fails_cmdlint_or_has_no_expect(env, capsys):
    assert _ask("bad one", "--run", "git push origin --tags", "--expect", "x") == 1
    assert "cmdlint" in capsys.readouterr().err
    assert _ask("no expect", "--run", "echo hi") == 1
    assert "--expect" in capsys.readouterr().err
    assert _state()["asks"] == []


def test_inbox_commands_are_read_only(env):
    _ask("question one", "--run", "echo one", "--expect", "one")
    path = state.state_dir() / "STATE.json"
    before, ev = path.read_bytes(), len(_events())
    assert state.main(["inbox"]) == 0 and state.main(["inbox", "--run"]) == 0
    assert path.read_bytes() == before and len(_events()) == ev


# ---- OH-9 item move ----------------------------------------------------------------------


def _two_batches() -> None:
    state.main(["batch", BATCH, "--owns", "a/"])
    state.main(["batch", OTHER, "--owns", "b/"])


def test_item_move_keeps_id_and_history_and_logs_one_event(env, capsys):
    _two_batches()
    assert (
        state.main(
            ["item", "add", BATCH, "G1", "--track", "t1", "--text", "gap", "--severity", "critical"]
        )
        == 0
    )
    assert state.main(["item", "set", "G1", "--status", "doing"]) == 0
    assert state.main(["item", "move", "G1", "--to", OTHER, "--track", "t9"]) == 0
    items = [i for i in _state()["items"] if i["id"] == "G1"]
    assert len(items) == 1
    it = items[0]
    assert (it["batch"], it["track"], it["status"], it["severity"]) == (
        OTHER,
        "t9",
        "doing",
        "critical",
    )
    assert [m["batch"] for m in it["moves"]] == [BATCH]
    assert len([e for e in _events() if e["kind"] == "item-move"]) == 1


def test_item_move_refuses_unknown_batch_unknown_id_and_clash(env, capsys):
    _two_batches()
    state.main(["item", "add", BATCH, "G1", "--track", "t1", "--text", "gap"])
    state.main(["item", "add", OTHER, "G1", "--track", "t1", "--text", "copy"])
    capsys.readouterr()
    assert state.main(["item", "move", "G1", "--to", "fasttrack/nope", "--batch", BATCH]) == 1
    assert "unknown batch" in capsys.readouterr().err
    assert state.main(["item", "move", "ZZ", "--to", OTHER]) == 1
    assert "no item ZZ" in capsys.readouterr().err
    assert state.main(["item", "move", "G1", "--to", OTHER, "--batch", BATCH]) == 1
    assert "already has an item G1" in capsys.readouterr().err
    assert len(_state()["items"]) == 2
    assert not [e for e in _events() if e["kind"] == "item-move"]


# ---- OH-10 answered-ask search, answer --scope -------------------------------------------


def test_ask_prints_an_answered_ask_with_the_same_terms_and_still_files(env, capsys):
    _ask("which spec version applies to the registry rename", session="a")
    state.main(["answer", "Q1", "version two applies"])
    capsys.readouterr()
    rc = _ask("registry rename: should the spec version be v2 or v3 for tracks", session="b")
    out = capsys.readouterr().out
    assert rc == 0 and "answered before, Q1" in out and "version two applies" in out
    assert len(_state()["asks"]) == 2


def test_ask_prints_nothing_for_an_unrelated_question(env, capsys):
    _ask("which spec version applies to the registry rename", session="a")
    state.main(["answer", "Q1", "version two applies"])
    capsys.readouterr()
    assert _ask("colour of the sidebar badge", session="b") == 0
    assert "answered before" not in capsys.readouterr().out


def test_answer_scope_stores_a_field_and_an_event_flag(env):
    _ask("add the export tab to this batch")
    _ask("which colour")
    assert state.main(["answer", "Q1", "yes, add it", "--scope"]) == 0
    assert state.main(["answer", "Q2", "blue"]) == 0
    asks = {a["id"]: a for a in _state()["asks"]}
    assert asks[1]["scope_answer"] is True and "scope_answer" not in asks[2]
    assert [e.get("scope") for e in _events() if e["kind"] == "answer"] == [True, None]


# ---- OH-11 live evidence before verified -------------------------------------------------


def _to_review(item_id: str, row: str) -> Path:
    state.main(
        [
            "item",
            "add",
            BATCH,
            item_id,
            "--track",
            "t1",
            "--text",
            "x",
            "--spec",
            SPEC,
            "--row",
            row,
        ]
    )
    state.main(["item", "set", item_id, "--status", "review"])
    report = Path("report.md")
    report.write_text("PASS")
    return report


def test_verified_on_a_number_row_is_refused_without_live_and_accepted_with_it(env, capsys):
    report = _to_review("LV-1", "LV-1")
    capsys.readouterr()
    args = ["item", "set", "LV-1", "--status", "verified", "--report", str(report)]
    assert state.main(args) == 1
    assert "--live" in capsys.readouterr().err and _item("LV-1")["status"] == "review"
    assert state.main([*args, "--live", "missing.txt"]) == 1
    assert "does not exist" in capsys.readouterr().err
    Path("live.txt").write_text("gmv match")
    assert state.main([*args, "--live", "live.txt"]) == 0
    it = _item("LV-1")
    assert it["status"] == "verified" and it["live"].endswith("live.txt")


def test_verified_on_a_plain_row_needs_no_live_and_live_without_verified_is_refused(env, capsys):
    report = _to_review("LV-2", "LV-2")
    capsys.readouterr()
    assert state.main(["item", "set", "LV-2", "--status", "done", "--live", "x"]) == 1
    assert "--live goes with" in capsys.readouterr().err
    assert state.main(["item", "set", "LV-2", "--status", "verified", "--report", str(report)]) == 0


def test_parse_live_rows_reads_only_the_check_cell_prefix(env):
    assert state.parse_live_rows(SPEC_TEXT) == {"L1"}
    assert (
        state.parse_live_rows("## 10. x\n| Row | Check |\n|---|---|\n| A1 | not live: no |\n")
        == set()
    )


def test_brief_rules_prints_the_live_comparison_row_for_a_number_brief(env, tmp_path, capsys):
    brief = tmp_path / "b.md"
    brief.write_text("Row L1 live: dashboard GMV matches the query")
    assert brief_rules.main([str(brief), "--memory-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "| LIVE-CMP |" in out and "read-only comparison" in out and "--live" in out
    brief.write_text("rename a button label")
    assert brief_rules.main([str(brief), "--memory-dir", str(tmp_path)]) == 0
    assert "LIVE-CMP" not in capsys.readouterr().out
