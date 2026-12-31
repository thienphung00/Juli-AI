"""The state lock never hangs for good and names its holder (GAP-deploy-watch-holds-state-lock).

On 2026-12-25 the lock was stuck for 3.5 hours: the Mac slept with a holder frozen, and every
other session blocked without a message. A writer holds the lock for milliseconds, so a long
wait is a fault to report, not to sit out.
"""

from __future__ import annotations

import fcntl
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


state = _load("state_lock_wait", REPO / "fasttrack" / "state.py")


@pytest.fixture()
def state_dir(tmp_path, monkeypatch) -> Path:
    d = tmp_path / "state"
    d.mkdir()
    monkeypatch.setenv("JULI_FASTTRACK_STATE_DIR", str(d))
    return d


@pytest.fixture()
def held(state_dir):
    """Another open file description holds the lock, as a frozen process would."""
    with open(state_dir / "STATE.lock", "w") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        (state_dir / state.LOCK_HOLDER_FILE).write_text(
            json.dumps({"pid": 4242, "at": time.time() - 75, "cmd": "state.py item set"})
        )
        yield other
        fcntl.flock(other, fcntl.LOCK_UN)


def test_a_blocked_writer_stops_with_the_holder_and_its_age(held, state_dir, monkeypatch, capsys):
    monkeypatch.setenv("JULI_STATE_LOCK_WAIT_S", "0.3")
    monkeypatch.setattr(state, "LOCK_NOTICE_S", 0.05)
    before = (state_dir / "STATE.json").exists()
    with pytest.raises(SystemExit) as stop, state.locked_state() as st:
        st["facts"] = {"never": "written"}
    message = str(stop.value)
    assert "pid 4242 (state.py item set)" in message
    assert "held 7" in message  # 75 s and counting
    assert "This step wrote nothing" in message
    assert "waiting for the state lock, held by pid 4242" in capsys.readouterr().err
    assert (state_dir / "STATE.json").exists() is before


def test_the_hook_wait_stays_silent_and_short(held, capsys):
    start = time.monotonic()
    with pytest.raises(TimeoutError), state.locked_state(wait_s=0.1):
        pass
    assert time.monotonic() - start < 2
    assert capsys.readouterr().err == ""


def test_a_holder_without_a_note_is_still_reported(held, state_dir, monkeypatch):
    (state_dir / state.LOCK_HOLDER_FILE).unlink()
    monkeypatch.setenv("JULI_STATE_LOCK_WAIT_S", "0.1")
    with pytest.raises(SystemExit) as stop, state.locked_state():
        pass
    assert "an unknown process" in str(stop.value)


def test_the_holder_note_exists_only_while_the_lock_is_held(state_dir):
    note = state_dir / state.LOCK_HOLDER_FILE
    with state.locked_state() as st:
        st["facts"]["k"] = "v"
        seen = json.loads(note.read_text())
        assert seen["pid"] == os.getpid()
        assert f"pid {os.getpid()}" in state.lock_holder(state_dir)
    assert not note.exists()
    assert state.read_state()["facts"]["k"] == "v"


def test_the_note_is_cleared_when_the_body_raises(state_dir):
    with pytest.raises(RuntimeError), state.locked_state():
        raise RuntimeError("boom")
    assert state.lock_holder(state_dir).startswith("an unknown process")
    assert [p.name for p in state_dir.iterdir() if p.name == state.LOCK_HOLDER_FILE] == []
    with state.locked_state(wait_s=0.5) as st:  # and the lock itself is free again
        assert st["updated_at"] != ""


def test_a_bad_wait_setting_falls_back_to_the_default(monkeypatch):
    monkeypatch.setenv("JULI_STATE_LOCK_WAIT_S", "soon")
    assert state._lock_max_wait() == state.LOCK_MAX_WAIT_S
    monkeypatch.delenv("JULI_STATE_LOCK_WAIT_S")
    assert state._lock_max_wait() == state.LOCK_MAX_WAIT_S == 120.0


