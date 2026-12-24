"""Batch 9 tc-goals (owner 2026-12-10, rows C1/C2/C5): every decision and every recommendation is
scored against the repo goals in fasttrack/GOALS.md. `decide` and `ask --rec` need `--goals`
naming every goal with +, 0 or - (a - needs a reason); the ledger shows the marks.
No network, no database: a throwaway git repo and a temp state dir."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
BATCH = "fasttrack/batch-x-goals"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


state = _load("b9_goals_state", REPO / "fasttrack" / "state.py")
GOAL_IDS = ["G-SPEED", "G-AUTO", "G-NOBLOCK", "G-REAL", "G-LINKED", "G-ONE-CALC"]
ALL_ZERO = " ".join(f"{g}:0" for g in GOAL_IDS)


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    r = tmp_path / "r"
    r.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=r, check=True)
    monkeypatch.chdir(r)
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(tmp_path / "state"))
    return r


def st_main(*args: str) -> int:
    return state.main(list(args))


def _state() -> dict:
    return json.loads((state.state_dir() / "STATE.json").read_text())


# ---- C1: one goals file, parsed by state.py -----------------------------------------------------


def test_goals_file_lists_every_goal_with_a_check():
    goals = state.load_goals()
    assert [g.id for g in goals] == GOAL_IDS
    for g in goals:
        assert g.text and g.check, g.id


def test_goals_file_is_linked_from_pipeline_and_glossary():
    for doc in ("PIPELINE.md", "GLOSSARY.md"):
        assert "GOALS.md" in (REPO / "fasttrack" / doc).read_text(), doc


# ---- C2: decide refuses without a full goal line ----------------------------------------------


def test_decide_without_goals_is_refused_and_names_every_goal(repo, capsys):
    assert st_main("decide", "cache per shop", "--batch", BATCH) == 1
    err = capsys.readouterr().err
    assert "REFUSED" in err and "--goals" in err
    for g in GOAL_IDS:
        assert g in err
    assert not (state.state_dir() / "STATE.json").exists() or _state()["decisions"] == []


def test_decide_with_a_missing_goal_names_the_missing_id(repo, capsys):
    partial = " ".join(f"{g}:+" for g in GOAL_IDS if g != "G-REAL")
    assert st_main("decide", "x", "--batch", BATCH, "--goals", partial) == 1
    err = capsys.readouterr().err
    assert "missing G-REAL" in err
    assert "G-SPEED" not in err.split("missing", 1)[1]


def test_decide_with_an_unknown_goal_is_refused(repo, capsys):
    assert st_main("decide", "x", "--batch", BATCH, "--goals", ALL_ZERO + " G-FUN:+") == 1
    assert "unknown G-FUN" in capsys.readouterr().err


def test_decide_with_a_minus_and_no_reason_is_refused(repo, capsys):
    line = ALL_ZERO.replace("G-SPEED:0", "G-SPEED:-")
    assert st_main("decide", "x", "--batch", BATCH, "--goals", line) == 1
    assert "G-SPEED:- needs a reason" in capsys.readouterr().err


def test_decide_with_a_bad_mark_is_refused(repo, capsys):
    line = ALL_ZERO.replace("G-AUTO:0", "G-AUTO:yes")
    assert st_main("decide", "x", "--batch", BATCH, "--goals", line) == 1
    assert "G-AUTO" in capsys.readouterr().err


def test_decide_stores_marks_and_reasons(repo, capsys):
    line = ALL_ZERO.replace("G-SPEED:0", "G-SPEED:- (one extra read per post)").replace(
        "G-NOBLOCK:0", "G-NOBLOCK:+"
    )
    assert st_main("decide", "store partial days", "--batch", BATCH, "--goals", line) == 0
    d = _state()["decisions"][-1]
    marks = {g["id"]: (g["mark"], g.get("why", "")) for g in d["goals"]}
    assert marks["G-SPEED"] == ("-", "one extra read per post")
    assert marks["G-NOBLOCK"] == ("+", "")
    assert set(marks) == set(GOAL_IDS)


def test_old_decisions_without_goals_stay_untouched_and_render(repo, capsys):
    st_main("batch", BATCH, "--status", "building")
    with state.locked_state() as st:
        st["decisions"].append(
            {"id": 1, "text": "old rule", "at": "2026-12-01T00:00:00Z", "batch": BATCH}
        )
    assert st_main("decide", "new rule", "--batch", BATCH, "--goals", ALL_ZERO) == 0
    old = _state()["decisions"][0]
    assert "goals" not in old
    capsys.readouterr()
    assert st_main("ledger", "--batch", BATCH) == 0
    out = capsys.readouterr().out
    old_line = next(x for x in out.splitlines() if "D1:" in x)
    assert "goals" not in old_line


# ---- C2: ask --rec needs goals; a plain ask does not ------------------------------------------


def test_ask_with_rec_and_no_goals_is_refused(repo, capsys):
    assert st_main("ask", "Re-read partial days?", "--batch", BATCH, "--rec", "yes") == 1
    err = capsys.readouterr().err
    assert "REFUSED" in err and "--goals" in err


def test_ask_without_rec_needs_no_goals(repo, capsys):
    assert st_main("ask", "What does Shop+ mean here?", "--batch", BATCH) == 0
    assert capsys.readouterr().out.strip().startswith("Q")


def test_ask_with_rec_and_goals_stores_them(repo, capsys):
    line = ALL_ZERO.replace("G-AUTO:0", "G-AUTO:+")
    assert (
        st_main("ask", "Re-read partial days?", "--batch", BATCH, "--rec", "yes", "--goals", line)
        == 0
    )
    a = _state()["asks"][-1]
    assert {g["id"]: g["mark"] for g in a["goals"]}["G-AUTO"] == "+"


# ---- C2: ledger shows the goal line ----------------------------------------------------------


def test_ledger_shows_goal_marks_for_decisions_and_open_questions(repo, capsys):
    st_main("batch", BATCH, "--status", "building")
    dline = ALL_ZERO.replace("G-SPEED:0", "G-SPEED:+").replace(
        "G-REAL:0", "G-REAL:- (planned date kept)"
    )
    st_main("decide", "bump cache only on change", "--batch", BATCH, "--goals", dline)
    aline = ALL_ZERO.replace("G-NOBLOCK:0", "G-NOBLOCK:+")
    st_main("ask", "Store incomplete days?", "--batch", BATCH, "--rec", "yes", "--goals", aline)
    capsys.readouterr()
    assert st_main("ledger", "--batch", BATCH) == 0
    out = capsys.readouterr().out
    assert "goals: SPEED+ AUTO0 NOBLOCK0 REAL-(planned date kept) LINKED0 ONE-CALC0" in out
    assert "goals: SPEED0 AUTO0 NOBLOCK+ REAL0 LINKED0 ONE-CALC0" in out


def test_decisions_command_prints_the_goal_line(repo, capsys):
    st_main(
        "decide",
        "one formula",
        "--batch",
        BATCH,
        "--goals",
        ALL_ZERO.replace("G-ONE-CALC:0", "G-ONE-CALC:+"),
    )
    capsys.readouterr()
    assert st_main("decisions", "--batch", BATCH) == 0
    assert "goals: SPEED0 AUTO0 NOBLOCK0 REAL0 LINKED0 ONE-CALC+" in capsys.readouterr().out


# ---- parser unit checks ------------------------------------------------------------------------


def test_parse_goals_reports_missing_unknown_and_reasonless_together():
    marks, problems = state.parse_goal_marks("G-SPEED:- G-FUN:+ G-AUTO:0", GOAL_IDS)
    assert "G-SPEED:- needs a reason" in problems
    assert any(p.startswith("unknown G-FUN ") for p in problems)
    assert "missing G-NOBLOCK, G-REAL, G-LINKED, G-ONE-CALC" in problems
    assert marks == []


def test_parse_goals_accepts_commas_and_reasons_with_spaces():
    line = "G-SPEED:+, G-AUTO:0, G-NOBLOCK:- shop waits one sync; G-REAL:0 G-LINKED:+ G-ONE-CALC:0"
    marks, problems = state.parse_goal_marks(line, GOAL_IDS)
    assert problems == []
    assert {"id": "G-NOBLOCK", "mark": "-", "why": "shop waits one sync"} in marks


def test_speed_goal_forbids_per_row_computation_at_request_time() -> None:
    """Owner 2026-12-10: a page or list read returns stored values; the verifier counts it."""
    speed = next(g for g in state.load_goals() if g.id == "G-SPEED")
    assert "no per-row computation at request time" in speed.check
    verifier = (REPO / "fasttrack" / "contracts" / "VERIFIER.md").read_text()
    assert "per-row computations per page/list request: must be 0" in verifier


def test_verifier_template_runs_the_trains_test_quality_detector() -> None:
    """GAP-verifier-test-quality-scan-2: the template names the detector and a real test."""
    verifier = (REPO / "fasttrack" / "contracts" / "VERIFIER.md").read_text()
    assert "qd.scan_file(root" in verifier
    assert "-k merge_base" in verifier
    assert "| TEST-QUALITY |" in verifier
    quality = (REPO / "tests" / "unit" / "test_test_quality.py").read_text()
    assert "def test_no_bad_pattern_count_rises_against_the_merge_base" in quality
    import eval.quality_detectors as qd

    assert callable(qd.scan_file)
