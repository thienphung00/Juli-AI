"""G-1217-workspace v3 §3b L1-L5 (batch-1217-workspace-tools, track t2-ledger): items linked to a
spec row, spec-check, review -> verified, stale items, `next`, `migrate-dir`, and the work-dir
home of the unlabelled-decisions file. Every test runs on a tmp state dir. No network, no DB."""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
FIXTURE_DESIGN = REPO / "tests" / "unit" / "fixtures" / "fasttrack" / "design"
SPEC = "G-0101-sample@v2"
BATCH = "fasttrack/batch-x"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


state = _load("t2_state", REPO / "fasttrack" / "state.py")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    design = tmp_path / "design"
    shutil.copytree(FIXTURE_DESIGN, design)
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("JULI_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.setenv("JULI_DESIGN_DIR", str(design))
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _state() -> dict:
    return json.loads((state.state_dir() / "STATE.json").read_text())


def _events() -> list[dict]:
    p = state.state_dir() / "events.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def _add(item_id: str, *extra: str, batch: str = BATCH, track: str = "t1") -> int:
    return state.main(["item", "add", batch, item_id, "--track", track, "--text", "x", *extra])


def _item(item_id: str) -> dict:
    return next(i for i in _state()["items"] if i["id"] == item_id)


def _age(item_id: str, hours: float) -> None:
    """Move an item's last event `hours` into the past (STATE.json is plain JSON)."""
    when = dt.datetime.now(dt.UTC) - dt.timedelta(hours=hours)
    with state.locked_state() as st:
        for i in st["items"]:
            if i["id"] == item_id:
                i["updated_at"] = when.strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- T2-2 spec link ----------------------------------------------------------------------


def test_item_add_stores_spec_row_wave_and_depends_and_ledger_shows_them(env, capsys):
    rc = _add("X-A2", "--spec", SPEC, "--row", "X-A2", "--wave", "1", "--depends", "X-A1,T1-1")
    assert rc == 0
    it = _item("X-A2")
    assert (it["spec"], it["row"], it["wave"], it["depends"]) == (
        SPEC,
        "X-A2",
        1,
        ["X-A1", "T1-1"],
    )
    capsys.readouterr()
    assert state.main(["ledger", "--batch", BATCH]) == 0
    out = capsys.readouterr().out
    assert f"[{SPEC} X-A2]" in out and " w1" in out and "after X-A1,T1-1" in out


def test_item_without_spec_is_stored_exactly_as_before(env):
    assert _add("OLD1") == 0
    assert not {"spec", "row", "wave", "depends", "report"} & set(_item("OLD1"))


@pytest.mark.parametrize(
    "args",
    [
        ["--spec", "G-1217-etl"],  # no version
        ["--spec", "etl@v7"],
        ["--spec", "G-17-etl@v7"],
        ["--row", "E1"],  # a row needs a spec
        ["--spec", SPEC, "--wave", "-1"],
    ],
)
def test_item_add_refuses_a_malformed_spec_link(env, capsys, args):
    assert _add("BAD", *args) == 1
    assert "REFUSED" in capsys.readouterr().err
    assert _state()["items"] == []


def test_item_set_backfills_the_spec_link_without_a_status(env):
    _add("E1")
    assert state.main(["item", "set", "E1", "--spec", SPEC, "--row", "E1", "--wave", "2"]) == 0
    it = _item("E1")
    assert (it["spec"], it["row"], it["wave"], it["status"]) == (SPEC, "E1", 2, "todo")
    assert state.main(["item", "set", "E1"]) == 1  # nothing to set


# ---- T2-3 spec-check ---------------------------------------------------------------------


def test_parse_spec_rows_reads_sections_10_and_11_only():
    text = (FIXTURE_DESIGN / "grills" / "G-0101-sample" / "v2.md").read_text()
    rows, skipped = state.parse_spec_rows(text)
    assert rows == ["E1", "E2", "X-A1", "X-A2", "X-MC", "T1-1"]
    # the Gap table has an `Item` column, so its ids are read now (WS-gap-spec-check-gap-table)
    assert skipped == ["Wave"]


def test_spec_check_lists_rows_without_items_and_items_without_rows(env, capsys):
    for rid in ("E1", "E2", "X-A1", "X-A2", "X-MC"):
        _add(rid, "--spec", SPEC, "--row", rid)
    _add("STRAY", "--spec", SPEC, "--row", "X-A9")
    _add("OTHER", "--spec", "G-0101-other@v1", "--row", "T1-1")  # another spec: ignored
    capsys.readouterr()
    assert state.main(["spec-check", SPEC]) == 1
    out = capsys.readouterr().out
    assert "6 rows" in out
    assert "rows with no item (1): T1-1" in out
    assert "items with no row (1): STRAY (X-A9)" in out
    assert "skipped table: Gap" not in out and "skipped table: Wave" in out


def test_spec_check_passes_when_every_row_has_an_item(env, capsys):
    for rid in ("E1", "E2", "X-A1", "X-A2", "X-MC", "T1-1"):
        _add(rid, "--spec", SPEC, "--row", rid)
    assert state.main(["spec-check", SPEC]) == 0
    assert "spec-check: OK" in capsys.readouterr().out


def test_spec_check_batch_limits_the_item_side(env, capsys):
    for rid in ("E1", "E2", "X-A1", "X-A2", "X-MC", "T1-1"):
        _add(rid, "--spec", SPEC, "--row", rid, batch="b-other")
    # a batch with no wave and no linked item owns none of the spec's rows (PS-1)
    assert state.main(["spec-check", SPEC, "--batch", BATCH]) == 0
    out = capsys.readouterr().out
    assert f"rows with no item in {BATCH} (0)" in out and "spec-check: OK" in out
    # the whole-spec view without --batch still lists every row of the other batch's items
    assert state.main(["spec-check", SPEC]) == 0


def test_parse_spec_row_waves_reads_the_wave_cell_of_each_row():
    text = (FIXTURE_DESIGN / "grills" / "G-0101-sample" / "v2.md").read_text()
    waves = state.parse_spec_row_waves(text)
    assert waves == {
        "E1": "W1",
        "E2": "W2",
        "X-A1": "W1",
        "X-A2": "W1",
        "X-MC": "W2",
        "T1-1": "W1",
    }


def test_parse_spec_row_waves_skips_a_row_id_named_only_as_a_successor():
    # PS-7: a gap row that points at another spec's row ("superseded by ETL-B9") gives that id
    # no wave, so spec-check --wave never reports it unclaimed; a gap row's own item keeps its wave
    text = (
        "## 11. Items and orchestration order\n"
        "| Gap | What | Under the new design | Item | Wave |\n"
        "|---|---|---|---|---|\n"
        "| 12 | no per-product ads attribution | superseded by ETL-B9 | ETL-B9 | W4 |\n"
        "| 20 | cost ratios | superseded by **ETL-B8** plus ratios | ETL-B8 | W4 |\n"
        "| 14 | a pack variation bug | a standalone bug | **ETL-G3** | W1 |\n"
    )
    assert state.parse_spec_row_waves(text) == {"ETL-G3": "W1"}


def test_spec_check_batch_reports_only_what_the_batch_items_claim(env, capsys):
    _add("X-A1", "--spec", SPEC, "--row", "X-A1", "--wave", "1")
    _add("GAP-x", "--spec", SPEC, "--wave", "1")  # no row: a legitimate follow-up
    assert state.main(["spec-check", SPEC, "--batch", BATCH]) == 0
    out = capsys.readouterr().out
    # W1 rows nobody claims (E1, X-A2, T1-1) are the wave's to check, not this batch's (D752)
    assert (
        f"rows with no item in {BATCH} (0): -" in out and f"items with no row in {BATCH} (0)" in out
    )
    _add("X-OLD", "--spec", SPEC, "--row", "X-Z9")
    assert state.main(["spec-check", SPEC, "--batch", BATCH]) == 1
    assert "X-OLD (X-Z9)" in capsys.readouterr().out


def test_spec_check_wave_lists_the_wave_rows_no_batch_claims(env, capsys):
    _add("X-A1", "--spec", SPEC, "--row", "X-A1", "--wave", "1")
    _add("E1", "--spec", SPEC, "--row", "E1", "--wave", "1", batch="b-other")
    assert state.main(["spec-check", SPEC, "--wave", "1"]) == 1
    out = capsys.readouterr().out
    # E1 and X-A1 are claimed (in any batch); E2 and X-MC are W2 rows
    assert "rows with no item in wave W1 (2): X-A2, T1-1" in out
    assert state.main(["spec-check", SPEC, "--wave", "2"]) == 1
    assert "rows with no item in wave W2 (2): E2, X-MC" in capsys.readouterr().out
    # the whole-spec view is unchanged
    assert state.main(["spec-check", SPEC]) == 1
    assert "rows with no item (4): E2, X-A2, X-MC, T1-1" in capsys.readouterr().out


def test_spec_check_refuses_batch_and_wave_together(env, capsys):
    assert state.main(["spec-check", SPEC, "--batch", BATCH, "--wave", "1"]) == 2
    assert "--batch or --wave" in capsys.readouterr().err


def test_spec_check_exits_2_on_a_missing_spec_or_bad_ref(env, capsys):
    assert state.main(["spec-check", "G-0101-sample@v9"]) == 2
    assert "not found" in capsys.readouterr().err
    assert state.main(["spec-check", "not-a-spec"]) == 2


# ---- T2-4 review / verified --------------------------------------------------------------


def test_only_review_with_an_existing_report_moves_to_verified(env, capsys):
    report = env / "review.md"
    report.write_text("verdict: pass\n")
    _add("X-A1", "--spec", SPEC, "--row", "X-A1")
    # not from todo, and not without a report
    assert state.main(["item", "set", "X-A1", "--status", "verified", "--report", str(report)]) == 1
    assert "only from review" in capsys.readouterr().err
    assert state.main(["item", "set", "X-A1", "--status", "review"]) == 0
    assert state.main(["item", "set", "X-A1", "--status", "verified"]) == 1
    assert "--report" in capsys.readouterr().err
    missing = str(env / "nope.md")
    assert state.main(["item", "set", "X-A1", "--status", "verified", "--report", missing]) == 1
    assert "does not exist" in capsys.readouterr().err
    assert _item("X-A1")["status"] == "review"
    assert state.main(["item", "set", "X-A1", "--status", "verified", "--report", str(report)]) == 0
    it = _item("X-A1")
    assert (it["status"], it["report"]) == ("verified", str(report.resolve()))
    ev = [e for e in _events() if e["kind"] == "item-status"][-1]
    assert (ev["status"], ev["report"]) == ("verified", str(report.resolve()))


def test_report_without_verified_is_refused(env, capsys):
    report = env / "review.md"
    report.write_text("x\n")
    _add("I1")
    assert state.main(["item", "set", "I1", "--status", "doing", "--report", str(report)]) == 1
    assert "--report goes with --status verified" in capsys.readouterr().err


def test_open_items_lets_verified_and_done_pass_and_blocks_the_rest(env):
    report = env / "review.md"
    report.write_text("x\n")
    for rid in ("A", "B", "C", "D"):
        _add(rid, "--spec", SPEC, "--row", "E1")
    for rid in ("A", "B"):
        state.main(["item", "set", rid, "--status", "review"])
    state.main(["item", "set", "A", "--status", "verified", "--report", str(report)])
    # a spec item reaches done only through verified (WS-gap-done-needs-verified)
    state.main(["item", "set", "C", "--status", "review"])
    state.main(["item", "set", "C", "--status", "verified", "--report", str(report)])
    state.main(["item", "set", "C", "--status", "done"])
    _add("OLD", track="t1")
    st = state.read_state()
    blocking = sorted(i["id"] for i in state.open_items(st, "t1", BATCH))
    assert blocking == ["B", "D", "OLD"]


# ---- T2-5 staleness ----------------------------------------------------------------------


def test_stale_items_uses_the_injected_clock():
    t0 = dt.datetime(2026, 12, 17, 0, 0, tzinfo=dt.UTC)
    st = state.empty_state()
    st["items"] = [
        {"id": "D", "batch": BATCH, "status": "doing", "updated_at": "2026-12-15T23:00:00Z"},
        {"id": "R", "batch": BATCH, "status": "review", "at": "2026-12-15T00:00:00Z"},
        {"id": "F", "batch": BATCH, "status": "doing", "updated_at": "2026-12-16T12:00:00Z"},
        {"id": "T", "batch": BATCH, "status": "todo", "updated_at": "2026-12-01T00:00:00Z"},
        {"id": "W", "batch": "other", "status": "doing", "updated_at": "2026-12-01T00:00:00Z"},
    ]
    stale = state.stale_items(st, BATCH, now=t0)
    assert [(i["id"], round(h)) for i, h in stale] == [("D", 25), ("R", 48)]
    later = t0 + dt.timedelta(hours=13)
    assert [i["id"] for i, _ in state.stale_items(st, BATCH, now=later)] == ["D", "R", "F"]


def test_stale_doing_item_is_flagged_in_ledger_and_blocks_check(env, capsys):
    _add("S1")
    _add("S2")
    state.main(["item", "set", "S1", "--status", "doing"])
    state.main(["item", "set", "S2", "--status", "review"])
    _age("S1", 30)
    capsys.readouterr()
    state.main(["ledger", "--batch", BATCH])
    out = capsys.readouterr().out
    assert "S1 (doing)" in out and "[STALE 30h]" in out
    assert "S2 (review)" in out and out.count("[STALE") == 1
    with state.locked_state() as st:
        st["deploy_branch"]["tip"] = "0" * 40
    assert state.main(["check", "--batch", BATCH, "--no-refresh"]) == 1
    out = capsys.readouterr().out
    assert "BLOCKED item S1 (doing" in out and "S2" not in out
    state.main(["item", "set", "S1", "--status", "doing"])  # a fresh event clears it
    capsys.readouterr()
    assert state.main(["check", "--batch", BATCH, "--no-refresh"]) == 0


def test_check_without_batch_lists_no_stale_items():
    st = state.empty_state()
    st["deploy_branch"]["tip"] = "0" * 40
    st["items"] = [
        {"id": "D", "batch": BATCH, "status": "doing", "updated_at": "2020-01-01T00:00:00Z"}
    ]
    block, _ = state.blockers(st, "s", None, None)
    assert block == []


# ---- T2-6 next ---------------------------------------------------------------------------


def test_next_prints_todo_items_whose_dependencies_are_verified_or_done(env, capsys):
    report = env / "review.md"
    report.write_text("x\n")
    _add("A1", "--spec", SPEC, "--row", "X-A1", "--wave", "1")
    _add("A2", "--spec", SPEC, "--row", "X-A2", "--wave", "1", "--depends", "A1")
    _add("B0", "--wave", "2")
    _add("C9", "--depends", "GHOST")
    _add("N1")  # no wave: after every waved item
    _add("A0", "--wave", "1")
    state.main(["item", "set", "A0", "--status", "doing"])  # not todo: not listed
    capsys.readouterr()
    assert state.main(["next", "--batch", BATCH]) == 0
    out = capsys.readouterr().out
    listed = [ln.split()[0] for ln in out.splitlines() if ln.startswith("  ")]
    assert listed == ["A1", "B0", "N1"]
    assert "A2 waits on A1 (todo)" in out and "C9 waits on GHOST (unknown)" in out
    state.main(["item", "set", "A1", "--status", "review"])
    state.main(["item", "set", "A1", "--status", "verified", "--report", str(report)])
    capsys.readouterr()
    state.main(["next", "--batch", BATCH])
    listed = [ln.split()[0] for ln in capsys.readouterr().out.splitlines() if ln.startswith("  ")]
    assert listed == ["A2", "B0", "N1"]


# ---- T2-7 state dir ----------------------------------------------------------------------


def test_state_dir_can_live_outside_git(tmp_path, monkeypatch):
    home = tmp_path / "Juli-AI-v2" / "state"
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(home))
    monkeypatch.chdir(tmp_path)  # not a git repo
    assert state.main(["item", "add", BATCH, "I1", "--track", "t1", "--text", "x"]) == 0
    assert (home / "STATE.json").exists() and (home / "events.jsonl").exists()


