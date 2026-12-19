"""Workspace-tools W2, track ws-state: the printed words match what the ledger tools checked.

tag-record keeps one entry per tag, `check` exits 1 on every BLOCKED path, a batch note never
changes the owner, a spec item needs `verified` before `done`, merged batches show no stale
BLOCKED, spec-check reads the Gap table's Item column, and a #2456 path maps to a component.
Every test uses JULI_FASTTRACK_STATE_DIR=tmp_path; the real ledger is never read.
"""

from __future__ import annotations

import datetime as dt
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


state = _load("w2_ws_state", REPO / "fasttrack" / "state.py")
components = _load("w2_ws_components", REPO / "fasttrack" / "components.py")
capture_cache = _load("w2_ws_capture_cache", REPO / "fasttrack" / "bin" / "capture_cache.py")

BATCH = "fasttrack/batch-x"
SHA_A = "a" * 40
SHA_B = "b" * 40
COMPONENTS_TOML = """
[component.alpha]
paths = ["a/**"]
[component.beta]
paths = ["b/**"]
"""


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    """main holds a/x.py; the batch branch adds b/y.py. A two-component map lives in the repo."""
    r = tmp_path / "r"
    (r / "fasttrack").mkdir(parents=True)
    (r / "a").mkdir()
    (r / "b").mkdir()
    (r / "fasttrack" / "components.toml").write_text(COMPONENTS_TOML)
    (r / "a" / "x.py").write_text("x = 1\n")
    _git(r, "init", "-q", "-b", "main")
    _git(r, "config", "user.email", "t@example.com")
    _git(r, "config", "user.name", "t")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "base")
    _git(r, "checkout", "-qb", BATCH)
    (r / "b" / "y.py").write_text("y = 1\n")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "touch beta")
    monkeypatch.chdir(r)
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("JULI_WORK_DIR", str(tmp_path / "work"))
    return r


def _state() -> dict:
    return json.loads((state.state_dir() / "STATE.json").read_text())


def _set_tip(repo: Path) -> None:
    with state.locked_state() as st:
        st["deploy_branch"]["tip"] = _git(repo, "rev-parse", "main")


def _check(*extra: str) -> int:
    return state.main(["check", "--batch", BATCH, "--branch", BATCH, "--no-refresh", *extra])


# ---- GAP-tag-record-duplicate ------------------------------------------------------------


def test_tag_record_same_sha_is_a_noop_and_one_entry_is_seen_by_every_reader(
    repo, capsys, monkeypatch
):
    assert state.main(["tag-record", "t1", SHA_A, "--session", "s"]) == 0
    first = _state()["tags"][0]
    capsys.readouterr()
    assert state.main(["tag-record", "t1", SHA_A, "--session", "other"]) == 0
    assert "already recorded" in capsys.readouterr().out
    st = _state()
    assert st["tags"] == [first]  # nothing changed, not even the session or the time
    # every reader of the tag list sees the one entry
    assert state._tag_index(st, "t1") == 0
    st["tags"][0].update(conclusion="success", live_job="absent")
    problems, notes = state.live_gate(st, fetch=lambda run_id: {})
    assert problems == [] and sum("t1" in n for n in notes) == 1
    monkeypatch.setattr(state, "mark_screen_due", lambda *a, **k: None)
    state.record_live_result(st, "t1", new=0, pre=0, metrics=3, run_id=1)
    assert [t["tag"] for t in st["tags"]] == ["t1"] and st["tags"][0]["live"]["new"] == 0


def test_tag_record_of_another_sha_for_a_recorded_tag_is_refused(repo, capsys):
    assert state.main(["tag-record", "t1", SHA_A, "--session", "s"]) == 0
    capsys.readouterr()
    assert state.main(["tag-record", "t1", SHA_B, "--session", "s"]) == 1
    err = capsys.readouterr().err
    assert "REFUSED" in err and "already recorded" in err
    assert [(t["tag"], t["sha"]) for t in _state()["tags"]] == [("t1", SHA_A)]


# ---- GAP-check-prod-note-run-conclusion --------------------------------------------------


def _tag_state(**tag) -> dict:
    st = state.empty_state()
    st["deploy_branch"]["tip"] = "c" * 40
    st["tags"] = [{"tag": "t1", "sha": SHA_A, "session": "s", "at": "x", **tag}]
    return st


def test_prod_note_reads_the_deploy_job_not_the_run_conclusion():
    st = _tag_state(conclusion="failure", deploy_conclusion="success")
    block, adv = state.blockers(st, "s", None)
    text = "\n".join(adv)
    assert "deploy OK" in text and "live check failed/waived" in text
    assert "prod is NOT" not in text


