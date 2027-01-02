"""testlock.sh waiting queue and prepush's lock give-up (GAP-pytest-lock-no-timeout-r1).

2027-01-02: ~25 waiters on the shared test lock, most of them raw `lockf` runs that testlock
called "an unknown process"; a `prepush.sh --serial` waited 3 h and reported "pytest ran no
passing test" and "a tracked file has no component" when in fact testlock had given up waiting.
These tests pin: a GAVE UP line and exit 75; prepush's LOCK record (never a test/component FAIL)
and PREPUSH_WAIT_S; the queue position in every wait line; the holder name in the holder note;
raw lockf holders and waiters named from the process table; targeted runs served before waiting
prepush steps, with a bounded yield.

Every test uses a temp lock (tmp_path); never the shared workspace lock.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "fasttrack" / "bin" / "testlock.sh"
PREPUSH = REPO / "fasttrack" / "bin" / "prepush.sh"

pytestmark = pytest.mark.skipif(shutil.which("lockf") is None, reason="needs lockf(1) (macOS)")


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    e = {k: v for k, v in os.environ.items() if not k.startswith("JULI_TESTLOCK")}
    e["JULI_WORK_DIR"] = str(tmp_path / "work")  # never the shared workspace lock
    e["JULI_TESTLOCK_POLL_S"] = "1"
    return e


def _lock(tmp_path: Path) -> Path:
    return tmp_path / "pytest.lock"


def _busy(lock: Path) -> bool:
    return subprocess.run(["lockf", "-k", "-s", "-t", "0", str(lock), "true"]).returncode == 75


def _wait_for(pred, timeout: float = 10) -> None:
    deadline = time.monotonic() + timeout
    while not pred():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


def _raw_holder(lock: Path, env: dict[str, str], secs: int) -> subprocess.Popen:
    p = subprocess.Popen(["lockf", "-k", str(lock), "sleep", str(secs)], env=env)
    _wait_for(lambda: _busy(lock))
    return p


def _tl(lock: Path, *opts: str, cmd: tuple[str, ...]) -> list[str]:
    return [str(SCRIPT), "--lock", str(lock), *opts, "--", *cmd]


def _tickets(lock: Path) -> list[Path]:
    q = Path(f"{lock}.queue")
    return sorted(q.iterdir()) if q.exists() else []


# A1. giving up: exit 75 and one GAVE UP line with the queue position and the holder
def test_a1_gave_up_prints_the_line_and_exits_75(tmp_path, env):
    lock = _lock(tmp_path)
    holder = _raw_holder(lock, env, 6)
    try:
        cp = subprocess.run(
            _tl(lock, "--wait-s", "1", cmd=("echo", "ran")),
            env=env, capture_output=True, text=True, timeout=30,
        )  # fmt: skip
        assert cp.returncode == 75, (cp.returncode, cp.stderr)
        assert "ran" not in cp.stdout
        gave = [ln for ln in cp.stderr.splitlines() if ln.startswith("testlock: GAVE UP")]
        assert len(gave) == 1, cp.stderr
        want = r"testlock: GAVE UP waiting \d+s for \S+pytest\.lock "
        want += r"\(queue position 1 of 1, holder .+\)$"
        assert re.match(want, gave[0]), gave[0]
    finally:
        holder.kill()
        holder.wait(timeout=10)


# A3. each wait line shows the caller's position and the number of waiters
def test_a3_wait_lines_show_queue_position_and_waiters(tmp_path, env):
    lock = _lock(tmp_path)
    note = Path(f"{lock}.holder")
    first = subprocess.Popen(_tl(lock, cmd=("sleep", "4")), env=env)
    _wait_for(note.exists)
    e1 = tmp_path / "w1.err"
    with open(e1, "w") as err:
        w1 = subprocess.Popen(_tl(lock, cmd=("true",)), env=env, stderr=err)
    _wait_for(lambda: len(_tickets(lock)) == 1)
    w2 = subprocess.run(
        _tl(lock, cmd=("true",)), env=env, capture_output=True, text=True, timeout=30
    )
    w1.wait(timeout=30)
    first.wait(timeout=30)
    assert w2.returncode == 0 and w1.returncode == 0, w2.stderr
    assert "queue position 2 of 2" in w2.stderr, w2.stderr
    assert "queue position 1 of 2" in e1.read_text(), e1.read_text()
    assert _tickets(lock) == []  # every ticket is gone once its run took the lock


# The kernel serves lockf waiters in arrival order: a head that polls (1 s in the wait, then the
# back of it again) loses every release to a raw lockf that arrived later (2027-01-02: position
# 1 of 1 for 3600 s, then GAVE UP). The head blocks for the whole wait and keeps its place.
def test_a3_the_head_keeps_its_place_ahead_of_a_later_raw_lockf(tmp_path, env):
    lock = _lock(tmp_path)
    order = tmp_path / "order"
    holder = _raw_holder(lock, env, 4)
    tl = subprocess.Popen(
        _tl(lock, cmd=("sh", "-c", f"echo testlock >> {order}")),
        env=env, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    time.sleep(1.5)
    raw = subprocess.Popen(["lockf", "-k", str(lock), "sh", "-c", f"echo raw >> {order}"], env=env)
    for p in (holder, tl, raw):
        p.wait(timeout=30)
    assert order.read_text().split() == ["testlock", "raw"]


def test_a3_a_terminated_waiter_removes_its_ticket_and_never_runs(tmp_path, env):
    lock = _lock(tmp_path)
    ran = tmp_path / "ran"
    holder = _raw_holder(lock, env, 3)
    try:
        w = subprocess.Popen(_tl(lock, cmd=("touch", str(ran))), env=env, stderr=subprocess.DEVNULL)
        _wait_for(lambda: len(_tickets(lock)) == 1)
        time.sleep(1.5)  # blocked in the kernel wait by now
        w.send_signal(signal.SIGTERM)
        assert w.wait(timeout=10) == 143
        assert _tickets(lock) == []
    finally:
        holder.wait(timeout=10)
    _wait_for(lambda: not _busy(lock))
    time.sleep(0.5)
    assert not ran.exists()  # its waiting lockf was stopped too, not left to run the command


def test_a3_a_stale_ticket_of_a_dead_pid_is_ignored(tmp_path, env):
    lock = _lock(tmp_path)
    dead = subprocess.Popen(["true"])
    dead.wait()
    q = Path(f"{lock}.queue")
    q.mkdir(parents=True)
    (q / f"1000.{dead.pid}").write_text(f"pid={dead.pid} class=targeted holder=gone\n")
    holder = _raw_holder(lock, env, 6)
    try:
        cp = subprocess.run(
            _tl(lock, "--wait-s", "1", cmd=("true",)),
            env=env, capture_output=True, text=True, timeout=30,
        )  # fmt: skip
        assert cp.returncode == 75
        assert "queue position 1 of 1" in cp.stderr, cp.stderr
        assert not (q / f"1000.{dead.pid}").exists()
    finally:
        holder.kill()
        holder.wait(timeout=10)


# A4. the holder note names the holder (--holder, else JULI_TESTLOCK_HOLDER) and is removed
@pytest.mark.parametrize("via", ["option", "env"])
def test_a4_holder_note_has_pid_holder_name_command_and_start(tmp_path, env, via):
    lock = _lock(tmp_path)
    note = Path(f"{lock}.holder")
    seen = tmp_path / "seen.txt"
    opts: tuple[str, ...] = ()
    if via == "option":
        opts = ("--holder", "exec-t1")
    else:
        env["JULI_TESTLOCK_HOLDER"] = "exec-t1"
    cp = subprocess.run(
        _tl(lock, *opts, cmd=("sh", "-c", f"cat {note} > {seen}")),
        env=env, capture_output=True, text=True, timeout=30,
    )  # fmt: skip
    assert cp.returncode == 0, cp.stderr
    text = seen.read_text()
    assert re.search(r"pid=\d+ holder=exec-t1 class=targeted started=\S+Z cwd=", text), text
    assert f"cmd=sh -c cat {note}" in text
    assert not note.exists()


# A5. a raw lockf holder and a raw lockf waiter on the same lock are named
def test_a5_raw_lockf_holder_and_waiter_are_named(tmp_path, env):
    lock = _lock(tmp_path)
    holder = _raw_holder(lock, env, 6)
    waiter = subprocess.Popen(["lockf", "-k", "-t", "20", str(lock), "true"], env=env)
    try:
        time.sleep(0.3)
        cp = subprocess.run(
            _tl(lock, "--wait-s", "1", cmd=("true",)),
            env=env, capture_output=True, text=True, timeout=30,
        )  # fmt: skip
        assert cp.returncode == 75
        assert f"raw lockf pid {holder.pid} (elapsed " in cp.stderr, cp.stderr
        assert "sleep 6" in cp.stderr  # the command head
        assert f"raw lockf waiters on this lock: 1 (pid {waiter.pid} " in cp.stderr
        assert "unknown process" not in cp.stderr
    finally:
        for p in (holder, waiter):
            p.kill()
            p.wait(timeout=10)


# A6. a targeted run is served before a prepush step that waited longer; the yield is bounded
def _race(tmp_path: Path, env: dict[str, str]) -> list[str]:
    lock = _lock(tmp_path)
    note = Path(f"{lock}.holder")
    order = tmp_path / "order"
    first = subprocess.Popen(_tl(lock, cmd=("sleep", "3")), env=env)
    _wait_for(note.exists)
    p = subprocess.Popen(
        _tl(lock, "--class", "prepush", cmd=("sh", "-c", f"echo prepush >> {order}")),
        env=env, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    _wait_for(lambda: len(_tickets(lock)) == 1)
    time.sleep(1.1)  # a later start second for the targeted ticket
    t = subprocess.Popen(
        _tl(lock, cmd=("sh", "-c", f"echo targeted >> {order}")),
        env=env, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    for proc in (first, p, t):
        assert proc.wait(timeout=30) == 0
    return order.read_text().split()


def test_a6_a_targeted_run_goes_before_a_waiting_prepush_step(tmp_path, env):
    assert _race(tmp_path, env) == ["targeted", "prepush"]


def test_a6_a_prepush_step_past_the_max_yield_keeps_its_place(tmp_path, env):
    env["JULI_TESTLOCK_MAX_YIELD_S"] = "0"
    assert _race(tmp_path, env) == ["prepush", "targeted"]


def test_a6_an_unknown_class_is_refused(tmp_path, env):
    cp = subprocess.run(
        _tl(_lock(tmp_path), "--class", "urgent", cmd=("true",)),
        env=env, capture_output=True, text=True, timeout=30,
    )  # fmt: skip
    assert cp.returncode == 2 and "--class" in cp.stderr


# A1 / A2 in prepush: a lock give-up is LOCK (no test ran), never a test or component FAIL
@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / "fasttrack" / "bin").mkdir(parents=True)
    shutil.copy(PREPUSH, root / "fasttrack/bin/prepush.sh")
    shutil.copy(SCRIPT, root / "fasttrack/bin/testlock.sh")
    (root / "tests" / "unit").mkdir(parents=True)
    (root / "tests/test_ok.py").write_text("def test_ok():\n    assert True\n")
    (root / "tests/unit/test_components_map.py").write_text(
        "def test_every_tracked_file_has_exactly_one_component():\n    assert True\n"
    )
    (root / "fasttrack/guard_tests.txt").write_text("tests/test_ok.py\n")
    return root


def _prepush(repo: Path, only: str, **extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(repo / "fasttrack/bin/prepush.sh"), "--only", only, "--serial"],
        cwd=repo,
        capture_output=True,
        text=True,
        env={
            "PATH": "/usr/bin:/bin",
            "PYTHON": sys.executable,
            "HOME": str(repo),
            "TMPDIR": str(repo),
            "JULI_WORK_DIR": str(repo / "work"),
            "JULI_TESTLOCK_POLL_S": "1",
            **extra,
        },
        timeout=60,
        check=False,
    )


def _repo_lock(repo: Path) -> Path:
    lock = repo / "work" / "_tools" / "pytest.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    return lock


def test_a1_prepush_records_lock_not_a_test_or_component_failure(repo, env):
    holder = _raw_holder(_repo_lock(repo), env, 15)
    try:
        t0 = time.monotonic()
        done = _prepush(repo, "guards,components", PREPUSH_WAIT_S="2")
        took = time.monotonic() - t0
    finally:
        holder.kill()
        holder.wait(timeout=10)
    out = done.stdout
    assert done.returncode == 75, (done.returncode, out, done.stderr)
    assert "guards      LOCK" in out and "components  LOCK" in out, out
    assert "GAVE UP waiting" in out.split(">>> guards: LOCK", 1)[1].splitlines()[0]
    assert "pytest ran no passing test" not in out
    assert "a tracked file has no component" not in out
    assert "FAIL" not in out
    assert "2 step(s) ran no test: testlock gave up waiting for the shared lock" in out
    assert "INCOMPLETE (lock wait)" in out
    assert took < 12, took  # components did not wait a second PREPUSH_WAIT_S


def test_a1_prepush_a_command_exit_75_without_gave_up_is_still_a_failure(repo):
    fake = repo / "fakebin" / "python"
    fake.parent.mkdir()
    fake.write_text(
        '#!/bin/sh\nif [ "$1" = -m ] && [ "$2" = pytest ]; then exit 75; fi\n'
        f'exec {sys.executable} "$@"\n'
    )
    fake.chmod(0o755)
    done = _prepush(repo, "components", PYTHON=str(fake))
    assert done.returncode == 1, done.stdout
    assert "components  FAIL" in done.stdout and "LOCK" not in done.stdout


# A2. PREPUSH_WAIT_S reaches testlock as --wait-s; default 3600 (unchanged)
def test_a2_prepush_wait_s_is_passed_to_testlock(repo, env):
    holder = _raw_holder(_repo_lock(repo), env, 15)
    try:
        done = _prepush(repo, "components", PREPUSH_WAIT_S="1")
    finally:
        holder.kill()
        holder.wait(timeout=10)
    assert done.returncode == 75, done.stdout
    assert re.search(r"GAVE UP waiting 1s for", done.stdout), done.stdout


def test_a2_prepush_wait_s_default_and_validation(repo):
    text = PREPUSH.read_text(encoding="utf-8")
    assert "PREPUSH_WAIT_S:-3600" in text and '--wait-s "${WAIT_S}"' in text
    assert "--class prepush" in text
    done = _prepush(repo, "components", PREPUSH_WAIT_S="soon")
    assert done.returncode == 2 and "PREPUSH_WAIT_S" in done.stderr


# A8. bash 3.2 syntax and shellcheck
@pytest.mark.parametrize("script", [SCRIPT, PREPUSH], ids=["testlock", "prepush"])
def test_a8_bash32_syntax_and_shellcheck_clean(script):
    assert subprocess.run(["/bin/bash", "-n", str(script)]).returncode == 0
    sc = shutil.which("shellcheck")
    if sc is None:
        pytest.skip("shellcheck is not installed")
    cp = subprocess.run([sc, str(script)], capture_output=True, text=True)
    assert cp.returncode == 0, cp.stdout


# Round 2 (verifier findings F1-F5). Each test runs testlock in its own session, so a signal to
# its process group reaches only what the test started.
def _has_note(note: Path) -> bool:
    return note.exists() and re.match(r"pid=\d+", note.read_text()) is not None


# F1. Ctrl-C (INT to the group) after a wait, while the run holds the lock: the run is ended
# and the lock freed at once, as before the queue (the background lockf ignores INT).
def test_r2_f1_interrupt_while_holding_after_a_wait_ends_the_run(tmp_path, env):
    lock = _lock(tmp_path)
    note = Path(f"{lock}.holder")
    done = tmp_path / "done"
    holder = _raw_holder(lock, env, 2)
    w = subprocess.Popen(
        _tl(lock, "--wait-s", "60", cmd=("sh", "-c", f"sleep 5; touch {done}")),
        env=env, stderr=subprocess.DEVNULL, start_new_session=True,
    )  # fmt: skip
    try:
        holder.wait(timeout=10)
        _wait_for(lambda: _has_note(note))  # the queued run holds the lock now
        time.sleep(0.5)
        os.killpg(w.pid, signal.SIGINT)
        assert w.wait(timeout=30) == 130
        assert not _busy(lock)  # freed when testlock returned, not when the command ends
        time.sleep(6)
        assert not done.exists()  # the command was ended, not left to finish
    finally:
        if w.poll() is None:
            w.kill()
            w.wait(timeout=10)


# F2. A waiter killed with KILL, or QUIT to its group: its queued lockf must not run the
# command later with nobody watching.
@pytest.mark.parametrize("sig", ["KILL", "QUIT"])
def test_r2_f2_a_killed_or_quit_waiter_never_runs_its_command(tmp_path, env, sig):
    lock = _lock(tmp_path)
    ghost = tmp_path / "ghost"
    holder = _raw_holder(lock, env, 3)
    w = subprocess.Popen(
        _tl(lock, "--wait-s", "60", cmd=("touch", str(ghost))),
        env=env, stderr=subprocess.DEVNULL, start_new_session=True,
    )  # fmt: skip
    try:
        _wait_for(lambda: len(_tickets(lock)) == 1)
        time.sleep(1.5)  # blocked in the kernel wait by now
        if sig == "KILL":
            os.kill(w.pid, signal.SIGKILL)
            assert w.wait(timeout=10) == -signal.SIGKILL
        else:
            os.killpg(w.pid, signal.SIGQUIT)
            assert w.wait(timeout=10) == 131
    finally:
        holder.wait(timeout=10)
    time.sleep(1)  # an orphaned lockf, if any, takes the lock now
    _wait_for(lambda: not _busy(lock))
    time.sleep(0.5)
    assert not ghost.exists()


# F4. leading zeros are decimal (08 is not octal), and an over-long value is refused
def test_r2_f4_a_leading_zero_wait_is_decimal(tmp_path, env):
    lock = _lock(tmp_path)
    holder = _raw_holder(lock, env, 1)
    try:
        cp = subprocess.run(
            _tl(lock, "--wait-s", "09", "--max-s", "010", cmd=("echo", "ran")),
            env=env, capture_output=True, text=True, timeout=30,
        )  # fmt: skip
    finally:
        holder.wait(timeout=10)
    assert cp.returncode == 0 and "ran" in cp.stdout, cp.stderr


@pytest.mark.parametrize("opt", ["--wait-s", "--max-s", "--idle-s"])
def test_r2_f4_an_over_long_value_is_refused(tmp_path, env, opt):
    cp = subprocess.run(
        _tl(_lock(tmp_path), opt, "9" * 20, cmd=("echo", "ran")),
        env=env, capture_output=True, text=True, timeout=30,
    )  # fmt: skip
    assert cp.returncode == 2 and f"{opt} needs whole seconds below 10^9" in cp.stderr
    assert "ran" not in cp.stdout


def test_r2_f4_prepush_wait_s_leading_zero_and_length(repo, env):
    done = _prepush(repo, "components", PREPUSH_WAIT_S="9" * 20)
    assert done.returncode == 2 and "PREPUSH_WAIT_S needs whole seconds" in done.stderr
    holder = _raw_holder(_repo_lock(repo), env, 15)
    try:
        done = _prepush(repo, "components", PREPUSH_WAIT_S="01")
    finally:
        holder.kill()
        holder.wait(timeout=10)
    assert done.returncode == 75, done.stdout
    assert "(PREPUSH_WAIT_S=1s)" in done.stdout, done.stdout


# F5. a holder note whose pid is dead does not hide the raw lockf that holds the lock
def test_r2_f5_a_stale_holder_note_is_not_named_as_the_holder(tmp_path, env):
    lock = _lock(tmp_path)
    dead = subprocess.Popen(["true"])
    dead.wait()
    Path(f"{lock}.holder").write_text(f"pid={dead.pid} holder=DEAD class=targeted cmd=x\n")
    holder = _raw_holder(lock, env, 6)
    try:
        cp = subprocess.run(
            _tl(lock, "--wait-s", "1", cmd=("true",)),
            env=env, capture_output=True, text=True, timeout=30,
        )  # fmt: skip
    finally:
        holder.kill()
        holder.wait(timeout=10)
    assert cp.returncode == 75
    assert "holder=DEAD" not in cp.stderr, cp.stderr
    assert f"raw lockf pid {holder.pid} (elapsed " in cp.stderr, cp.stderr


# F3. the serial tail gives up on the lock after the parallel pass: LOCK only if the pass
# failed nothing; a real failure stays FAIL (exit 1) with its output.
@pytest.mark.parametrize("outcome", ["pass", "fail"])
def test_r2_f3_a_serial_tail_give_up_never_masks_a_guard_failure(repo, env, outcome):
    lock = _repo_lock(repo)
    pidfile = repo / "raw.pid"
    # The guard queues a raw lockf (its own session: testlock's reaping does not end it) that is
    # served when the parallel pass releases the lock, so the serial tail has to wait.
    (repo / "tests/test_guard.py").write_text(
        "import subprocess\n"
        "def test_guard():\n"
        f"    p = subprocess.Popen(['lockf', '-k', {str(lock)!r}, 'sleep', '15'],"
        " start_new_session=True)\n"
        f"    open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
        f"    assert {outcome == 'pass'}, 'guard failed on purpose'\n"
    )
    (repo / "fasttrack/guard_tests.txt").write_text("tests/test_guard.py\n")
    (repo / "fasttrack/serial.txt").write_text("tests/test_ok.py\n")
    try:
        done = _prepush(
            repo, "guards,components", PREPUSH_WAIT_S="2",
            GUARD_SERIAL_LIST=str(repo / "fasttrack/serial.txt"),
        )  # fmt: skip
    finally:
        if pidfile.exists():
            os.kill(int(pidfile.read_text()), signal.SIGTERM)
    out = done.stdout
    if outcome == "pass":
        assert done.returncode == 75, out
        assert "guards      LOCK" in out and "INCOMPLETE (lock wait)" in out, out
    else:
        assert done.returncode == 1, out
        assert "guards      FAIL" in out and "1 failed" in out, out
        assert "guard failed on purpose" in out  # the failing output is kept
        assert "NOTE: the serial tail did not run: GAVE UP waiting" in out, out
        assert "components  LOCK" in out  # not started: no second lock wait
        assert "INCOMPLETE" not in out and "guards      LOCK" not in out
