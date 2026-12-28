"""W50 pipeline (grill 2026-12-07 G1/G2/G3/G7): the batch ledger (items, questions,
decisions), batch-keyed ownership, asked-once questions and supersede events.
No network, no database."""

from __future__ import annotations

import importlib.util
import json
import os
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


state = _load("w50_state", REPO / "fasttrack" / "state.py")

T0 = 1_700_000_000  # the slice's first commit time
MIG = state.MIGRATIONS_DIR
BATCH = "fasttrack/batch-x"


def _git(cwd: Path, *args: str, env: dict | None = None) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env
    ).stdout.strip()


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    """main has migration 130; 'slice' (first commit at T0) adds 131."""
    r = tmp_path / "r"
    (r / MIG).mkdir(parents=True)
    _git(r, "init", "-q", "-b", "main")
    _git(r, "config", "user.email", "t@example.com")
    _git(r, "config", "user.name", "t")
    (r / MIG / "130_base.py").write_text("x = 1\n")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "base")
    _git(r, "checkout", "-qb", "slice")
    (r / MIG / "131_new.py").write_text("x = 1\n")
    _git(r, "add", "-A")
    env = {**os.environ, "GIT_COMMITTER_DATE": f"{T0} +0000", "GIT_AUTHOR_DATE": f"{T0} +0000"}
    _git(r, "commit", "-qm", "first slice commit", env=env)
    monkeypatch.chdir(r)
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(tmp_path / "state"))
    return r


def _with_goals(args: list[str]) -> list[str]:
    """batch 9 tc-goals: decide and ask --rec need --goals; these tests check other rows,
    so they score every goal neutral (the goals rows are tested in test_fasttrack_b9_goals)."""
    needs = args[:1] == ["decide"] or (args[:1] == ["ask"] and "--rec" in args)
    if needs and "--goals" not in args:
        return [*args, "--goals", " ".join(f"{g.id}:0" for g in state.load_goals())]
    return args


def st_main(*args: str) -> int:
    return state.main(_with_goals(list(args)))


def _state() -> dict:
    return json.loads((state.state_dir() / "STATE.json").read_text())


def _events() -> list[dict]:
    p = state.state_dir() / "events.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def _set_tip(repo: Path) -> None:
    with state.locked_state() as st:
        st["deploy_branch"]["tip"] = _git(repo, "rev-parse", "main")


def _fake_get(path: str):
    if "/actions/artifacts?" in path:
        return {
            "artifacts": [
                {
                    "expired": False,
                    "workflow_run": {"id": 9, "repository_id": 1, "head_repository_id": 1},
                }
            ]
        }
    return {
        "id": 9,
        "path": ".github/workflows/fasttrack-pr.yml",
        "event": "pull_request",
        "conclusion": "success",
        "pull_requests": [{"number": 7}],
        "html_url": "https://example.invalid/runs/9",
        "updated_at": "2026-11-30T00:00:00Z",
    }


def _report(tmp_path: Path, rows: dict[str, str], name: str = "report.md") -> Path:
    lines = ["## Acceptance", "| id | requirement | evidence |", "|---|---|---|"]
    lines += [f"| {rid} | req | {ev} |" for rid, ev in rows.items()]
    p = tmp_path / name
    p.write_text("\n".join(lines) + "\n")
    return p


def _ready(monkeypatch, report: Path, slice_id: str = "s1") -> int:
    monkeypatch.setattr(state, "github_get", _fake_get)
    sha = _git(Path.cwd(), "rev-parse", "HEAD")
    return st_main("ready", slice_id, "--report", str(report), "--sha", sha, "--batch", "main")


# ---- A5 items ----------------------------------------------------------------------------


