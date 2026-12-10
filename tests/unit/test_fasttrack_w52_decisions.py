"""W52 T5 + T7 (owner D359/D360): decisions by component, enforced; SCREEN row for UI batches.

Fake decisions and fake components only: no client data, no network, no LLM, no real state."""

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


state = _load("w52_state", REPO / "fasttrack" / "state.py")
brief_rules = _load("w52_brief_rules", REPO / "fasttrack" / "bin" / "brief_rules.py")

BATCH = "main"


def _with_goals(args: list[str]) -> list[str]:
    """batch 9 tc-goals: decide and ask --rec need --goals; these tests check other rows,
    so they score every goal neutral (the goals rows are tested in test_fasttrack_b9_goals)."""
    needs = args[:1] == ["decide"] or (args[:1] == ["ask"] and "--rec" in args)
    if needs and "--goals" not in args:
        return [*args, "--goals", " ".join(f"{g.id}:0" for g in state.load_goals())]
    return args


def _main(args: list[str]) -> int:
    return state.main(_with_goals(args))


def _comp(prefix: str, *keywords: str, ui: bool = False):
    return SimpleNamespace(
        paths=(prefix,),
        keywords=keywords,
        ui=ui,
        matches=lambda p, prefix=prefix: p.startswith(prefix),
    )


COMPS = {
    "metrics": _comp("services/metrics/", "gmv", "biên lợi nhuận"),
    "demo": _comp("apps/demo/", "màn hình", ui=True),
    "pipeline": _comp("fasttrack/", "ledger"),
    "cards": _comp("services/cards/", "thẻ", "card", ui=True),
}
TRACKED = ["services/metrics/registry.py", "apps/demo/page.tsx", "fasttrack/state.py"]


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    _git(r, "config", "user.email", "t@example.com")
    _git(r, "config", "user.name", "t")
    (r / "a.txt").write_text("a\n")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "base")
    monkeypatch.chdir(r)
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(state, "load_comps", lambda root=None: dict(COMPS))
    monkeypatch.setattr(state, "component_names", lambda root=None: set(COMPS))
    monkeypatch.setattr(state, "_tracked_files", lambda: list(TRACKED))
    return r


def _state() -> dict:
    return json.loads((state.state_dir() / "STATE.json").read_text())


def _put(batch_components=("metrics",), decisions=()):
    with state.locked_state() as st:
        st["batches"][BATCH] = {
            "status": "building",
            "notes": [],
            "components": list(batch_components),
        }
        st["decisions"] = [dict(d) for d in decisions]


def _dec(i, text, **kw):
    return {"id": i, "text": text, "by": "owner", "at": "2026-12-01T00:00:00Z", **kw}


# ---------------------------------------------------------------------------- T5a decide


def test_decide_defaults_to_the_batch_components(repo, capsys):
    _put(("metrics", "demo"))
    assert _main(["decide", "GMV is the shop total", "--batch", BATCH]) == 0
    assert _state()["decisions"][-1]["components"] == ["metrics", "demo"]


def test_decide_component_flag_overrides_and_accepts_all(repo):
    _put(("metrics",))
    assert _main(["decide", "a", "--batch", BATCH, "--component", "cards,demo"]) == 0
    assert _main(["decide", "b", "--component", "all"]) == 0
    got = [d["components"] for d in _state()["decisions"]]
    assert got == [["cards", "demo"], ["all"]]


def test_decide_unknown_component_is_refused(repo, capsys):
    _put(())
    assert _main(["decide", "a", "--component", "nope"]) == 1
    assert "REFUSED unknown component nope" in capsys.readouterr().err
    assert _state()["decisions"] == []


# ---------------------------------------------------------------------------- T5a label


def _label_args(*extra: str, tmp: Path):
    return ["decisions-label", "--review-file", str(tmp / "unl.md"), *extra]


FAKES = [
    _dec(1, "batch decision without words", batch=BATCH),
    _dec(2, "Edit services/metrics/registry.py so margin is one formula"),
    _dec(3, "page.tsx shows the card"),  # bare file name -> demo (+ keyword card -> cards)
    _dec(4, "Hiển thị biên lợi nhuận hai lần"),  # keyword only -> metrics
    _dec(5, "the weather is nice"),  # nothing -> review file
    _dec(6, "GMV thẻ màn hình ledger all at once"),  # four components -> ambiguous
    _dec(7, "old rule about gmv"),
    _dec(8, "new rule about gmv", supersedes=7),
]


