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
    for rel in (
        "fasttrack/bin/tag-deploy.sh",
        "fasttrack/state.py",
        "fasttrack/github_repo.py",
        "fasttrack/GOALS.md",
    ):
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


def approve_token(box):
    return state(
        box,
        "autotag",
        "approve",
        BATCH,
        "--approved-by",
        "owner 2026-12-07",
        "--quote",
        "yes, auto-tag this batch",
    )


def make_batch(box, *, on_deploy: bool = True):
    """A batch branch one commit ahead of the deploy tip, registered in state. With on_deploy the
    deploy branch is fast-forwarded to it (the merged batch) and the new sha is returned."""
    import json

    repo, origin, sha0, env = box
    run(repo, "git", "checkout", "-q", "-b", BATCH)
    (repo / "batch.txt").write_text("batch")
    run(repo, "git", "add", "batch.txt")
    run(repo, "git", "commit", "-q", "-m", "batch work")
    head = run(repo, "git", "rev-parse", "HEAD").stdout.strip()
    run(repo, "git", "checkout", "-q", "main")
    state(box, "batch", BATCH, "--session", "s1")
    state(box, "item", "add", BATCH, "B1", "--track", "t1", "--text", "x")
    p = Path(env["JULI_FASTTRACK_STATE_DIR"]) / "STATE.json"
    st = json.loads(p.read_text())
    st["slices"][f"{BATCH}/t1"] = {"state": "ready", "sha": head}
    st["items"][0]["status"] = "done"
    p.write_text(json.dumps(st))
    if on_deploy:
        run(repo, "git", "push", "-q", "origin", f"{head}:refs/heads/fasttrack/optimize-product")
    return head


def approve(box, ready: bool = True):
    assert approve_token(box).returncode == 0
    return make_batch(box) if ready else None


def tag(box, *extra: str, sha: str | None = None):
    repo, _, sha0, env = box
    return run(
        repo,
        "bash",
        "fasttrack/bin/tag-deploy.sh",
        sha or sha0,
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


@pytest.mark.parametrize(
    "text",
    [
        f"autotag:{BATCH}=approved",
        f"do NOT enable autotag:{BATCH}=approved for this batch",
    ],
)
def test_decide_text_never_approves(box, text):
    goals = "G-SPEED:0 G-AUTO:0 G-NOBLOCK:0 G-REAL:0 G-LINKED:0 G-ONE-CALC:0"
    r = state(box, "decide", text, "--session", "any", "--batch", BATCH, "--goals", goals)
    assert r.returncode == 0, r.stderr
    assert "autotag" not in r.stdout.replace(text, "")
    chk = state(box, "autotag", "check", BATCH)
    assert chk.returncode == 1
    assert f"owner has not approved auto-tag for {BATCH}" in chk.stderr


def test_approve_command_records_fact_decision_and_quote(box):
    import json

    r = approve_token(box)
    assert r.returncode == 0, r.stderr
    assert f"autotag:{BATCH} approved by owner 2026-12-07" in r.stdout
    show = json.loads(state(box, "--json", "show").stdout)
    fact = show["facts"][f"autotag:{BATCH}"]
    assert fact["value"] == "approved"
    assert fact["quote"] == "yes, auto-tag this batch"
    assert any(d["id"] == fact["decision"] for d in show["decisions"])
    events = (Path(box[3]["JULI_FASTTRACK_STATE_DIR"]) / "events.jsonl").read_text()
    assert '"autotag-approved"' in events and "yes, auto-tag this batch" in events


def test_approve_needs_owner_and_quote(box):
    bad = state(box, "autotag", "approve", BATCH, "--approved-by", "agent", "--quote", "x")
    assert bad.returncode == 1
    assert 'must look like "owner 2026-12-07"' in bad.stderr
    blank = state(
        box, "autotag", "approve", BATCH, "--approved-by", "owner 2026-12-07", "--quote", "  "
    )
    assert blank.returncode == 1
    assert "--quote" in blank.stderr


def test_item_add_severity_is_stored_and_shown(box):
    import json

    r = state(
        box, "item", "add", BATCH, "G1", "--track", "t9", "--text", "gap", "--severity", "critical"
    )
    assert r.returncode == 0, r.stderr
    show = json.loads(state(box, "--json", "show").stdout)
    assert [i["severity"] for i in show["items"] if i["id"] == "G1"] == ["critical"]
    assert "[CRITICAL]" in state(box, "ledger", "--batch", BATCH).stdout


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
    sha = approve(box)
    box[3]["GATE_OK"] = "0"
    r = tag(box, "--auto", "--batch", BATCH, sha=sha)
    assert r.returncode == 1
    assert "the full gate is not complete for this tree" in r.stderr


def test_auto_refuses_when_state_check_blocks(box):
    sha = approve(box)
    state(box, "tag-record", "fasttrack-deploy-old", box[2], "--session", "s0")
    r = tag(box, "--auto", "--batch", BATCH, sha=sha)
    assert r.returncode == 1
    assert "an earlier deploy tag has no result yet" in r.stderr


def test_auto_happy_path_tags_pushes_and_prints_watch_command(box):
    sha = approve(box)
    r = tag(box, "--auto", "--batch", BATCH, sha=sha)
    assert r.returncode == 0, r.stdout + r.stderr
    tags = run(box[0], "git", "tag", "-l", "fasttrack-deploy-*").stdout.split()
    assert len(tags) == 1
    remote = run(box[1], "git", "tag", "-l", "fasttrack-deploy-*").stdout.split()
    assert remote == tags
    assert f"fasttrack/bin/deploy_watch.py {tags[0]}" in r.stdout


def test_auto_refuses_a_sha_that_lacks_the_batch(box):
    assert approve_token(box).returncode == 0
    make_batch(box, on_deploy=False)  # the deploy tip (box[2]) does not contain the batch head
    r = tag(box, "--auto", "--batch", BATCH)
    assert r.returncode == 1
    assert f"does not contain batch {BATCH}" in r.stderr
    assert run(box[0], "git", "tag", "-l", "fasttrack-deploy-*").stdout == ""


def test_without_auto_is_still_a_dry_run(box):
    r = tag(box)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "(dry run" in r.stdout
    assert run(box[0], "git", "tag", "-l", "fasttrack-deploy-*").stdout == ""