def test_item_add_set_and_drop_need_their_fields(repo, capsys):
    assert st_main("item", "add", BATCH, "I1", "--track", "t1", "--text", "do x") == 0
    assert st_main("item", "add", BATCH, "I1", "--track", "t1", "--text", "again") == 1
    assert st_main("item", "set", "I1", "--status", "done", "--evidence", "commit abc") == 0
    item = _state()["items"][0]
    assert (item["batch"], item["track"], item["status"], item["evidence"]) == (
        BATCH,
        "t1",
        "done",
        "commit abc",
    )
    assert st_main("item", "set", "nope", "--status", "done") == 1
    with pytest.raises(SystemExit) as exc:
        st_main("drop", "I1")
    assert exc.value.code == 2  # --approved-by is required
    st_main("item", "add", BATCH, "I2", "--track", "t1", "--text", "takes over")
    assert st_main("drop", "I1", "--approved-by", "owner 2026-12-07", "--successor", "I2") == 0
    assert _state()["items"][0]["status"] == "dropped"
    assert _state()["items"][0]["successor"] == "I2"
    kinds = [e["kind"] for e in _events()]
    assert kinds.count("item-add") == 2 and "item-status" in kinds and "item-drop" in kinds


def test_the_same_item_id_in_two_batches_needs_batch_to_set(repo, capsys):
    st_main("item", "add", "b1", "A1", "--track", "t1", "--text", "x")
    st_main("item", "add", "b2", "A1", "--track", "t1", "--text", "y")
    assert st_main("item", "set", "A1", "--status", "done") == 1
    assert "--batch" in capsys.readouterr().err
    assert st_main("item", "set", "A1", "--status", "done", "--batch", "b2") == 0
    assert [i["status"] for i in _state()["items"]] == ["todo", "done"]


def test_ready_is_refused_while_an_item_of_the_slice_is_open(repo, tmp_path, monkeypatch, capsys):
    rep = _report(tmp_path, {"A1": "ok"})
    st_main("item", "add", "main", "A1", "--track", "s1", "--text", "x")
    st_main("item", "add", "main", "A2", "--track", "s1", "--text", "y")
    st_main("item", "add", "main", "B1", "--track", "other", "--text", "z")
    st_main("item", "set", "A1", "--status", "done")
    capsys.readouterr()
    assert _ready(monkeypatch, rep) == 1
    err = capsys.readouterr().err
    assert "A2 (todo)" in err and "A1" not in err.split("open items")[-1] and "B1" not in err
    st_main("item", "set", "A2", "--status", "waiting")
    assert _ready(monkeypatch, rep) == 1
    st_main("drop", "A2", "--approved-by", "owner 2026-12-07", "--successor", "B1")
    assert _ready(monkeypatch, rep) == 0


def test_a_slice_without_items_is_unchanged(repo, tmp_path, monkeypatch):
    st_main("item", "add", "main", "X1", "--track", "another", "--text", "x")
    assert _ready(monkeypatch, _report(tmp_path, {"A1": "ok"})) == 0


def test_done_is_refused_while_an_item_is_open(repo, tmp_path, monkeypatch, capsys):
    rep = _report(tmp_path, {"A1": "ok", "LIVE": "checked"})
    assert _ready(monkeypatch, rep) == 0
    st_main("tag-record", "t1", "a" * 40, "--session", "s")
    st_main("tag-result", "t1", "--conclusion", "success")
    st_main("item", "add", "main", "L1", "--track", "s1", "--text", "live check")
    capsys.readouterr()
    args = ("done", "s1", "--report", str(rep), "--tag", "t1", "--batch", "main")
    assert st_main(*args) == 1
    assert "L1 (todo)" in capsys.readouterr().err
    st_main("item", "set", "L1", "--status", "done")
    assert st_main(*args) == 0


# ---- A7-ready: DATA rows get the PLATFORM evidence-age check ------------------------------


def _probe(tmp_path: Path, mtime: float) -> Path:
    f = tmp_path / f"probe-{int(mtime)}.json"
    f.write_text("{}")
    os.utime(f, (mtime, mtime))
    return f


def test_a_data_probe_older_than_the_first_commit_is_accepted(repo, tmp_path, monkeypatch):
    rep = _report(tmp_path, {"A1": "ok", "DATA": f"{_probe(tmp_path, T0 - 60)} fixtures in x"})
    assert _ready(monkeypatch, rep) == 0


