"""W50b B2: tag-deploy.sh --auto --batch B (every refusal + the happy path), and the
unchanged plain dry run. A temp repo with a bare origin, the real state.py in a temp state dir
and a stubbed gate_status.py."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
BATCH = "fasttrack/batch-test-b"


def run(cwd: Path, *args: str, env=None, check=True) -> subprocess.CompletedProcess:
    return subprocess.run(list(args), cwd=cwd, env=env, check=check, capture_output=True, text=True)


@pytest.fixture
def box(tmp_path: Path):
    origin = tmp_path / "origin.git"
    run(tmp_path, "git", "init", "-q", "--bare", str(origin))
    repo = tmp_path / "repo"
    (repo / "fasttrack" / "bin").mkdir(parents=True)
    run(repo, "git", "init", "-q", "-b", "main")
    run(repo, "git", "config", "user.email", "t@example.invalid")
    run(repo, "git", "config", "user.name", "t")
    for rel in ("fasttrack/bin/tag-deploy.sh", "fasttrack/state.py"):
        dst = repo / rel
        dst.write_text((REPO / rel).read_text())
        dst.chmod(0o755)
    (repo / "fasttrack" / "gate_status.py").write_text(
        "import os, sys\n"
        "if os.environ.get('GATE_OK') == '1':\n"
        "    print('VALID for tag (stub)')\n"
        "    sys.exit(0)\n"
        "print('INVALID (stub)')\n"
        "sys.exit(1)\n"
    )
    run(repo, "git", "add", "-A")
    run(repo, "git", "commit", "-q", "-m", "init")
    run(repo, "git", "remote", "add", "origin", str(origin))
    run(repo, "git", "push", "-q", "origin", "main:refs/heads/fasttrack/optimize-product")
    sha = run(repo, "git", "rev-parse", "HEAD").stdout.strip()
    env = dict(os.environ)
    env.update(
        PYTHON=sys.executable,
        JULI_FASTTRACK_STATE_DIR=str(tmp_path / "state"),
        GATE_OK="1",
    )
    return repo, origin, sha, env


def state(box, *args: str):
    repo, _, _, env = box
    return run(repo, sys.executable, "fasttrack/state.py", *args, env=env, check=False)


def approve(box, ready: bool = True):
    state(
        box,
        "decide",
        f"owner approves autotag:{BATCH}=approved",
        "--session",
        "own",
        "--batch",
        BATCH,
    )
    if ready:
        state(box, "item", "add", BATCH, "B1", "--track", "t1", "--text", "x")
        # a recorded ready line is written by state.py ready after a gate; record it directly
        import json

        p = Path(box[3]["JULI_FASTTRACK_STATE_DIR"]) / "STATE.json"
        st = json.loads(p.read_text())
        st["slices"][f"{BATCH}/t1"] = {"state": "ready", "sha": box[2]}
        st["items"][0]["status"] = "done"
        p.write_text(json.dumps(st))


def tag(box, *extra: str):
    repo, _, sha, env = box
    return run(
        repo,
        "bash",
        "fasttrack/bin/tag-deploy.sh",
        sha,
        "--session",
        "s1",
        *extra,
        env=env,
        check=False,
    )


def test_fact_command_cannot_write_autotag(box):
    r = state(box, "fact", f"autotag:{BATCH}", "approved", "--session", "me")
    assert r.returncode == 1
    assert "written only by `decide`" in r.stderr


def test_decide_mentioning_autotag_writes_fact(box):
    r = state(box, "decide", f"ok autotag:{BATCH}=approved", "--session", "own")
    assert r.returncode == 0, r.stderr
    assert f"autotag:{BATCH}=approved recorded" in r.stdout
    assert state(box, "autotag", BATCH).returncode == 1  # still no slices


def test_auto_refuses_without_owner_approval(box):
    r = tag(box, "--auto", "--batch", BATCH)
    assert r.returncode == 1
    assert f"owner has not approved auto-tag for {BATCH}" in r.stderr
    assert run(box[0], "git", "tag", "-l", "fasttrack-deploy-*").stdout == ""


def test_auto_needs_batch(box):
    r = tag(box, "--auto")
    assert r.returncode == 1
    assert "--auto needs --batch <B>" in r.stderr


def test_auto_refuses_when_a_slice_has_no_ready_line(box):
    approve(box, ready=False)
    state(box, "item", "add", BATCH, "B1", "--track", "t1", "--text", "x")
    r = tag(box, "--auto", "--batch", BATCH)
    assert r.returncode == 1
    assert "slice t1 has no recorded ready line" in r.stderr


def test_auto_refuses_when_gate_not_valid(box):
    approve(box)
    box[3]["GATE_OK"] = "0"
    r = tag(box, "--auto", "--batch", BATCH)
    assert r.returncode == 1
    assert "the gate is not complete for this tree" in r.stderr


def test_auto_refuses_when_state_check_blocks(box):
    approve(box)
    state(box, "tag-record", "fasttrack-deploy-old", box[2], "--session", "s0")
    r = tag(box, "--auto", "--batch", BATCH)
    assert r.returncode == 1
    assert "an earlier deploy tag has no result yet" in r.stderr


def test_auto_happy_path_tags_pushes_and_prints_watch_command(box):
    approve(box)
    r = tag(box, "--auto", "--batch", BATCH)
    assert r.returncode == 0, r.stdout + r.stderr
    tags = run(box[0], "git", "tag", "-l", "fasttrack-deploy-*").stdout.split()
    assert len(tags) == 1
    remote = run(box[1], "git", "tag", "-l", "fasttrack-deploy-*").stdout.split()
    assert remote == tags
    assert f"fasttrack/bin/deploy_watch.py {tags[0]}" in r.stdout


def test_without_auto_is_still_a_dry_run(box):
    r = tag(box)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "(dry run" in r.stdout
    assert run(box[0], "git", "tag", "-l", "fasttrack-deploy-*").stdout == ""