def test_migrate_dir_copies_and_checks_counts(env, capsys):
    _add("I1")
    _add("I2")
    src = state.state_dir()
    before = (src / "STATE.json").read_text()
    dest = env / "new-state"
    capsys.readouterr()
    assert state.main(["migrate-dir", str(dest)]) == 0
    out = capsys.readouterr().out
    assert "events 2 = 2" in out and "items 2 = 2" in out and "decisions 0 = 0" in out
    assert f"export JULI_FASTTRACK_STATE_DIR={dest.resolve()}" in out
    assert (dest / "STATE.json").read_text() == before
    assert (src / "STATE.json").read_text() == before  # the source is never deleted
    assert state.main(["migrate-dir", str(dest)]) == 1  # dest already has a STATE.json
    assert "already has" in capsys.readouterr().err
    assert state.main(["migrate-dir", str(src)]) == 1


def test_migrate_dir_reports_a_count_mismatch(env, monkeypatch, capsys):
    _add("I1")
    real_copy = shutil.copy2

    def short_copy(a, b, **kw):
        real_copy(a, b, **kw)
        if str(a).endswith("events.jsonl"):
            Path(b).write_text("")

    monkeypatch.setattr(state.shutil, "copy2", short_copy)
    assert state.main(["migrate-dir", str(env / "d2")]) == 1
    assert "MISMATCH events 1 != 0" in capsys.readouterr().err