def test_label_dry_run_prints_reasons_and_writes_nothing(repo, tmp_path, capsys):
    _put(("pipeline",), FAKES)
    assert state.main(_label_args(tmp=tmp_path)) == 0
    out = capsys.readouterr().out
    assert "D1 -> pipeline  [pipeline: batch main]" in out
    assert "D2 -> metrics  [metrics: path services/metrics/registry.py]" in out
    assert "D3 -> cards, demo" in out and "path page.tsx" in out
    assert "D4 -> metrics  [metrics: keyword biên lợi nhuận]" in out
    assert "D5 -> ?" in out and "D6 -> ?" in out
    assert "D7 -> inactive (superseded by D8)" in out
    assert "DRY RUN (nothing written)" in out
    assert all("components" not in d for d in _state()["decisions"])
    review = (tmp_path / "unl.md").read_text()
    assert "D5 |" in review and "D6 |" in review and "D4 |" not in review


def test_label_apply_writes_components_and_marks_superseded_inactive(repo, tmp_path, capsys):
    _put(("pipeline",), FAKES)
    assert state.main(_label_args("--apply", tmp=tmp_path)) == 0
    by_id = {d["id"]: d for d in _state()["decisions"]}
    assert by_id[1]["components"] == ["pipeline"]
    assert by_id[2]["components"] == ["metrics"]
    assert by_id[4]["components"] == ["metrics"]
    assert "components" not in by_id[5] and "components" not in by_id[6]
    assert by_id[7]["superseded_by"] == 8 and by_id[7]["active"] is False
    assert not state.decision_active(by_id[7])
    # a second run keeps the labels and relabels nothing
    assert state.main(_label_args("--apply", tmp=tmp_path)) == 0
    assert "0 labelled, 2 unlabelled, 6 already labelled" in capsys.readouterr().out


def test_label_counts_per_component(repo, tmp_path, capsys):
    _put(("pipeline",), FAKES)
    state.main(_label_args(tmp=tmp_path))
    out = capsys.readouterr().out
    assert "labelled per component: cards=1, demo=1, metrics=" in out
    assert "unlabelled by best candidate:" in out


# ---------------------------------------------------------------------------- T5b ledger


def _ledger(max_chars: int = 12000) -> str:
    with state.locked_state(write=False) as st:
        return state.render_ledger(st, BATCH, max_chars)


def test_ledger_prints_every_active_decision_of_the_batch_components(repo):
    decs = [_dec(i, f"metrics rule number {i}", components=["metrics"]) for i in range(1, 31)]
    decs += [
        _dec(31, "demo only rule", components=["demo"]),
        _dec(32, "global owner rule", components=["all"]),
        _dec(33, "superseded metrics rule", components=["metrics"], superseded_by=34),
        _dec(34, "unlabelled rule"),
    ]
    _put(("metrics",), decs)
    out = _ledger()
    for i in range(1, 31):
        assert f"  D{i}: metrics rule number {i}" in out
    assert "D32: global owner rule" in out
    assert "D31" not in out and "D33" not in out
    assert "(31 active for metrics)" in out
    assert "1 active decisions carry no component label yet" in out


def test_ledger_lists_ids_and_the_command_when_over_budget(repo):
    decs = [_dec(i, "x" * 150, components=["metrics"]) for i in range(1, 80)]
    _put(("metrics",), decs)
    out = _ledger(max_chars=3000)
    assert "too many to list" in out
    assert "D1, D2, D3" in out
    assert "python fasttrack/state.py decisions --component metrics" in out
    assert "x" * 150 not in out


def test_decisions_command_prints_full_text(repo, capsys):
    long = "w" * 400
    _put(("metrics",), [_dec(1, long, components=["metrics"]), _dec(2, "o", components=["demo"])])
    assert _main(["decisions", "--component", "metrics"]) == 0
    out = capsys.readouterr().out
    assert f"D1 [metrics] (2026-12-01): {long}" in out and "D2" not in out


# ---------------------------------------------------------------------------- T5c ready


def _report(tmp_path: Path, rows: dict[str, tuple[str, str]], name: str = "rep.md") -> Path:
    lines = ["## Acceptance", "| id | requirement | evidence |", "|---|---|---|"]
    lines += [f"| {rid} | {req} | {ev} |" for rid, (req, ev) in rows.items()]
    p = tmp_path / name
    p.write_text("\n".join(lines) + "\n")
    return p