def test_a_data_probe_newer_or_missing_is_refused(repo, tmp_path, monkeypatch, capsys):
    rep = _report(tmp_path, {"A1": "ok", "DATA": str(_probe(tmp_path, T0 + 60))})
    assert _ready(monkeypatch, rep) == 1
    assert "newer than the slice's first commit" in capsys.readouterr().err
    rep = _report(tmp_path, {"A1": "ok", "DATA-1": str(tmp_path / "nope.json")}, "r2.md")
    assert _ready(monkeypatch, rep) == 1
    assert "does not exist" in capsys.readouterr().err


def test_a_datajob_row_is_not_age_checked(repo, tmp_path, monkeypatch):
    # DATAJOB evidence is a dry run of the slice's own job: it is made after the code
    rep = _report(tmp_path, {"A1": "ok", "DATAJOB": str(_probe(tmp_path, T0 + 60))})
    assert _ready(monkeypatch, rep) == 0


# ---- A3 questions asked once ----------------------------------------------------------------

DUPLICATES = [
    ("Should the hook include the fork source?", "Should the hook also include the fork source"),
    (
        "Which state.py does the hook load when the main checkout has no fasttrack dir?",
        "Which state.py should the hook load if the main checkout has no fasttrack directory?",
    ),
    (
        "Do we drop unknown orders from the profit bridge?",
        "Should unknown orders be dropped from the profit bridge?",
    ),
    (
        "Hide stale batches in the summary or list them?",
        "Should stale batches be hidden in the summary, or listed?",
    ),
    ("Có tính thuế VAT trong lợi nhuận không?", "Co tinh thue VAT trong loi nhuan khong"),
]
DISTINCT = [
    ("Should we drop unknown orders?", "Should we NOT drop unknown orders?"),
    ("Có nên gộp đơn hủy vào GMV?", "Không nên gộp đơn hủy vào GMV?"),
    ("Đừng gửi email tồn kho lúc 7 giờ?", "Gửi email tồn kho lúc 7 giờ?"),
    ("Do we ship the hook now, yes?", "Do we ship the hook now?"),
    ("Should the hook include the fork source?", "Should the hook include the clear source?"),
    (
        "Do we drop unknown orders from the profit bridge?",
        "Do we drop cancelled orders from the GMV total?",
    ),
    ("Which migration number does batch t8 claim?", "Which migration number does batch t6 claim?"),
    ("Should the stock alert email go at 07:00?", "Should the stock alert email go at 08:00?"),
    (
        "Hide stale batches in the summary or list them?",
        "Hide stale items in the ledger or list them?",
    ),
]


@pytest.mark.parametrize(("a", "b"), DUPLICATES)
def test_paraphrases_are_duplicates(a, b):
    assert state.is_duplicate_question(a, b) is True


@pytest.mark.parametrize(("a", "b"), DISTINCT)
def test_near_but_different_questions_are_not_duplicates(a, b):
    assert state.is_duplicate_question(a, b) is False


def test_ask_prints_a_q_id_and_refuses_duplicates(repo, capsys):
    q = "Should the hook include the fork source?"
    assert st_main("ask", q, "--batch", BATCH, "--rec", "yes") == 0
    assert capsys.readouterr().out.strip().startswith("Q1")
    assert (
        st_main(
            "ask", "Should the hook also include the fork source", "--batch", BATCH, "--rec", "y"
        )
        == 3
    )
    assert "already open as Q1" in capsys.readouterr().out
    assert st_main("answer", "Q1", "yes, include fork") == 0
    assert (
        st_main("ask", "should the hook include the fork source", "--batch", BATCH, "--rec", "y")
        == 3
    )
    assert "duplicate of Q1: yes, include fork" in capsys.readouterr().out
    # an answered question of ANOTHER batch is found too; an open one of another batch is not
    assert st_main("ask", q, "--batch", "other", "--rec", "y") == 3
    assert st_main("ask", "Is DVHT a separate ads builder?", "--batch", "b9", "--rec", "no") == 0
    assert st_main("ask", "Is DVHT a separate ads builder?", "--batch", "b8", "--rec", "no") == 0
    asks = _state()["asks"]
    assert [a["id"] for a in asks] == [1, 2, 3] and asks[0]["rec"] == "yes"
    dup = [e for e in _events() if e["kind"] == "ask-duplicate"]
    assert len(dup) == 3 and dup[0]["batch"] == BATCH and dup[0]["matched"] == 1