# ---- T2-1 unlabelled-decisions file ------------------------------------------------------


def test_unlabelled_file_lives_in_the_work_dir(env, capsys):
    assert state.unlabelled_file() == env / "work" / "_tools" / "decisions-unlabelled.md"
    assert state.main(["decisions-label"]) == 0
    assert (env / "work" / "_tools" / "decisions-unlabelled.md").exists()
    src = (REPO / "fasttrack" / "state.py").read_text()
    assert "fasttrack-notes/2026-12-08" not in src


# ---- T2-8 an old STATE.json loads unchanged ----------------------------------------------


def test_old_state_json_loads_and_renders(env, capsys):
    old = state.empty_state()
    old["items"] = [
        {"id": "O1", "batch": BATCH, "track": "t1", "text": "old", "status": "doing",
         "severity": "normal", "evidence": "", "at": "2026-12-01T00:00:00Z",
         "updated_at": "2026-12-01T00:00:00Z"},
    ]  # fmt: skip
    d = state.state_dir()
    d.mkdir(parents=True)
    (d / "STATE.json").write_text(json.dumps(old))
    assert state.main(["ledger", "--batch", BATCH]) == 0
    assert state.main(["next", "--batch", BATCH]) == 0
    assert state.main(["--json", "show"]) == 0
    assert state.main(["item", "set", "O1", "--status", "done"]) == 0
    assert _item("O1")["status"] == "done"