def _valid_gate(monkeypatch):
    monkeypatch.setattr(state, "gate_problem", lambda sha, get, pr=None: (None, "f" * 40))


def _ready(report: Path) -> int:
    sha = _git(Path.cwd(), "rev-parse", "HEAD")
    return state.main(
        ["ready", "s1", "--report", str(report), "--sha", sha, "--batch", BATCH, "--branch", "main"]
    )


def test_ready_refuses_when_a_decision_has_no_row_and_names_the_ids(
    repo, tmp_path, monkeypatch, capsys
):
    _valid_gate(monkeypatch)
    _put(("metrics",), [_dec(5, "a", components=["metrics"]), _dec(6, "b", components=["metrics"])])
    rep = _report(tmp_path, {"A1": ("do x", "test ok"), "D5": ("rule D5", "diff ok")})
    assert _ready(rep) == 1
    err = capsys.readouterr().err
    assert "D6" in err and "D5," not in err.split("components")[-1]
    assert "main/s1" not in _state()["slices"]


def test_ready_accepts_n_a_evidence_and_one_row_citing_several_ids(
    repo, tmp_path, monkeypatch, capsys
):
    _valid_gate(monkeypatch)
    _put(("metrics",), [_dec(5, "a", components=["metrics"]), _dec(6, "b", components=["metrics"])])
    rep = _report(
        tmp_path, {"A1": ("do x", "test ok"), "R": ("owner rules D5, D6", "n/a: not touched")}
    )
    assert _ready(rep) == 0
    assert _state()["slices"]["main/s1"]["state"] == "ready"


def test_ready_ignores_superseded_and_other_component_decisions(repo, tmp_path, monkeypatch):
    _valid_gate(monkeypatch)
    _put(
        ("metrics",),
        [
            _dec(5, "a", components=["demo"]),
            _dec(6, "b", components=["metrics"], superseded_by=9),
        ],
    )
    assert _ready(_report(tmp_path, {"A1": ("do x", "ok")})) == 0


def test_a_slice_already_ready_stays_ready(repo, tmp_path, monkeypatch):
    _valid_gate(monkeypatch)
    _put(("metrics",), [])
    rep = _report(tmp_path, {"A1": ("do x", "ok")})
    assert _ready(rep) == 0
    with state.locked_state() as st:
        st["decisions"].append(_dec(5, "late", components=["metrics"]))
    assert _ready(rep) == 0


# ---------------------------------------------------------------------------- brief_rules


def _brief(tmp_path: Path, capsys, text: str, *argv: str) -> str:
    b = tmp_path / "brief.md"
    b.write_text(text)
    mem = tmp_path / "mem"
    mem.mkdir(exist_ok=True)
    brief_rules.main([str(b), "--memory-dir", str(mem), *argv])
    return capsys.readouterr().out


def test_brief_rules_prints_a_row_for_every_active_decision_of_the_components(
    repo, tmp_path, capsys
):
    decs = [_dec(i, f"unrelated words {i}", components=["metrics"]) for i in range(1, 21)]
    decs.append(_dec(30, "gone", components=["metrics"], superseded_by=31))
    decs.append(_dec(31, "other component", components=["demo"]))
    _put(("metrics",), decs)
    out = _brief(tmp_path, capsys, f"Do a thing in batch {BATCH}.", "--batch", BATCH)
    rows = [ln for ln in out.splitlines() if ln.startswith("| D")]
    assert [r.split(" |")[0] for r in rows] == [f"| D{i}" for i in range(1, 21)]
    assert "n/a: <reason>" in rows[0]


def test_brief_rules_finds_the_batch_the_brief_names(repo, tmp_path, capsys):
    _put(("metrics",), [_dec(1, "metrics rule", components=["metrics"])])
    out = _brief(tmp_path, capsys, f"Work on {BATCH} please")
    assert "| D1 |" in out


# ---------------------------------------------------------------------------- T7 SCREEN


def test_brief_rules_prints_a_screen_row_for_ui_components(repo, tmp_path, capsys):
    _put(("metrics",), [])
    no_ui = _brief(tmp_path, capsys, "plain", "--batch", BATCH, "--component", "metrics,pipeline")
    assert "| SCREEN |" not in no_ui
    ui = _brief(tmp_path, capsys, "plain", "--batch", BATCH, "--component", "demo")
    row = next(ln for ln in ui.splitlines() if ln.startswith("| SCREEN "))
    assert "waived: owner <date> <reason>" in row and "Chrome" in row


