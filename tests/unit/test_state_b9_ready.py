"""B9 t4: `state.py ready` fixes: batch prefix match, origin batch ref, evidence path tokens,
track-branch default. Synthetic repos only."""

from __future__ import annotations

import importlib.util
import os
import subprocess
from pathlib import Path
from typing import NoReturn

import pytest

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("b9_state", REPO / "fasttrack" / "state.py")
assert _spec and _spec.loader
state = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(state)

DEPLOY = state.DEPLOY_BRANCH
BATCH = "fasttrack/batch-9"


def _git(cwd: Path, *args: str, when: int | None = None) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}  # fmt: skip
    if when:
        env["GIT_COMMITTER_DATE"] = env["GIT_AUTHOR_DATE"] = f"@{when} +0000"
    out = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


def _commit(r: Path, name: str, when: int) -> None:
    (r / name).write_text(name)
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", name, when=when)


# ---- P1: a prefix naming another batch is refused -------------------------------------------


def test_a_prefix_that_names_another_batch_is_refused() -> None:
    with pytest.raises(ValueError) as excinfo:
        state.normalise_slice("fasttrack/batch-8/t4-x", BATCH)
    assert "fasttrack/batch-8" in str(excinfo.value) and "fasttrack/batch-9" in str(excinfo.value)


def test_a_matching_or_absent_prefix_still_normalises() -> None:
    assert state.normalise_slice("fasttrack/batch-9/t4-x", BATCH) == "t4-x"
    assert state.normalise_slice("t4-x", BATCH) == "t4-x"
    assert state.normalise_slice("fasttrack/batch-8/t4-x", None) == "fasttrack/batch-8/t4-x"


def test_ready_refuses_a_mismatched_prefix_with_one_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = tmp_path / "r.md"
    report.write_text(
        "## Acceptance\n| id | requirement | evidence |\n|---|---|---|\n| P1 | x | y |\n"
    )
    args = state.argparse.Namespace(
        cmd="ready", slice="fasttrack/batch-8/t4-x", batch=BATCH, report=report, branch=None
    )
    assert state.slice_command(args) == 1
    err = capsys.readouterr().err
    assert err.startswith("REFUSED ready fasttrack/batch-8/t4-x:") and "names batch" in err


# ---- P2: origin/<batch> beats a stale local batch ref ---------------------------------------


def test_origin_batch_ref_is_preferred_over_a_stale_local_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q", "-b", DEPLOY)
    _commit(r, "base", 1_700_001_000)
    _git(r, "checkout", "-q", "-b", BATCH)
    stale = _git(r, "rev-parse", "HEAD")
    _commit(r, "batch-1", 1_700_002_000)
    _commit(r, "batch-2", 1_700_003_000)
    # origin/<batch> is at the tip; the LOCAL batch ref goes back to the old base
    _git(r, "update-ref", f"refs/remotes/origin/{BATCH}", "HEAD")
    _git(r, "checkout", "-q", "-b", "fasttrack/b9-t")
    _commit(r, "t1", 1_700_004_000)
    _git(r, "update-ref", f"refs/heads/{BATCH}", stale)
    monkeypatch.chdir(r)
    # a stale local ref would date the first commit at batch-1 (1_700_002_000)
    assert state.first_slice_commit_time("fasttrack/b9-t", BATCH) == 1_700_004_000


# ---- P3: evidence path tokens ---------------------------------------------------------------


@pytest.mark.parametrize(
    "evidence",
    ["/", "n/a", "N/A.", "n/a: no page", "see / and n/a", "`/`", "waived, n/a"],
)
def test_lone_slash_and_na_are_not_paths(evidence: str) -> None:
    assert state._paths_in(evidence) == []


def test_real_paths_are_still_found() -> None:
    got = [str(p) for p in state._paths_in("probe /tmp/x/probe.json, then fasttrack/a.txt and ~/y")]
    assert got[0] == "/tmp/x/probe.json" and got[1] == "fasttrack/a.txt"
    assert got[2].endswith("/y") and len(got) == 3