def test_cli_help_lists_the_new_commands():
    out = subprocess.run(
        [sys.executable, str(REPO / "fasttrack" / "state.py"), "--help"],
        capture_output=True,
        text=True,
    ).stdout
    assert "spec-check" in out and "migrate-dir" in out and "next" in out


# ---- GAP-spec-check-acceptance-rows: §10 rows covered through the §11 Acceptance column ----

ACC = "G-0102-acc@v1"


def _acc_text() -> str:
    return (FIXTURE_DESIGN / "grills" / "G-0102-acc" / "v1.md").read_text()


def test_parse_spec_acceptance_reads_ranges_and_free_text_cells():
    ten, named = state.parse_spec_acceptance(_acc_text())
    assert ten == ["A1", "A2", "A3", "A4", "A5"]
    assert named == {"ACC-C1": {"A1", "A2", "A3"}, "ACC-R1": {"A4"}}


def test_parse_spec_acceptance_accepts_the_acceptance_rows_header_and_an_ascii_range():
    text = (
        "## 10. Acceptance table\n| Row | Check |\n|---|---|\n| A1 | x |\n| A2 | y |\n\n"
        "## 11. Items\n| Item | What | Acceptance rows |\n|---|---|---|\n| X-1 | w | A1-A2 |\n"
    )
    assert state.parse_spec_acceptance(text) == (["A1", "A2"], {"X-1": {"A1", "A2"}})


