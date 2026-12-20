"""W49 pipeline: recorded ready/done states, platform evidence that predates the code, the
capture cache and ranked decision matching. No network, no database."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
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


state = _load("w49_state", REPO / "fasttrack" / "state.py")
capture_cache = _load("w49_capture_cache", REPO / "fasttrack" / "bin" / "capture_cache.py")
brief_rules = _load("w49_brief_rules", REPO / "fasttrack" / "bin" / "brief_rules.py")

T0 = 1_700_000_000  # the slice's first commit time (fixed, so mtimes can be compared)


def _git(cwd: Path, *args: str, env: dict | None = None) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env
    ).stdout.strip()


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    """main = the batch branch; 'slice' branches off it with its first commit at T0."""
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    _git(r, "config", "user.email", "t@example.com")
    _git(r, "config", "user.name", "t")
    (r / "a.txt").write_text("a\n")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "base")
    _git(r, "checkout", "-qb", "slice")
    (r / "b.txt").write_text("b\n")
    _git(r, "add", "-A")
    env = {**os.environ, "GIT_COMMITTER_DATE": f"{T0} +0000", "GIT_AUTHOR_DATE": f"{T0} +0000"}
    _git(r, "commit", "-qm", "first slice commit", env=env)
    monkeypatch.chdir(r)
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(tmp_path / "state"))
    return r


def _fake_get(*, valid: bool):
    def get(path: str):
        if "/actions/artifacts?" in path:
            if not valid:
                return {"artifacts": []}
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

    return get


def _report(tmp_path: Path, rows: dict[str, str], name: str = "report.md") -> Path:
    lines = [
        "## Sources",
        "x",
        "",
        "## Acceptance",
        "| id | requirement | source | verification | evidence |",
        "|---|---|---|---|---|",
    ]
    for rid, ev in rows.items():
        lines.append(f"| {rid} | req | src | ver | {ev} |")
    lines += ["", "## Tests", "none"]
    p = tmp_path / name
    p.write_text("\n".join(lines) + "\n")
    return p


def _run(monkeypatch, argv: list[str], *, valid: bool = True) -> int:
    monkeypatch.setattr(state, "github_get", _fake_get(valid=valid))
    return state.main(argv)


def _slices() -> dict:
    return json.loads((state.state_dir() / "STATE.json").read_text())["slices"]


def _ready(monkeypatch, report: Path, *extra: str, valid: bool = True) -> int:
    sha = _git(Path.cwd(), "rev-parse", "HEAD")
    return _run(
        monkeypatch,
        ["ready", "s1", "--report", str(report), "--sha", sha, "--batch", "main", *extra],
        valid=valid,
    )


# ---- A1 ---------------------------------------------------------------------------------


def test_ready_is_recorded_when_the_gate_is_valid_and_every_row_has_evidence(
    repo, tmp_path, monkeypatch, capsys
):
    rep = _report(tmp_path, {"A1": "test_x passes", "LIVE": ""})
    assert _ready(monkeypatch, rep) == 0
    out = capsys.readouterr().out
    assert out.startswith("ready: main/s1 sha ")
    assert _slices()["main/s1"]["state"] == "ready"


def test_ready_is_refused_when_the_gate_is_not_valid(repo, tmp_path, monkeypatch, capsys):
    rep = _report(tmp_path, {"A1": "test_x passes"})
    assert _ready(monkeypatch, rep, valid=False) == 1
    cap = capsys.readouterr()
    assert "gate is not VALID" in cap.err and "REFUSED" in cap.out
    assert not (state.state_dir() / "STATE.json").exists()  # nothing recorded


def test_ready_is_refused_on_an_empty_evidence_cell_and_names_the_row(
    repo, tmp_path, monkeypatch, capsys
):
    rep = _report(tmp_path, {"A1": "test_x passes", "A2": "  "})
    assert _ready(monkeypatch, rep) == 1
    assert "row A2: evidence cell is empty" in capsys.readouterr().err


def test_ready_is_refused_when_the_report_has_no_acceptance_table(
    repo, tmp_path, monkeypatch, capsys
):
    p = tmp_path / "r.md"
    p.write_text("## Sources\nnothing\n")
    assert _ready(monkeypatch, p) == 1
    assert "no `## Acceptance` table" in capsys.readouterr().err


def _tag(monkeypatch, tag: str, conclusion: str) -> None:
    assert state.main(["tag-record", tag, "a" * 40, "--session", "s"]) == 0
    assert state.main(["tag-result", tag, "--conclusion", conclusion]) == 0


def test_done_needs_a_ready_slice_a_successful_tag_and_the_live_row(
    repo, tmp_path, monkeypatch, capsys
):
    rep = _report(tmp_path, {"A1": "ok", "LIVE": ""})
    done = ["done", "s1", "--report", str(rep), "--tag", "t1", "--batch", "main"]
    assert state.main(done) == 1  # never marked ready
    assert "no recorded 'ready'" in capsys.readouterr().err
    assert _ready(monkeypatch, rep) == 0
    _tag(monkeypatch, "t1", "pending")
    assert state.main(done) == 1
    err = capsys.readouterr().err
    assert "LIVE row is missing or its evidence cell is empty" in err
    assert "result is pending, not success" in err
    rep2 = _report(
        tmp_path, {"A1": "ok", "LIVE": "sample shop + 1 real shop match, see sql.txt"}, "r2.md"
    )
    done2 = ["done", "s1", "--report", str(rep2), "--tag", "t1", "--batch", "main"]
    assert state.main(done2) == 1  # tag still pending
    assert state.main(["tag-result", "t1", "--conclusion", "success"]) == 0
    assert state.main(done2) == 0
    assert (
        capsys.readouterr().out.strip().splitlines()[-1].startswith("done: main/s1 tag t1 success")
    )
    assert _slices()["main/s1"]["state"] == "done"


def test_done_is_refused_for_an_unknown_tag(repo, tmp_path, monkeypatch, capsys):
    rep = _report(tmp_path, {"A1": "ok", "LIVE": "checked"})
    assert _ready(monkeypatch, rep) == 0
    assert state.main(["done", "s1", "--report", str(rep), "--tag", "nope", "--batch", "main"]) == 1
    assert "tag nope is not recorded" in capsys.readouterr().err


def test_show_and_render_list_slice_states_and_old_state_still_loads(
    repo, tmp_path, monkeypatch, capsys
):
    sd = state.state_dir()
    sd.mkdir(parents=True)
    old = state.empty_state()
    del old["slices"]  # a state file written before W49
    (sd / "STATE.json").write_text(json.dumps(old))
    assert state.main(["ab-assign", "b", "s2", "--session", "x"]) == 0
    rep = _report(tmp_path, {"A1": "ok"})
    assert _ready(monkeypatch, rep) == 0
    capsys.readouterr()
    assert state.main(["show"]) == 0
    out = capsys.readouterr().out
    assert "main/s1" in out and "ready" in out
    assert "b/s2" in out and "in progress" in out


# ---- A7 ---------------------------------------------------------------------------------


def _capture(tmp_path: Path, mtime: float, name: str = "page.html") -> Path:
    f = tmp_path / name
    f.write_text("<html></html>")
    os.utime(f, (mtime, mtime))
    return f


def test_a_capture_older_than_the_first_commit_is_accepted(repo, tmp_path, monkeypatch):
    cap = _capture(tmp_path, T0 - 3600)
    rep = _report(tmp_path, {"A1": "ok", "PLATFORM": f"{cap} + doc https://example.invalid/d"})
    assert _ready(monkeypatch, rep) == 0


def test_a_capture_newer_than_the_first_commit_is_refused(repo, tmp_path, monkeypatch, capsys):
    cap = _capture(tmp_path, T0 + 3600)
    rep = _report(tmp_path, {"A1": "ok", "PLATFORM": str(cap)})
    assert _ready(monkeypatch, rep) == 1
    assert "newer than the slice's first commit" in capsys.readouterr().err


def test_a_missing_capture_or_text_without_a_path_is_refused(repo, tmp_path, monkeypatch, capsys):
    rep = _report(tmp_path, {"A1": "ok", "PLATFORM": str(tmp_path / "nope.html")})
    assert _ready(monkeypatch, rep) == 1
    assert "does not exist" in capsys.readouterr().err
    rep = _report(tmp_path, {"A1": "ok", "PLATFORM": "I looked at the page"}, "r2.md")
    assert _ready(monkeypatch, rep) == 1
    assert "must be a capture/probe path" in capsys.readouterr().err


def test_a_waiver_needs_a_reason(repo, tmp_path, monkeypatch, capsys):
    rep = _report(tmp_path, {"A1": "ok", "PLATFORM": "waived: tooling slice, no vendor behaviour"})
    assert _ready(monkeypatch, rep) == 0
    for bad in ("waived", "waived:", "waived — "):
        rep = _report(tmp_path, {"A1": "ok", "PLATFORM": bad}, "r2.md")
        assert _ready(monkeypatch, rep) == 1, bad
    assert "needs a reason" in capsys.readouterr().err


def test_a_cache_hit_counts_as_evidence(repo, tmp_path, monkeypatch):
    src = _capture(tmp_path, T0 - 7200, "probe.json")
    entry = capture_cache.put("shopee voucher page", [src], root=tmp_path / "cache")
    hit = capture_cache.get("shopee voucher page", root=tmp_path / "cache")
    assert hit == entry
    rep = _report(tmp_path, {"A1": "ok", "PLATFORM": str(hit)})
    assert _ready(monkeypatch, rep) == 0


def test_a_15_day_old_cache_entry_is_not_returned(tmp_path):
    src = tmp_path / "p.json"
    src.write_text("{}")
    root = tmp_path / "cache"
    now = time.time()
    capture_cache.put("k", [src], root=root, now=now - 15 * 86400)
    assert capture_cache.get("k", root=root, now=now) is None
    capture_cache.put("k2", [src], root=root, now=now - 13 * 86400)
    assert capture_cache.get("k2", root=root, now=now) is not None
    assert capture_cache.get("never-stored", root=root) is None


def test_capture_cache_cli_put_then_get(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("JULI_CAPTURE_DIR", str(tmp_path / "c"))
    src = tmp_path / "x.txt"
    src.write_text("x")
    assert capture_cache.main(["get", "Some Key"]) == 1
    assert capture_cache.main(["put", "Some Key", str(src)]) == 0
    capsys.readouterr()
    assert capture_cache.main(["get", "Some Key"]) == 0
    assert capsys.readouterr().out.strip().endswith("/some-key")


def test_brief_rules_prints_the_cache_hint_and_a_datajob_row(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(tmp_path / "nostate"))
    brief = tmp_path / "b.md"
    brief.write_text("Backfill the Shopee voucher fees with a one-off job.")
    brief_rules.main([str(brief), "--memory-dir", str(tmp_path / "none")])
    out = capsys.readouterr().out
    assert "capture_cache.py get <key>" in out
    assert "| DATAJOB |" in out and "dryrun_job.py" in out
    brief.write_text("Rename a button label on the settings page.")
    brief_rules.main([str(brief), "--memory-dir", str(tmp_path / "none")])
    assert "| DATAJOB |" not in capsys.readouterr().out


# ---- A11 --------------------------------------------------------------------------------


def _decisions(n_generic: int = 40) -> list[dict]:
    ds = [
        {"id": i, "text": f"keep the {'dashboard'} stays blue shows margin item{i}", "at": "t"}
        for i in range(1, n_generic + 1)
    ]
    ds.append({"id": 100, "text": "voucher reader keeps the per-line promo fields", "at": "t"})
    ds.append({"id": 101, "text": "tag deploy only by owner after green gate", "at": "t"})
    return ds


def test_an_unrelated_decision_with_two_generic_words_is_not_printed(tmp_path, monkeypatch, capsys):
    sd = tmp_path / "state"
    sd.mkdir()
    (sd / "STATE.json").write_text(json.dumps({"decisions": _decisions()}))
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(sd))
    brief = tmp_path / "b.md"
    # "keep", "stays", "shows" are in every filler decision: generic. The voucher words are not.
    brief.write_text(
        "Keep the margin that stays visible and shows; change the voucher reader promo mapping."
    )
    brief_rules.main([str(brief), "--memory-dir", str(tmp_path / "none"), "--json"])
    out = json.loads(capsys.readouterr().out)
    ids = [d["id"] for d in out["decisions"]]
    assert ids == [100]


def test_decisions_are_capped_at_top_n():
    ds = [{"id": i, "text": f"alpha{i} beta{i} filler", "at": "t"} for i in range(10)]
    brief = " ".join(f"alpha{i} beta{i}" for i in range(10))
    got = brief_rules.rank_decisions(brief_rules.words(brief), ds)
    assert len(got) == brief_rules.DECISION_MAX


# ---- verifier fixes -----------------------------------------------------------------------


def _table(header: str, *rows: str) -> str:
    sep = "|" + "---|" * (header.count("|") - 1)
    return "\n".join(["## Acceptance", header, sep, *rows, "", "## Tests", "x"]) + "\n"


def test_a_short_row_has_empty_evidence_and_is_refused(repo, tmp_path, monkeypatch, capsys):
    text = _table(
        "| id | requirement | source | verification | evidence |",
        "| A1 | r | s | v | ok |",
        "| A3 | short |",
    )
    rows = state.parse_acceptance(text)
    assert [(r["id"], r["evidence"]) for r in rows] == [("A1", "ok"), ("A3", "")]
    p = tmp_path / "r.md"
    p.write_text(text)
    assert _ready(monkeypatch, p) == 1
    assert "row A3: evidence cell is empty" in capsys.readouterr().err


def test_evidence_is_found_by_header_name_not_by_position():
    text = _table("| id | Evidence | requirement |", "| A1 | test_x passes | r |")
    assert state.parse_acceptance(text)[0]["evidence"] == "test_x passes"


def test_a_table_without_an_evidence_column_is_refused(repo, tmp_path, monkeypatch, capsys):
    text = _table("| id | requirement | result |", "| A1 | r | ok |")
    with pytest.raises(ValueError, match="evidence column"):
        state.parse_acceptance(text)
    p = tmp_path / "r.md"
    p.write_text(text)
    assert _ready(monkeypatch, p) == 1
    assert "evidence column" in capsys.readouterr().err


def test_escaped_pipes_and_pipes_inside_backticks_do_not_split_cells():
    text = _table(
        "| id | requirement | evidence |",
        "| A1 | a \\| b | test_a passes |",
        "| A2 | r | `x | y` shown |",
    )
    rows = state.parse_acceptance(text)
    assert rows[0]["evidence"] == "test_a passes" and rows[0]["cells"][1] == "a | b"
    assert rows[1]["evidence"] == "`x | y` shown"


def _pr_get(*, head_tree: str, merge_tree: str):
    """GitHub where the gate artifact exists only for the PR MERGE commit's tree."""

    def get(path: str):
        if path.endswith("/pulls/7"):
            return {"merge_commit_sha": "m" * 40, "head": {"sha": "h" * 40}}
        if path.endswith(f"/git/commits/{'m' * 40}"):
            return {"tree": {"sha": merge_tree}}
        if "/actions/artifacts?" in path:
            if path.split("fasttrack-gate-")[1].split("&")[0] != merge_tree:
                return {"artifacts": []}
            return _fake_get(valid=True)(path)
        return _fake_get(valid=True)(path)

    return get