def test_a_root_directory_is_never_walked(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(self: Path, pattern: str) -> NoReturn:
        raise AssertionError("rglob on the filesystem root")

    monkeypatch.setattr(Path, "rglob", boom)
    assert state.newest_mtime(Path("/")) == Path("/").stat().st_mtime


def test_platform_row_with_a_slash_token_asks_for_a_path_not_a_walk() -> None:
    rows = [{"id": "PLATFORM", "requirement": "r", "evidence": "/"}]
    out = state.evidence_problems(rows, "HEAD", BATCH, for_ready=True)
    assert len(out) == 1 and "evidence must be a capture/probe path" in out[0]


# ---- P3: the default branch is the track branch ---------------------------------------------


def test_default_branch_is_the_track_branch_when_it_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q", "-b", BATCH)
    _commit(r, "a", 1_700_001_000)
    _git(r, "branch", "fasttrack/b9-t4-pipeline")
    monkeypatch.chdir(r)
    assert state.default_track_branch("t4-pipeline", BATCH) == "fasttrack/b9-t4-pipeline"
    assert state.default_track_branch("t9-none", BATCH) == "HEAD"
    assert state.default_track_branch("t4-pipeline", None) == "HEAD"


def test_platform_evidence_is_compared_with_the_tracks_first_commit_not_the_merged_batchs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q", "-b", DEPLOY)
    _commit(r, "base", 1_700_001_000)
    _git(r, "checkout", "-q", "-b", BATCH)
    _git(r, "checkout", "-q", "-b", "fasttrack/b9-t4-pipeline")
    _commit(r, "t1", 1_700_002_000)
    _git(r, "checkout", "-q", BATCH)
    _commit(r, "other", 1_700_001_500)
    _git(r, "merge", "-q", "--no-ff", "-m", "merge", "fasttrack/b9-t4-pipeline", when=1_700_005_000)
    monkeypatch.chdir(r)  # HEAD is the merged batch
    track = state.default_track_branch("t4-pipeline", BATCH)
    assert track == "fasttrack/b9-t4-pipeline"
    assert state.first_slice_commit_time(track, BATCH) == 1_700_002_000
    # evidence written before the track's first commit passes; after it fails
    probe = tmp_path / "probe.txt"
    probe.write_text("p")
    os.utime(probe, (1_700_001_800, 1_700_001_800))
    rows = [{"id": "PLATFORM", "requirement": "r", "evidence": str(probe)}]
    assert state.evidence_problems(rows, track, BATCH, for_ready=True) == []
    os.utime(probe, (1_700_003_000, 1_700_003_000))
    assert len(state.evidence_problems(rows, track, BATCH, for_ready=True)) == 1


def test_a_slice_already_carrying_the_batch_prefix_finds_the_track_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q", "-b", BATCH)
    _commit(r, "a", 1_700_001_000)
    _git(r, "branch", "fasttrack/b9-t4-pipeline")
    monkeypatch.chdir(r)
    assert state.default_track_branch("b9-t4-pipeline", BATCH) == "fasttrack/b9-t4-pipeline"
    assert state.default_track_branch("b9-nothing", BATCH) == "HEAD"


# ---- b10: a merged slice is dated by its own commits (B9-ready-merged-slice-first-commit) ----


def _merged_batch_repo(r: Path) -> None:
    """deploy base -> batch gets another slice's commit -> slice cut AFTER it -> slice merged."""
    r.mkdir()
    _git(r, "init", "-q", "-b", DEPLOY)
    _commit(r, "base", 1_700_001_000)
    _git(r, "checkout", "-q", "-b", BATCH)
    _commit(r, "other-slice", 1_700_002_000)
    _git(r, "checkout", "-q", "-b", "fasttrack/b9-t1g4")
    _commit(r, "g4-1", 1_700_004_000)
    _commit(r, "g4-2", 1_700_005_000)
    _git(r, "checkout", "-q", BATCH)
    _commit(r, "after", 1_700_004_500)
    _git(r, "merge", "-q", "--no-ff", "-m", "merge g4", "fasttrack/b9-t1g4", when=1_700_006_000)


def test_a_merged_slice_is_dated_by_its_own_first_commit_not_the_batchs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = tmp_path / "r"
    _merged_batch_repo(r)
    monkeypatch.chdir(r)
    # the deploy merge-base dates it at other-slice (1_700_002_000), too early
    assert state.first_slice_commit_time("fasttrack/b9-t1g4", BATCH) == 1_700_004_000


def test_a_slice_still_has_commits_after_the_batch_reached_the_deploy_tip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """t1g4 after PR 2430: the batch is in the deploy tip, so the deploy merge-base is the slice tip
    and the old code said "no slice commits to compare against"."""
    r = tmp_path / "r"
    _merged_batch_repo(r)
    _git(r, "checkout", "-q", DEPLOY)
    _git(r, "merge", "-q", "--no-ff", "-m", "batch PR", BATCH, when=1_700_007_000)
    monkeypatch.chdir(r)
    assert state.first_slice_commit_time("fasttrack/b9-t1g4", BATCH) == 1_700_004_000


def test_a_fast_forwarded_slice_falls_back_without_a_wrong_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q", "-b", DEPLOY)
    _commit(r, "base", 1_700_001_000)
    _git(r, "checkout", "-q", "-b", BATCH)
    _git(r, "checkout", "-q", "-b", "fasttrack/b9-ff")
    _commit(r, "ff-1", 1_700_003_000)
    _git(r, "checkout", "-q", BATCH)
    _git(r, "merge", "-q", "--ff-only", "fasttrack/b9-ff")
    _git(r, "checkout", "-q", "-b", "fasttrack/b9-z")
    _commit(r, "z", 1_700_004_000)
    _git(r, "checkout", "-q", BATCH)
    _git(r, "merge", "-q", "--no-ff", "-m", "merge z", "fasttrack/b9-z", when=1_700_005_000)
    monkeypatch.chdir(r)
    assert state.first_slice_commit_time("fasttrack/b9-ff", BATCH) == 1_700_003_000