def test_spec_check_covers_section_10_rows_through_the_acceptance_column(env, capsys):
    _add("c1", "--spec", ACC, "--row", "ACC-C1")
    _add("r1", "--spec", ACC, "--row", "ACC-R1")
    _add("d1", "--spec", ACC, "--row", "ACC-D1")
    capsys.readouterr()
    assert state.main(["spec-check", ACC]) == 1
    out = capsys.readouterr().out
    assert "rows with no item (1): A5" in out  # named by no §11 row: a real gap, still reported
    assert "§10 rows covered through §11 acceptance: 4" in out


def test_spec_check_batch_only_requires_the_rows_of_that_batchs_items(env, capsys):
    _add("c1", "--spec", ACC, "--row", "ACC-C1", "--wave", "2")
    _add("r1", "--spec", ACC, "--row", "ACC-R1", batch="b-other")
    capsys.readouterr()
    state.main(["spec-check", ACC, "--batch", BATCH])
    out = capsys.readouterr().out
    # A batch is answerable only for the rows its items claim: A4 (another batch's item) and A5
    # (nobody's) are not MISSING here; unclaimed rows are checked per wave (--wave, D752)
    assert f"rows with no item in {BATCH} (0): -" in out
    assert "A4" not in out.split("rows with no item")[1].split("\n")[0]


