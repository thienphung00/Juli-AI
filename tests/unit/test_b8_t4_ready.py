"""B8 A15: `state.py ready` for a track already merged into its batch, and a prefixed slice name."""

from __future__ import annotations

import importlib.util
import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("b8_state", REPO / "fasttrack" / "state.py")
assert _spec and _spec.loader
state = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(state)

DEPLOY = state.DEPLOY_BRANCH
BATCH = "fasttrack/batch-x"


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


@pytest.fixture()
def merged_track(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q", "-b", DEPLOY)
    _commit(r, "base", 1_700_001_000)
    _git(r, "checkout", "-q", "-b", BATCH)
    _git(r, "checkout", "-q", "-b", "fasttrack/b-track")
    _commit(r, "t1", 1_700_002_000)
    _commit(r, "t2", 1_700_003_000)
    _git(r, "checkout", "-q", BATCH)
    _git(r, "merge", "-q", "--no-ff", "-m", "merge track", "fasttrack/b-track", when=1_700_004_000)
    monkeypatch.chdir(r)
    return "fasttrack/b-track"


def test_a_track_merged_into_the_batch_still_has_its_first_commit_time(merged_track: str) -> None:
    # merge-base(track, batch) is the track tip: no commits there. The batch base still finds them.
    assert state.first_slice_commit_time(merged_track, BATCH) == 1_700_002_000


def test_an_unmerged_track_keeps_the_batch_merge_base(merged_track: str, tmp_path: Path) -> None:
    r = tmp_path / "r"
    _git(r, "checkout", "-q", BATCH)
    _git(r, "checkout", "-q", "-b", "fasttrack/b-open")
    _commit(r, "o1", 1_700_005_000)
    assert state.first_slice_commit_time("fasttrack/b-open", BATCH) == 1_700_005_000


def test_without_any_base_there_is_no_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    r = tmp_path / "r2"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    _commit(r, "a", 1_700_000_001)
    monkeypatch.chdir(r)
    assert state.first_slice_commit_time("main", BATCH) is None


@pytest.mark.parametrize(
    ("slice_id", "batch", "want"),
    [
        ("8-A", "fasttrack/batch-8", "8-A"),
        ("fasttrack/batch-8/8-A", "fasttrack/batch-8", "8-A"),
        ("fasttrack/batch-8/8-A", None, "fasttrack/batch-8/8-A"),
        ("7-A", None, "7-A"),
    ],
)
def test_normalise_slice(slice_id: str, batch: str | None, want: str) -> None:
    assert state.normalise_slice(slice_id, batch) == want


def test_prefix_names_the_batch() -> None:
    assert state.slice_prefix_batch("fasttrack/batch-8/8-A") == "fasttrack/batch-8"
    assert state.slice_prefix_batch("8-A") is None
    # the two steps together give <batch>/<slice> once
    sl = "fasttrack/batch-8/8-A"
    b = state.slice_prefix_batch(sl)
    assert f"{b}/{state.normalise_slice(sl, b)}" == "fasttrack/batch-8/8-A"