def test_prod_note_still_says_not_at_when_the_deploy_itself_failed():
    st = _tag_state(conclusion="failure", deploy_conclusion="failure")
    _, adv = state.blockers(st, "s", None)
    assert len([a for a in adv if "prod is NOT at aaaaaaaa" in a]) == 1
    st = _tag_state(conclusion="failure")  # no deploy_conclusion recorded: the run decides
    assert len([a for a in state.blockers(st, "s", None)[1] if "prod is NOT at" in a]) == 1


# ---- GAP-check-blocked-exit-0 ------------------------------------------------------------


def test_check_exits_1_on_a_component_label_blocker(repo, capsys):
    _set_tip(repo)
    assert state.main(["batch", BATCH, "--session", "s", "--component", "alpha"]) == 0
    capsys.readouterr()
    assert _check() == 1
    out = capsys.readouterr().out
    assert "is component beta, not in this batch's components (alpha)" in out
    assert "check: BLOCKED" in out


def test_check_exits_1_on_a_stale_item_blocker(repo, capsys):
    _set_tip(repo)
    state.main(["batch", BATCH, "--session", "s"])
    state.main(["item", "add", BATCH, "I1", "--track", "t1", "--text", "x"])
    state.main(["item", "set", "I1", "--status", "doing"])
    old = dt.datetime.now(dt.UTC) - dt.timedelta(hours=100)
    with state.locked_state() as st:
        st["items"][0]["updated_at"] = old.strftime("%Y-%m-%dT%H:%M:%SZ")
    capsys.readouterr()
    assert _check() == 1
    out = capsys.readouterr().out
    assert "STALE" in out and "check: BLOCKED" in out


def test_check_exits_1_on_a_hold_a_deploy_tag_with_no_result(repo, capsys):
    _set_tip(repo)
    state.main(["tag-record", "t1", SHA_A, "--session", "s"])
    capsys.readouterr()
    assert _check() == 1
    out = capsys.readouterr().out
    assert "has no result yet" in out and "check: BLOCKED" in out


def test_a_chained_check_and_push_stops_on_blocked(repo, tmp_path):
    """The shell chain `check && push` is the failing case of GAP-check-blocked-exit-0."""
    _set_tip(repo)
    state.main(["tag-record", "t1", SHA_A, "--session", "s"])
    env = {**os.environ, "JULI_FASTTRACK_STATE_DIR": str(tmp_path / "state")}
    cmd = (
        f'"{sys.executable}" "{REPO / "fasttrack" / "state.py"}" check --batch {BATCH} '
        f"--branch {BATCH} --no-refresh && echo PUSHED"
    )
    out = subprocess.run(["bash", "-c", cmd], cwd=repo, env=env, capture_output=True, text=True)
    assert "check: BLOCKED" in out.stdout
    assert "PUSHED" not in out.stdout and out.returncode == 1


def test_batch_component_adds_and_component_set_replaces(repo, capsys):
    assert state.main(["batch", BATCH, "--session", "s", "--component", "alpha"]) == 0
    assert state.main(["batch", BATCH, "--component", "beta,alpha"]) == 0
    assert _state()["batches"][BATCH]["components"] == ["alpha", "beta"]  # appended, no dupes
    assert "['alpha', 'beta']" in capsys.readouterr().out
    assert state.main(["batch", BATCH, "--component-set", "beta"]) == 0
    assert _state()["batches"][BATCH]["components"] == ["beta"]
    assert "replaced ['alpha', 'beta'] with ['beta']" in capsys.readouterr().out
    assert state.main(["batch", BATCH, "--component", "nope"]) == 1
    assert state.main(["batch", BATCH, "--component", "alpha", "--component-set", "beta"]) == 1
    assert _state()["batches"][BATCH]["components"] == ["beta"]


# ---- GAP-batch-note-sets-owner -----------------------------------------------------------


def test_a_note_or_status_call_keeps_the_owner(repo, capsys):
    assert state.main(["batch", BATCH, "--session", "owner-1"]) == 0
    capsys.readouterr()
    assert state.main(["batch", BATCH, "--session", "visitor", "--note", "hello"]) == 0
    assert "stays with owner-1" in capsys.readouterr().out
    b = _state()["batches"][BATCH]
    assert b["session"] == "owner-1" and [n["text"] for n in b["notes"]] == ["hello"]
    assert state.main(["batch", BATCH, "--note", "no session at all"]) == 0  # --session optional
    assert _state()["batches"][BATCH]["session"] == "owner-1"
    assert state.main(["batch", BATCH, "--session", "owner-1", "--status", "ready"]) == 0
    assert _state()["batches"][BATCH]["session"] == "owner-1"