def test_old_ask_form_warns_on_an_answered_duplicate_but_still_records(repo, capsys):
    assert st_main("ask", "--session", "s1", "Do we drop unknown orders?") == 0
    assert "ask #1 recorded" in capsys.readouterr().out
    assert st_main("answer", "1", "yes, drop them whole") == 0  # old integer form
    assert st_main("ask", "--session", "s2", "Should unknown orders be dropped?") == 0
    out = capsys.readouterr().out
    assert "WARN" in out and "Q1: yes, drop them whole" in out and "ask #2 recorded" in out
    assert len(_state()["asks"]) == 2


def test_a_scope_ask_writes_an_event(repo):
    assert st_main("ask", "Add a CSV export too?", "--batch", BATCH, "--rec", "no", "--scope") == 0
    ev = [e for e in _events() if e["kind"] == "scope-ask"]
    assert ev and ev[0]["batch"] == BATCH and ev[0]["id"] == 1


# ---- A15 decisions --------------------------------------------------------------------------


def test_supersede_flips_linked_items_to_re_brief_and_blocks_ready(
    repo, tmp_path, monkeypatch, capsys
):
    st_main("decide", "use difflib", "--batch", "main", "--rules-out", "an LLM judge")
    assert "D1" in capsys.readouterr().out
    st_main("item", "add", "main", "A3", "--track", "s1", "--text", "dedupe", "--decision", "D1")
    st_main("item", "add", "main", "A4", "--track", "s1", "--text", "other")
    st_main("decide", "link", "--batch", "main", "--items", "A4")  # D2 links A4
    st_main("item", "set", "A3", "--status", "done")
    st_main("item", "set", "A4", "--status", "done")
    rep = _report(tmp_path, {"A1": "ok"})
    assert st_main("decide", "use an index instead", "--batch", "main", "--supersedes", "D1") == 0
    st = _state()
    assert st["decisions"][0]["superseded_by"] == 3
    assert {i["id"]: i["status"] for i in st["items"]} == {"A3": "re-brief", "A4": "done"}
    assert st["decisions"][0]["rules_out"] == "an LLM judge"
    capsys.readouterr()
    assert _ready(monkeypatch, rep) == 1
    assert "A3 (re-brief)" in capsys.readouterr().err
    ev = [e for e in _events() if e["kind"] == "decision-superseded"]
    assert ev == [{**ev[0], "id": 1, "by_decision": 3, "items": ["A3"], "batch": "main"}]


def test_old_decide_form_still_works(repo, capsys):
    assert st_main("decide", "--session", "s1", "no writes to the shop cover") == 0
    assert "decision #1 recorded" in capsys.readouterr().out
    assert _state()["decisions"][0]["by"] == "s1"


def test_supersede_of_an_unknown_decision_is_refused(repo):
    assert st_main("decide", "x", "--supersedes", "D9") == 1


# ---- A2 ownership by batch ----------------------------------------------------------------


def test_two_batches_cannot_claim_one_migration(repo, capsys):
    base = ("claim-migration", "131", "--name", "n", "--branch", "slice")
    assert st_main(*base, "--batch", "b1") == 0
    assert st_main(*base, "--batch", "b2") == 1
    assert "already claimed by b1" in capsys.readouterr().err
    assert st_main(*base, "--batch", "b1", "--session", "any-new-session") == 0  # same batch


def test_check_by_batch_blocks_another_batchs_migration_and_passes_its_own(repo, capsys):
    _set_tip(repo)
    st_main("claim-migration", "131", "--name", "n", "--branch", "slice", "--batch", "b1")
    capsys.readouterr()
    assert st_main("check", "--batch", "b2", "--branch", "slice", "--no-refresh") == 1
    assert "claimed by b1" in capsys.readouterr().out
    # an unregistered session working on b1 passes
    assert (
        st_main(
            "check", "--batch", "b1", "--session", "fresh-1", "--branch", "slice", "--no-refresh"
        )
        == 0
    )


