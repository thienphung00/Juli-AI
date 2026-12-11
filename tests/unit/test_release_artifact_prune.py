"""B10 (TD-05): a deploy leaves at most live + previous release artifacts on the VPS.

``infra/scripts/lib/prune-artifacts.sh`` prunes the tarballs fasttrack-deploy.yml copies to
``~/fasttrack-artifacts`` and deploy-demo-release.sh's unpack cache, which both grew one entry per
deploy and were never removed (2.7 GB + 5.6 GB on 2026-12-11). Run for real against a temp tree.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
LIB = REPO_ROOT / "infra/scripts/lib/prune-artifacts.sh"
DEPLOY = REPO_ROOT / "infra/scripts/deploy.sh"
DEMO_DEPLOY = REPO_ROOT / "infra/scripts/deploy-demo-release.sh"

# newest first; the live demo release is the OLDEST so "newest 2" alone would delete it
SHORTS = ["aaaaaaa", "bbbbbbb", "ccccccc", "ddddddd"]
LIVE = "ddddddd"


@pytest.fixture
def vps(tmp_path: Path) -> dict[str, Path]:
    releases = tmp_path / "releases"
    tarballs = tmp_path / "fasttrack-artifacts"
    cache = tmp_path / "cache"
    for d in (releases, tarballs, cache):
        d.mkdir()
    (releases / f"{LIVE}ef").mkdir()
    (releases / "demo-current").symlink_to(releases / f"{LIVE}ef")
    for age, short in enumerate(SHORTS):  # age 0 = newest
        stamp = 2_000_000_000 - age * 3600
        for app in ("demo", "landing"):
            f = tarballs / f"juli-{app}-{short}.tar.gz"
            f.write_text("x")
            os.utime(f, (stamp, stamp))
        c = cache / short
        c.mkdir()
        os.utime(c, (stamp, stamp))
    (tarballs / "backup-database.sh").write_text("#!/bin/sh\n")
    (tarballs / "juli-demo-notes.tar.gz").write_text("hand-placed")
    return {"releases": releases, "tarballs": tarballs, "cache": cache}


def _prune(vps: dict[str, Path], keep: str = "2", sha: str = "") -> str:
    cmd = f'source "{LIB}"; prune_release_artifacts "$1" "$2" "$3" "$4" "$5"'
    out = subprocess.run(
        [
            "bash",
            "-c",
            cmd,
            "prune",
            str(vps["releases"]),
            keep,
            str(vps["tarballs"]),
            str(vps["cache"]),
            sha,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout


def _names(d: Path) -> set[str]:
    return {p.name for p in d.iterdir()}


def test_keeps_the_newest_two_per_app_plus_the_live_release(vps: dict[str, Path]) -> None:
    out = _prune(vps)
    assert _names(vps["tarballs"]) == {
        "backup-database.sh",
        "juli-demo-notes.tar.gz",
        *(
            f"juli-{app}-{s}.tar.gz"
            for app in ("demo", "landing")
            for s in ("aaaaaaa", "bbbbbbb", LIVE)
        ),
    }
    assert _names(vps["cache"]) == {"aaaaaaa", "bbbbbbb", LIVE}
    assert out.count("REMOVE:") == 3  # ccccccc: demo + landing tarballs + cache dir


def test_the_sha_being_deployed_is_protected(vps: dict[str, Path]) -> None:
    _prune(vps, keep="1", sha="ccccccc" + "0" * 33)
    assert _names(vps["cache"]) == {"aaaaaaa", "ccccccc", LIVE}


def test_a_bad_keep_deletes_nothing(vps: dict[str, Path]) -> None:
    before = _names(vps["tarballs"]) | _names(vps["cache"])
    for keep in ("0", "", "two"):
        assert "SKIP" in _prune(vps, keep=keep)
    assert _names(vps["tarballs"]) | _names(vps["cache"]) == before


def test_missing_folders_are_fine(tmp_path: Path) -> None:
    gone = {"releases": tmp_path / "r", "tarballs": tmp_path / "t", "cache": tmp_path / "c"}
    assert _prune(gone) == ""


def test_deploy_prunes_artifacts_and_keeps_two_releases() -> None:
    deploy = DEPLOY.read_text(encoding="utf-8")
    assert 'source "${CANONICAL_ROOT}/infra/scripts/lib/prune-artifacts.sh"' in deploy
    assert 'KEEP_RELEASES="${KEEP_RELEASES:-2}"' in deploy
    assert deploy.index("prune_release_artifacts ") > deploy.index("prune_release_worktrees ")
    assert 'KEEP_DEMO_RELEASES="${KEEP_DEMO_RELEASES:-2}"' in DEMO_DEPLOY.read_text(
        encoding="utf-8"
    )


def test_disk_used_pct_prints_digits() -> None:
    out = subprocess.run(
        ["bash", "-c", f'source "{LIB}"; disk_used_pct /'],
        capture_output=True,
        text=True,
        check=True,
    )
    assert out.stdout.strip().isdigit()