def test_the_owner_changes_only_on_owner_or_take_over_and_can_be_cleared(repo):
    state.main(["batch", BATCH, "--session", "owner-1"])
    assert state.main(["batch", BATCH, "--owner", "owner-2"]) == 0
    assert _state()["batches"][BATCH]["session"] == "owner-2"
    assert state.main(["batch", BATCH, "--session", "owner-3", "--take-over"]) == 0
    assert _state()["batches"][BATCH]["session"] == "owner-3"
    assert state.main(["batch", BATCH, "--owner", ""]) == 0
    assert _state()["batches"][BATCH]["session"] == ""
    assert state.main(["batch", BATCH, "--session", "first"]) == 0  # no owner: --session claims it
    assert _state()["batches"][BATCH]["session"] == "first"
    assert state.main(["batch", BATCH, "--take-over"]) == 1  # needs a session to take over with


# ---- WS-gap-done-needs-verified ----------------------------------------------------------

SPEC = "G-0101-sample@v2"


def test_done_is_refused_for_an_unverified_spec_item_and_allowed_after_verified(
    repo, tmp_path, capsys
):
    state.main(["item", "add", BATCH, "S1", "--track", "t1", "--text", "x", "--spec", SPEC])
    state.main(["item", "add", BATCH, "P1", "--track", "t1", "--text", "plain"])
    capsys.readouterr()
    assert state.main(["item", "set", "S1", "--status", "done"]) == 1
    err = capsys.readouterr().err
    assert "needs verified before done" in err
    state.main(["item", "set", "S1", "--status", "review"])
    assert state.main(["item", "set", "S1", "--status", "done"]) == 1
    report = tmp_path / "review.md"
    report.write_text("x\n")
    assert state.main(["item", "set", "S1", "--status", "verified", "--report", str(report)]) == 0
    assert state.main(["item", "set", "S1", "--status", "done"]) == 0
    assert state.main(["item", "set", "P1", "--status", "done"]) == 0  # no spec: as before


# ---- WS-gap-stale-merged-batches ---------------------------------------------------------


def test_a_merged_batch_has_no_stale_blocker_and_an_active_one_still_has(repo):
    old = (dt.datetime.now(dt.UTC) - dt.timedelta(hours=100)).strftime("%Y-%m-%dT%H:%M:%SZ")
    st = state.empty_state()
    st["items"] = [
        {"id": "D1", "batch": "m", "status": "doing", "updated_at": old},
        {"id": "D2", "batch": "a", "status": "doing", "updated_at": old},
        {"id": "D3", "batch": "u", "status": "doing", "updated_at": old},
    ]
    st["batches"] = {"m": {"status": "merged"}, "a": {"status": "building"}}
    assert state.stale_blockers(st, "m") == []
    assert state.stale_blockers(st, "a") != []
    assert state.stale_blockers(st, "u") != []  # an unregistered batch is still checked
    st["batches"]["m"]["status"] = "abandoned"
    assert state.stale_blockers(st, "m") == []
    assert set(state.INACTIVE_BATCH) | set(state.ACTIVE_BATCH) == set(state.BATCH_STATUSES)


def test_ready_names_needs_verified_for_an_unverified_spec_item(repo, tmp_path, capsys):
    state.main(["item", "add", BATCH, "S1", "--track", "t1", "--text", "x", "--spec", SPEC])
    state.main(["item", "set", "S1", "--status", "review"])
    rep = tmp_path / "report.md"
    rep.write_text("## Acceptance\n| id | requirement | source | verification | evidence |\n")
    sha = _git(repo, "rev-parse", "HEAD")
    capsys.readouterr()
    rc = state.main(["ready", "t1", "--report", str(rep), "--sha", sha, "--batch", BATCH])
    assert rc == 1
    assert "S1 (review, needs verified)" in capsys.readouterr().err


# ---- WS-gap-spec-check-gap-table ---------------------------------------------------------