def test_spec_check_without_an_acceptance_column_is_unchanged(env, capsys):
    _add("e1", "--spec", SPEC, "--row", "E1")
    capsys.readouterr()
    assert state.main(["spec-check", SPEC]) == 1
    out = capsys.readouterr().out
    assert "rows with no item (5): E2, X-A1, X-A2, X-MC, T1-1" in out
    assert "covered through" not in out


# ---- PS-4 spec-carry ---------------------------------------------------------------------

CARRY_V1 = """---
id: G-0202-carry
version: v1
---
## 11. Items
| Item | What | Wave |
|---|---|---|
| C-A | stays | W1 |
| C-B | removed in v2 | W1 |
| C-C | stays too | W2 |
"""
CARRY_V2 = (
    CARRY_V1.replace("v1", "v2").replace("| C-B | removed in v2 | W1 |\n", "")
    + "| C-D | new in v2 | W2 |\n"
)


@pytest.fixture()
def carry(env):
    d = env / "design" / "grills" / "G-0202-carry"
    d.mkdir(parents=True)
    (d / "v1.md").write_text(CARRY_V1)
    (d / "v2.md").write_text(CARRY_V2)
    return d


def test_spec_carry_dry_run_reports_and_writes_nothing(carry, env, capsys):
    for rid in ("C-A", "C-B", "C-C"):
        _add(rid, "--spec", "G-0202-carry@v1", "--row", rid)
    before = _state()
    capsys.readouterr()
    assert state.main(["spec-carry", "G-0202-carry@v1", "G-0202-carry@v2"]) == 0
    out = capsys.readouterr().out
    assert "would carry 2 item(s) (3 linked to G-0202-carry@v1)" in out
    assert "rows new in G-0202-carry@v2 (need items) (1): C-D" in out
    assert "rows removed from G-0202-carry@v1 (1): C-B" in out
    assert "needs a decision: C-B" in out and "dry run" in out
    assert _state()["items"] == before["items"]