def test_real_components_toml_marks_the_ui_components():
    ui = brief_rules.ui_components(REPO / "fasttrack")
    assert ui == {"demo", "cards", "ui-shared", "connector"}


def _screen_rows(ev: str) -> dict[str, tuple[str, str]]:
    return {"A1": ("do x", "ok"), "SCREEN": ("walk", ev), "LIVE": ("live", "")}


def _deploy(monkeypatch, tmp_path, screen_ev: str):
    _valid_gate(monkeypatch)
    _put(("demo",), [])
    rep = _report(tmp_path, _screen_rows(""))
    assert _ready(rep) == 0
    assert _main(["tag-record", "t1", "a" * 40, "--session", "s"]) == 0
    assert _main(["tag-result", "t1", "--conclusion", "success"]) == 0
    return _report(tmp_path, {**_screen_rows(screen_ev), "LIVE": ("live", "numbers match")}, "d.md")


def _done(report: Path) -> int:
    return _main(["done", "s1", "--report", str(report), "--tag", "t1", "--batch", BATCH])


def test_slice_with_a_screen_row_is_screen_due_after_the_deploy(repo, tmp_path, monkeypatch):
    rep = _deploy(monkeypatch, tmp_path, "")
    rec = _state()["slices"]["main/s1"]
    assert rec["screen"] == "due" and rec["screen_tag"] == "t1"
    assert state.slice_needs_screen("s1") is True
    assert state.slice_needs_screen("other") is False
    assert rep.exists()
    first = _ledger().splitlines()[0]
    assert first == ("SCREEN WALK DUE: s1 (tag t1) — ask the owner to hand over Chrome")
    with state.locked_state(write=False) as st:
        assert state.render_ledger(st, None).splitlines()[0].startswith("SCREEN WALK DUE: main/s1")


def test_done_refuses_an_empty_or_missing_screen_capture(repo, tmp_path, monkeypatch, capsys):
    _deploy(monkeypatch, tmp_path, "")
    bad = _report(
        tmp_path,
        {**_screen_rows("seen it"), "LIVE": ("live", "ok")},
        "bad.md",
    )
    assert _done(bad) == 1
    assert "row SCREEN: evidence must be an existing capture path" in capsys.readouterr().err
    gone = _report(
        tmp_path,
        {**_screen_rows(f"{tmp_path}/fasttrack-notes/nope.png"), "LIVE": ("live", "ok")},
        "gone.md",
    )
    assert _done(gone) == 1
    assert "nope.png does not exist" in capsys.readouterr().err
    assert _state()["slices"]["main/s1"]["screen"] == "due"


def test_done_accepts_a_capture_path_and_clears_screen_due(repo, tmp_path, monkeypatch):
    _deploy(monkeypatch, tmp_path, "")
    shot = tmp_path / "walk.png"
    shot.write_bytes(b"png")
    ok = _report(tmp_path, {**_screen_rows(str(shot)), "LIVE": ("live", "ok")}, "ok.md")
    assert _done(ok) == 0
    assert _state()["slices"]["main/s1"]["screen"] == "done"
    assert state.slice_needs_screen("s1") is False
    assert "SCREEN WALK DUE" not in _ledger()


def test_done_accepts_an_owner_waiver_and_rejects_a_bare_one(repo, tmp_path, monkeypatch, capsys):
    _deploy(monkeypatch, tmp_path, "")
    bare = _report(tmp_path, {**_screen_rows("waived: no time"), "LIVE": ("live", "ok")}, "b.md")
    assert _done(bare) == 1
    capsys.readouterr()
    ok = _report(
        tmp_path,
        {**_screen_rows("waived: owner 2026-12-09 backend-only change"), "LIVE": ("live", "ok")},
        "w.md",
    )
    assert _done(ok) == 0


def test_done_for_a_slice_without_a_screen_row_is_unchanged(repo, tmp_path, monkeypatch):
    _valid_gate(monkeypatch)
    _put(("metrics",), [])
    assert _ready(_report(tmp_path, {"A1": ("x", "ok"), "LIVE": ("l", "")})) == 0
    assert _main(["tag-record", "t1", "a" * 40, "--session", "s"]) == 0
    assert _main(["tag-result", "t1", "--conclusion", "success"]) == 0
    rep = _report(tmp_path, {"A1": ("x", "ok"), "LIVE": ("l", "match")}, "n.md")
    assert _done(rep) == 0
    assert "screen" not in _state()["slices"]["main/s1"]