GAP_SPEC = """# Spec

## 10. Acceptance table
| # | Check |
|---|---|
| E1 | a |

## 11. Items and orchestration order
### 11.1 Items
| Item | What |
|---|---|
| X-A1 | first |

### 11.4 After the split
| Gap | What | Under the new design | Item | Wave |
|---|---|---|---|---|
| 1, 2 | cost | still needed | **ETL-G1** registry fix | W4 |
| 3 | ads | covered | — | — |
| 4 | status | superseded | `ETL-B9` | W4 |
| 5 | dup | again | X-A1 | W1 |

### 11.3 Waves
| Wave | Runs in parallel |
|---|---|
| W1 | X-A1, X-A9 |

## 12. Rollout
| Item | What |
|---|---|
| R9 | not read |
"""


def test_spec_check_reads_ids_from_an_item_column_of_the_gap_table():
    rows, skipped = state.parse_spec_rows(GAP_SPEC)
    assert rows == ["E1", "X-A1", "ETL-G1", "ETL-B9"]
    assert skipped == ["Wave"]  # the Wave table lists no row ids


# ---- GAP-components-tiktok-ads-paths -----------------------------------------------------

# paths #2456 (the R0 TikTok ads merge) changed that sat outside every component
TIKTOK_ADS_PATHS = [
    "backend/src/juli_backend/api/routes/tiktok_ads.py",
    "backend/src/juli_backend/workers/tasks/tiktok_ads_daily.py",
    "backend/src/juli_backend/services/ingest/tiktok_ads.py",
    "backend/src/juli_backend/repositories/tiktok_business.py",
    "backend/src/juli_backend/integrations/tiktok/business/client.py",
    "backend/src/juli_backend/services/tiktok/business_advertiser_oauth.py",
    "docs/adr/125-tiktok-ads-business-api-daily.md",
    "docs/integrations/tiktok_api/business-api-ads.md",
    "tests/integration/test_r0_tiktok_ads_daily_db.py",
    "tests/unit/test_r0_tiktok_ads_daily.py",
    "tests/unit/test_r0_tiktok_business_client.py",
    "tests/unit/test_tiktok_business_oauth_start.py",
]


def test_the_2456_tiktok_ads_paths_map_to_a_component():
    comps = components.load_components(REPO)
    tracked = frozenset(_git(REPO, "ls-files").splitlines())
    explicit = components.load_test_assignments(REPO)
    unmapped = []
    for path in TIKTOK_ADS_PATHS:
        if path not in tracked:
            continue  # renamed or deleted since: the repo-wide map test covers what remains
        c = components.component_of(path, comps)
        if c is None and path.startswith("tests/"):
            c, _how = components.assign_test(path, comps, REPO, tracked, explicit)
        if c is None:
            unmapped.append(path)
    assert unmapped == []
    assert sum(p in tracked for p in TIKTOK_ADS_PATHS) >= 8  # the list did not rot to nothing
    assert components.component_of(TIKTOK_ADS_PATHS[0], comps) == "tiktok"
    assert components.component_of(TIKTOK_ADS_PATHS[1], comps) == "tiktok"


# ---- WS-gap-capture-expired-shadow -------------------------------------------------------


def _stamp(root: Path, key: str, captured_at: float) -> Path:
    entry = root / capture_cache.slug(key)
    entry.mkdir(parents=True)
    (entry / capture_cache.META).write_text(json.dumps({"key": key, "captured_at": captured_at}))
    return entry


def test_an_expired_new_entry_falls_through_to_a_fresh_legacy_entry(tmp_path, monkeypatch):
    new, legacy = tmp_path / "new", tmp_path / "legacy"
    monkeypatch.delenv("JULI_CAPTURE_DIR", raising=False)
    monkeypatch.setenv("JULI_WORK_DIR", str(tmp_path / "w"))
    monkeypatch.setattr(capture_cache, "cache_root", lambda: new)
    monkeypatch.setattr(capture_cache.paths, "LEGACY_CAPTURES_DIR", legacy)
    now = 2_000_000_000.0
    _stamp(new, "page", now - 30 * 86400)  # expired
    fresh = _stamp(legacy, "page", now - 1 * 86400)
    assert capture_cache.get("page", now=now) == fresh
    # a fresh new entry still wins; two expired entries are still a miss
    new_fresh = _stamp(new, "other", now - 86400)
    _stamp(legacy, "other", now - 2 * 86400)
    assert capture_cache.get("other", now=now) == new_fresh
    _stamp(new, "old", now - 40 * 86400)
    _stamp(legacy, "old", now - 50 * 86400)
    assert capture_cache.get("old", now=now) is None


def test_capture_dir_env_is_tilde_expanded(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("JULI_CAPTURE_DIR", "~/caps")
    assert capture_cache.cache_root() == tmp_path / "caps"