def test_an_old_session_claim_on_the_batch_branch_counts_for_the_batch(repo, capsys):
    _set_tip(repo)
    st_main("claim-migration", "131", "--session", "old", "--name", "n", "--branch", "slice")
    assert st_main("check", "--batch", "slice", "--branch", "slice", "--no-refresh") == 0
    assert st_main("check", "--session", "old", "--branch", "slice", "--no-refresh") == 0
    assert st_main("check", "--session", "other", "--branch", "slice", "--no-refresh") == 1


def test_overlapping_owned_paths_between_two_batches_block(repo, capsys):
    _set_tip(repo)
    st_main("batch", "b1", "--owns", "fasttrack/,docs/a.md")
    st_main("batch", "b2", "--owns", "fasttrack/state.py")
    st_main("batch", "b3", "--owns", "web/demo/")
    capsys.readouterr()
    assert st_main("check", "--batch", "b2", "--no-refresh") == 1
    assert "b1" in capsys.readouterr().out
    assert st_main("check", "--batch", "b3", "--no-refresh") == 0
    st_main("batch", "b1", "--status", "merged")
    assert st_main("check", "--batch", "b2", "--no-refresh") == 0


def test_check_needs_a_session_or_a_batch(repo):
    with pytest.raises(SystemExit) as exc:
        st_main("check", "--no-refresh")
    assert exc.value.code == 2


def test_handover_still_runs_and_says_it_is_not_needed(repo, capsys):
    assert st_main("handover", "--from", "a", "--to", "b", "--approved-by", "owner") == 0
    assert "no longer needed" in capsys.readouterr().out


def test_record_session_writes_a_session_seen_event(repo):
    st_main("decide", "x", "--batch", BATCH)
    state.record_session("sid-1", BATCH, "startup")
    st = _state()
    assert st["sessions"]["sid-1"]["batch"] == BATCH
    assert st["sessions"]["sid-1"]["decisions_seen"] == 1
    ev = [e for e in _events() if e["kind"] == "session-seen"]
    assert ev[0]["session_id"] == "sid-1" and ev[0]["source"] == "startup"


# ---- A1 ledger --------------------------------------------------------------------------------


def _ledger_state() -> None:
    st_main("batch", BATCH, "--status", "pr-open", "--pr", "12")
    st_main("item", "add", BATCH, "A1", "--track", "t1", "--text", "ledger render")
    st_main("item", "add", BATCH, "A2", "--track", "t1", "--text", "waiting row")
    st_main("item", "add", BATCH, "A3", "--track", "t2", "--text", "finished row")
    st_main("item", "set", "A2", "--status", "waiting")
    st_main("item", "set", "A3", "--status", "done", "--evidence", "abc")
    st_main("ask", "Include fork?", "--batch", BATCH, "--rec", "yes")
    st_main("ask", "Hide stale batches?", "--batch", BATCH, "--rec", "collapse")
    st_main("answer", "Q2", "collapse into one line")
    st_main("decide", "batch ownership", "--batch", BATCH, "--rules-out", "manual sessions")


def test_ledger_renders_every_section_most_important_first(repo, capsys):
    _ledger_state()
    capsys.readouterr()
    assert st_main("ledger", "--batch", BATCH) == 0
    out = capsys.readouterr().out
    for s in (
        BATCH,
        "pr-open",
        "pr=12",
        "A2",
        "waiting row",
        "Q1",
        "rec: yes",
        "Q2",
        "collapse into one line",
        "D1",
        "rules out: manual sessions",
        "A3",
    ):
        assert s in out, s
    assert out.index("A2") < out.index("Q1") < out.index("A1") < out.index("D1") < out.index("Q2")


def test_ledger_is_capped_and_keeps_the_open_rows(repo, capsys):
    _ledger_state()
    for n in range(60):
        st_main("item", "add", BATCH, f"Z{n}", "--track", "t3", "--text", "x" * 60)
        st_main("item", "set", f"Z{n}", "--status", "done")
    capsys.readouterr()
    st_main("ledger", "--batch", BATCH, "--max-chars", "600")
    out = capsys.readouterr().out
    assert len(out.rstrip("\n")) <= 600
    assert "A2" in out and "Q1" in out and "cut" in out