def test_spec_carry_apply_relinks_only_items_whose_row_survives(carry, env, capsys):
    for rid in ("C-A", "C-B", "C-C"):
        _add(rid, "--spec", "G-0202-carry@v1", "--row", rid)
    _add("C-OLD", "--spec", "G-0202-carry@v1", "--row", "C-A")
    state.main(["drop", "C-OLD", "--approved-by", "owner", "--successor", "C-A"])
    assert state.main(["spec-carry", "G-0202-carry@v1", "G-0202-carry@v2", "--apply"]) == 0
    assert {i["id"]: i["spec"] for i in _state()["items"]} == {
        "C-A": "G-0202-carry@v2",
        "C-B": "G-0202-carry@v1",  # row removed: left for a decision
        "C-C": "G-0202-carry@v2",
        "C-OLD": "G-0202-carry@v1",  # dropped: never relinked
    }
    ev = [e for e in _events() if e["kind"] == "spec-carry"][-1]
    assert ev["carried"] == ["C-A", "C-C"]
    capsys.readouterr()
    assert state.main(["spec-check", "G-0202-carry@v2"]) == 1
    assert "rows with no item (1): C-D" in capsys.readouterr().out


def test_spec_carry_refuses_bad_refs_other_specs_and_missing_files(carry, env, capsys):
    assert state.main(["spec-carry", "G-0202-carry@v1", "G-0202-carry@v1"]) == 2
    assert state.main(["spec-carry", "G-0202-carry@v1", "G-0101-sample@v2"]) == 2
    assert "two versions of one spec" in capsys.readouterr().err
    assert state.main(["spec-carry", "G-0202-carry@v1", "G-0202-carry@v9"]) == 2
    assert "not found" in capsys.readouterr().err
    assert state.main(["spec-carry", "nope", "G-0202-carry@v2"]) == 2


# ---- PS-6 an umbrella is not done while open items depend on it ---------------------------


def test_umbrella_cannot_be_done_while_an_open_child_depends_on_it(env, capsys):
    _add("UMB")
    _add("KID1", "--depends", "UMB")
    _add("KID2", "--depends", "UMB,OTHER")
    state.main(["item", "set", "KID1", "--status", "doing"])
    state.main(["item", "set", "KID2", "--status", "waiting"])
    capsys.readouterr()
    assert state.main(["item", "set", "UMB", "--status", "done"]) == 1
    err = capsys.readouterr().err
    assert "REFUSED" in err and "KID1 (doing" in err and "KID2 (waiting" in err
    assert _item("UMB")["status"] == "todo"
    state.main(["item", "set", "KID1", "--status", "done"])
    state.main(["drop", "KID2", "--approved-by", "owner", "--successor", "KID1"])
    assert state.main(["item", "set", "UMB", "--status", "done"]) == 0
    assert _item("UMB")["status"] == "done"


def test_a_child_of_a_review_umbrella_also_blocks_verified(env, capsys):
    report = env / "r.md"
    report.write_text("x\n")
    _add("UMB")
    _add("KID", "--depends", "UMB")
    state.main(["item", "set", "KID", "--status", "doing"])
    state.main(["item", "set", "UMB", "--status", "review"])
    capsys.readouterr()
    rc = state.main(["item", "set", "UMB", "--status", "verified", "--report", str(report)])
    assert rc == 1
    assert "KID" in capsys.readouterr().err and _item("UMB")["status"] == "review"


def test_a_todo_dependent_does_not_block_its_prerequisite_from_done(env):
    """`next` waits on done/verified prerequisites: a todo dependent must not pin them open."""
    _add("PRE")
    _add("NEXT1", "--depends", "PRE")
    assert state.main(["item", "set", "PRE", "--status", "done"]) == 0
    assert _item("PRE")["status"] == "done"