def test_deploy_watch_reports_a_busy_lock_and_asks_for_a_rerun(monkeypatch, capsys) -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "deploy_watch_lock", REPO / "fasttrack" / "bin" / "deploy_watch.py"
    )
    assert spec and spec.loader
    watch = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(watch)

    def busy(_a):
        raise SystemExit("state.py: the state lock is held by pid 1; gave up after 120 s.")

    monkeypatch.setattr(watch, "_watch", busy)
    assert watch.main(["fasttrack-deploy-x"]) == 3
    assert "re-run deploy_watch.py fasttrack-deploy-x" in capsys.readouterr().out

    def other(_a):
        raise SystemExit(7)

    monkeypatch.setattr(watch, "_watch", other)
    with pytest.raises(SystemExit) as exc:
        watch.main(["fasttrack-deploy-x"])
    assert exc.value.code == 7


def _tag_box(tmp_path: Path, fail_tag_record: int) -> tuple[Path, Path, dict[str, str]]:
    """A scratch repo with the real tag-deploy.sh and state.py, and an interpreter wrapper
    that fails `state.py tag-record` the first `fail_tag_record` times."""

    def git(cwd: Path, *args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
        ).stdout.strip()

    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", str(origin))
    repo = tmp_path / "repo"
    (repo / "fasttrack" / "bin").mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "commit.gpgsign", "false")
    for rel in (
        "fasttrack/bin/tag-deploy.sh",
        "fasttrack/state.py",
        "fasttrack/github_repo.py",
        "fasttrack/GOALS.md",
    ):
        (repo / rel).write_text((REPO / rel).read_text(encoding="utf-8"), encoding="utf-8")
    (repo / "fasttrack" / "gate_status.py").write_text("print('VALID for tag (stub)')\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "origin", "main:refs/heads/fasttrack/optimize-product")
    counter = tmp_path / "tag-record-calls"
    wrapper = tmp_path / "py"
    wrapper.write_text(
        "#!/bin/bash\n"
        'case " $* " in (*" tag-record "*)\n'
        f'  echo x >> "{counter}"\n'
        f'  if [ "$(wc -l < "{counter}")" -le {fail_tag_record} ]; then\n'
        '    echo "state.py: the state lock is held by pid 1" >&2; exit 1\n'
        "  fi ;;\n"
        "esac\n"
        f'exec "{sys.executable}" "$@"\n'
    )
    wrapper.chmod(0o755)
    env = dict(os.environ)
    env.update(PYTHON=str(wrapper), JULI_FASTTRACK_STATE_DIR=str(tmp_path / "state"))
    return repo, counter, env


def _push_tag(repo: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()
    return subprocess.run(
        ["bash", "fasttrack/bin/tag-deploy.sh", sha, "--session", "s1", "--push"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    )


@pytest.mark.timeout(120)
def test_tag_deploy_records_the_tag_on_a_later_attempt(tmp_path: Path) -> None:
    repo, counter, env = _tag_box(tmp_path, fail_tag_record=2)
    r = _push_tag(repo, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert len(counter.read_text().splitlines()) == 3
    assert "pushed fasttrack-deploy-" in r.stdout
    recorded = json.loads((tmp_path / "state" / "STATE.json").read_text())["tags"]
    assert len(recorded) == 1 and recorded[0]["tag"].startswith("fasttrack-deploy-")


@pytest.mark.timeout(120)
def test_tag_deploy_says_so_when_a_pushed_tag_stays_unrecorded(tmp_path: Path) -> None:
    repo, counter, env = _tag_box(tmp_path, fail_tag_record=99)
    r = _push_tag(repo, env)
    assert r.returncode == 4, r.stdout + r.stderr
    assert len(counter.read_text().splitlines()) == 3
    assert "NOT recorded in state" in r.stderr
    assert "fasttrack/state.py tag-record fasttrack-deploy-" in r.stderr
    assert "Watch it" not in r.stdout


def test_open_pr_reports_a_pr_that_could_not_be_recorded() -> None:
    text = (REPO / "fasttrack" / "bin" / "open_pr.py").read_text(encoding="utf-8")
    after_open = text[text.index('print(f"opened PR #') :]
    assert "except SystemExit" in after_open and "NOT recorded in state" in after_open