def test_ledger_without_batch_lists_active_batches_and_collapses_stale_ones(repo, capsys):
    st_main("batch", "fasttrack/b-live", "--status", "building")
    st_main("batch", "fasttrack/b-old", "--status", "pr-open")
    st_main("batch", "fasttrack/b-old2", "--status", "building")
    st_main("batch", "fasttrack/b-gone", "--status", "merged")
    with state.locked_state() as st:
        for b in ("fasttrack/b-old", "fasttrack/b-old2"):
            st["batches"][b]["updated_at"] = "2020-01-01T00:00:00Z"
    capsys.readouterr()
    st_main("ledger")
    out = capsys.readouterr().out
    assert "fasttrack/b-live" in out and "b-gone" not in out
    assert "2 stale batches (> 24 h): fasttrack/b-old, fasttrack/b-old2" in out
    assert "ledger --batch" in out


def test_resolve_batch_from_a_batch_or_track_branch(repo):
    st = state.empty_state()
    st["batches"] = {"fasttrack/batch-1207-w50-pipeline": {"status": "building"}}
    st["items"] = [{"id": "A1", "batch": "fasttrack/batch-1207-w50-pipeline", "track": "t1"}]
    assert (
        state.resolve_batch(st, "fasttrack/batch-1207-w50-pipeline")
        == "fasttrack/batch-1207-w50-pipeline"
    )
    assert (
        state.resolve_batch(st, "fasttrack/batch-1207-w50-t1")
        == "fasttrack/batch-1207-w50-pipeline"
    )
    assert state.resolve_batch(st, "fasttrack/batch-1207-w50-t9") is None
    assert state.resolve_batch(st, "main") is None


def test_a_state_file_from_before_w50_loads_and_renders(repo, capsys):
    sd = state.state_dir()
    sd.mkdir(parents=True)
    old = state.empty_state()
    del old["items"]
    old["asks"] = [{"id": 1, "session": "s", "text": "old?", "status": "open", "at": "x"}]
    old["decisions"] = [{"id": 1, "text": "old", "by": "s", "at": "x"}]
    (sd / "STATE.json").write_text(json.dumps(old))
    assert st_main("show") == 0
    assert st_main("ledger") == 0
    assert st_main("ask", "new one?", "--batch", BATCH, "--rec", "r") == 0
    assert "Q2" in capsys.readouterr().out


def test_ledger_header_carries_tag_migrations_and_facts(repo, capsys):
    _ledger_state()
    st_main("tag-record", "deploy-1", "b" * 40, "--session", "s")
    st_main("tag-result", "deploy-1", "--conclusion", "success", "--run-id", "77")
    st_main("claim-migration", "131", "--name", "n", "--branch", "slice", "--batch", BATCH)
    st_main("claim-migration", "140", "--name", "m", "--branch", "other", "--batch", "b2")
    st_main("fact", "prod-head", "139", "--session", "s")
    st_main("fact", "probe-path", "/tmp/p.json", "--batch", BATCH)
    st_main("fact", "other-batch-fact", "x", "--batch", "b2")
    st_main("fact", "old-fact", "y")
    with state.locked_state() as st:
        st["facts"]["old-fact"]["at"] = "2020-01-01T00:00:00Z"
    capsys.readouterr()
    st_main("ledger", "--batch", BATCH)
    out = capsys.readouterr().out
    assert "deploy-1" in out and "success" in out and "run 77" in out
    assert "131" in out and "claimed" in out and "140" not in out
    assert "prod-head = 139" in out and "probe-path = /tmp/p.json" in out
    assert "other-batch-fact" not in out and "old-fact" not in out
    assert out.index("deploy-1") < out.index("probe-path") < out.index("A2")