@pytest.mark.parametrize(
    ("kind", "words"),
    [("fast", "fast check green (fasttrack-pr.yml)"), ("full", "gate VALID")],
)
def test_the_ready_line_names_the_gate_that_was_checked(
    repo, tmp_path, monkeypatch, capsys, kind, words
):
    """GAP-ready-says-gate-valid: VALID only when a full gate was found; a fast pass says so."""
    sha = _git(repo, "rev-parse", "HEAD")
    monkeypatch.setattr(state, "ready_gate_check", lambda *a, **k: (None, sha, kind))
    rep = _report(tmp_path, {"A1": "test_x passes"})
    assert state.main(["ready", "s1", "--report", str(rep), "--sha", sha, "--batch", "main"]) == 0
    out = capsys.readouterr().out
    assert words in out
    assert ("VALID" in out) == (kind == "full")


def test_ready_pr_resolves_the_merge_commit_tree_and_a_head_sha_is_refused(
    repo, tmp_path, monkeypatch, capsys
):
    head = _git(repo, "rev-parse", "HEAD")
    head_tree = _git(repo, "rev-parse", "HEAD^{tree}")
    monkeypatch.setattr(state, "github_get", _pr_get(head_tree=head_tree, merge_tree="9" * 40))
    rep = _report(tmp_path, {"A1": "ok"})
    base = ["ready", "s1", "--report", str(rep), "--batch", "main"]
    assert state.main([*base, "--sha", head]) == 1
    err = capsys.readouterr().err
    assert "use --pr" in err and "merge commit" in err
    assert state.main([*base, "--pr", "7"]) == 0
    assert capsys.readouterr().out.startswith("ready: main/s1 pr #7")
    assert _slices()["main/s1"]["pr"] == 7


def test_ready_needs_exactly_one_of_sha_and_pr(repo, tmp_path, capsys):
    rep = _report(tmp_path, {"A1": "ok"})
    with pytest.raises(SystemExit):
        state.main(["ready", "s1", "--report", str(rep)])
    with pytest.raises(SystemExit):
        state.main(["ready", "s1", "--report", str(rep), "--sha", "a" * 40, "--pr", "7"])


def test_a_pr_without_a_merge_commit_yet_is_refused(repo, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(state, "github_get", lambda path: {"merge_commit_sha": None})
    rep = _report(tmp_path, {"A1": "ok"})
    assert state.main(["ready", "s1", "--report", str(rep), "--batch", "main", "--pr", "7"]) == 1
    assert "no merge_commit_sha" in capsys.readouterr().err


def test_a_platform_path_with_no_slice_commits_is_refused(repo, tmp_path, monkeypatch, capsys):
    _git(repo, "checkout", "-q", "main")  # the slice branch == the batch: nothing to compare to
    cap = _capture(tmp_path, T0 - 3600)
    rep = _report(tmp_path, {"A1": "ok", "PLATFORM": str(cap)})
    assert _ready(monkeypatch, rep) == 1
    assert "no slice commits to compare against" in capsys.readouterr().err