def test_ledger_caps_the_fact_lines(repo, capsys):
    st_main("batch", BATCH, "--status", "building")
    for n in range(30):
        st_main("fact", f"f{n:02d}", "v", "--batch", BATCH)
    capsys.readouterr()
    st_main("ledger", "--batch", BATCH)
    out = capsys.readouterr().out
    assert sum(1 for ln in out.splitlines() if ln.startswith("  f")) == state.LEDGER_MAX_FACTS
    assert "more facts" in out


def test_decide_items_sets_the_item_decision_and_supersede_flips_it(repo):
    st_main("item", "add", "main", "K1", "--track", "s1", "--text", "x")
    st_main("item", "set", "K1", "--status", "done")
    st_main("decide", "first", "--batch", "main", "--items", "K1")
    assert _state()["items"][0]["decision"] == 1
    st_main("decide", "second", "--batch", "main", "--supersedes", "D1")
    assert _state()["items"][0]["status"] == "re-brief"


def test_hook_sessions_are_pruned_after_14_days_and_show_lists_only_the_last_24_h(repo, capsys):
    state.record_session("keep-new", BATCH, "startup")
    with state.locked_state() as st:
        st["sessions"]["gone-old"] = {"hook": True, "seen_at": "2020-01-01T00:00:00Z"}
        st["sessions"]["quiet-2d"] = {
            "hook": True,
            "seen_at": state.dt.datetime.fromtimestamp(
                state.time.time() - 2 * 86400, state.dt.timezone.utc
            ).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        st["sessions"]["named-old"] = {"role": "coordinator", "updated_at": "2020-01-01T00:00:00Z"}
    state.record_session("keep-new2", BATCH, "resume")
    sessions = _state()["sessions"]
    assert "gone-old" not in sessions
    assert {"keep-new", "keep-new2", "quiet-2d", "named-old"} <= set(sessions)
    assert [e["kind"] for e in _events()].count("session-seen") == 2
    capsys.readouterr()
    st_main("show")
    out = capsys.readouterr().out
    assert "keep-new" in out and "named-old" in out and "quiet-2d" not in out
    assert "+1 hook-recorded sessions not seen in the last 24 h" in out


# ---- PS-5 drop names a successor or a decision --------------------------------------------


def test_drop_without_successor_or_decision_is_refused_and_changes_nothing(repo, capsys):
    st_main("item", "add", BATCH, "D1", "--track", "t1", "--text", "x")
    capsys.readouterr()
    assert st_main("drop", "D1", "--approved-by", "owner 2026-12-28") == 1
    err = capsys.readouterr().err
    assert "REFUSED" in err and "--successor" in err and "--decision" in err
    assert _state()["items"][0]["status"] == "todo"


def test_drop_refuses_an_unknown_or_self_successor_and_unknown_decision(repo, capsys):
    st_main("item", "add", BATCH, "D1", "--track", "t1", "--text", "x")
    base = ("drop", "D1", "--approved-by", "owner 2026-12-28")
    assert st_main(*base, "--successor", "NOPE") == 1
    assert "no such live item" in capsys.readouterr().err
    assert st_main(*base, "--successor", "D1") == 1
    assert "itself" in capsys.readouterr().err
    assert st_main(*base, "--decision", "D999") == 1
    assert "no such decision" in capsys.readouterr().err
    assert st_main(*base, "--decision", "banana") == 1
    assert _state()["items"][0]["status"] == "todo"


def test_drop_with_a_recorded_decision_stores_it_on_the_item_and_event(repo, capsys):
    st_main("item", "add", BATCH, "D1", "--track", "t1", "--text", "x")
    with state.locked_state() as st:
        st["decisions"].append({"id": 7, "text": "retire it"})
    assert st_main("drop", "D1", "--approved-by", "owner 2026-12-28", "--decision", "D7") == 0
    item = _state()["items"][0]
    assert (item["status"], item["drop_decision"]) == ("dropped", 7)
    ev = [e for e in _events() if e["kind"] == "item-drop"][-1]
    assert ev["drop_decision"] == 7


# ---- PS-2 ready enforces spec-check --batch -----------------------------------------------

SAMPLE = "G-0101-sample@v2"


def _design(monkeypatch, tmp_path: Path) -> None:
    import shutil

    design = tmp_path / "design"
    shutil.copytree(REPO / "tests" / "unit" / "fixtures" / "fasttrack" / "design", design)
    monkeypatch.setenv("JULI_DESIGN_DIR", str(design))


def _close(ids: list[str]) -> None:
    """Mark items done in the state (a spec item reaches done through verified, which needs a
    reviewer report: not what these tests are about)."""
    with state.locked_state() as st:
        for i in st["items"]:
            if i["id"] in ids:
                i["status"] = "done"


def _ready_waive(monkeypatch, report: Path, *extra: str) -> int:
    monkeypatch.setattr(state, "github_get", _fake_get)
    sha = _git(Path.cwd(), "rev-parse", "HEAD")
    return st_main("ready", "s1", "--report", str(report), "--sha", sha, "--batch", "main", *extra)


def _spec_item(item_id: str, *extra: str) -> None:
    st_main(
        "item", "add", "main", item_id, "--track", "s1", "--text", "x", "--spec", SAMPLE, *extra
    )


def test_ready_is_refused_with_the_rows_while_the_batch_spec_check_is_not_clean(
    repo, tmp_path, monkeypatch, capsys
):
    _design(monkeypatch, tmp_path)
    rep = _report(tmp_path, {"A1": "ok"})
    _spec_item("X-A1", "--row", "X-A1", "--wave", "1")
    _spec_item("X-OLD", "--row", "X-Z9", "--wave", "1")  # a row the spec version does not have
    _spec_item("GAP-follow-up", "--wave", "1")  # a follow-up with no spec row is legitimate
    _close(["X-A1", "X-OLD", "GAP-follow-up"])
    capsys.readouterr()
    assert _ready_waive(monkeypatch, rep) == 1
    err = capsys.readouterr().err
    assert "REFUSED ready" in err and "X-OLD (X-Z9)" in err
    # only the rows this batch's items claim: unclaimed W1 rows (X-A2, T1-1) are the wave's
    assert "X-A2" not in err and "T1-1" not in err and "GAP-follow-up" not in err
    assert _state()["slices"] == {}


def test_ready_passes_when_the_batch_items_claim_only_rows_the_spec_has(
    repo, tmp_path, monkeypatch, capsys
):
    _design(monkeypatch, tmp_path)
    rep = _report(tmp_path, {"A1": "ok"})
    _spec_item("X-A1", "--row", "X-A1", "--wave", "1")
    _spec_item("GAP-follow-up", "--wave", "1")
    _close(["X-A1", "GAP-follow-up"])
    assert _ready_waive(monkeypatch, rep) == 0
    assert _state()["slices"]["main/s1"]["state"] == "ready"


def test_spec_waive_needs_a_recorded_decision_and_then_lets_ready_pass(
    repo, tmp_path, monkeypatch, capsys
):
    _design(monkeypatch, tmp_path)
    rep = _report(tmp_path, {"A1": "ok"})
    _spec_item("X-OLD", "--row", "X-Z9", "--wave", "1")
    _close(["X-OLD"])
    capsys.readouterr()
    assert _ready_waive(monkeypatch, rep, "--spec-waive", "D42") == 1
    assert "no such decision" in capsys.readouterr().err
    assert _ready_waive(monkeypatch, rep, "--spec-waive", "x42") == 1
    assert "not a decision id" in capsys.readouterr().err
    with state.locked_state() as st:
        st["decisions"].append({"id": 42, "text": "owner accepts the old row"})
    assert _ready_waive(monkeypatch, rep, "--spec-waive", "D42") == 0
    out = capsys.readouterr().out
    assert "waived by D42" in out and "X-Z9" in out
    assert _state()["slices"]["main/s1"]["state"] == "ready"


def test_ready_without_spec_items_is_unchanged_by_the_spec_gate(repo, tmp_path, monkeypatch):
    _design(monkeypatch, tmp_path)
    st_main("item", "add", "main", "P1", "--track", "s1", "--text", "x")
    st_main("item", "set", "P1", "--status", "done")
    assert _ready_waive(monkeypatch, _report(tmp_path, {"A1": "ok"})) == 0
