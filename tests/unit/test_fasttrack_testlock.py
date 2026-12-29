"""fasttrack/bin/testlock.sh: the shared local test lock, with a whole-suite refusal and a wall cap.

GAP-test-lock-refuses-whole-suite: a script built an empty file list (bash 3.2 has no
`mapfile`) and started pytest with no file args, i.e. the whole suite, holding the shared lock
for every session; a per-test cap (pytest-timeout, SIGALRM) did not stop another run either.
The wrapper refuses a whole-suite pytest/vitest run unless `--full`, caps wall time from outside
by process group (TERM, then KILL), and leaves a holder note next to the lock while it runs.

Every test uses a temp lock (tmp_path) and fake commands; no real suite, no database.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "fasttrack" / "bin" / "testlock.sh"

# testlock is local macOS tooling built on lockf(1); the ubuntu CI runners have no lockf. Only the
# tests that reach lockf are skipped there: the whole-suite refusals exit 2 before the lock is
# taken, so they are pure bash and run on Linux CI too.
needs_lockf = pytest.mark.skipif(shutil.which("lockf") is None, reason="needs lockf(1) (macOS)")


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    """PATH with a fake `pytest`, `vitest` and `python` that record their args, never a suite."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("pytest", "vitest", "python"):
        fake = bin_dir / name
        fake.write_text('#!/bin/sh\nprintf \'%s\\n\' "$@" > "$FAKE_ARGS"\n')
        fake.chmod(0o755)
    e = dict(os.environ)
    e["PATH"] = f"{bin_dir}:{e['PATH']}"
    e["FAKE_ARGS"] = str(tmp_path / "args.txt")
    e["JULI_WORK_DIR"] = str(tmp_path / "work")  # never the shared workspace lock
    return e


def run(
    tmp_path: Path, env: dict[str, str], *cmd: str, opts: tuple[str, ...] = (), timeout: int = 30
) -> subprocess.CompletedProcess[str]:
    lock = tmp_path / "pytest.lock"
    return subprocess.run(
        [str(SCRIPT), "--lock", str(lock), *opts, "--", *cmd],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def ran_with(env: dict[str, str]) -> list[str] | None:
    p = Path(env["FAKE_ARGS"])
    return p.read_text().splitlines() if p.exists() else None


def assert_refused(cp: subprocess.CompletedProcess[str], env: dict[str, str]) -> None:
    assert cp.returncode == 2, (cp.returncode, cp.stdout, cp.stderr)
    lines = [ln for ln in cp.stderr.splitlines() if ln.strip()]
    assert len(lines) == 1 and "REFUSED" in lines[0] and "--full" in lines[0], cp.stderr
    assert ran_with(env) is None  # the command never started


# a. no-arg pytest refused
def test_a_pytest_with_no_arguments_is_refused(tmp_path, env):
    cp = run(tmp_path, env, "pytest")
    assert (cp.returncode, "REFUSED" in cp.stderr) == (2, True)
    assert_refused(cp, env)


# b. options only, option values are not file arguments
@pytest.mark.parametrize(
    "args",
    [
        ("-q", "-k", "foo"),
        ("-q", "-k=foo"),
        ("-x", "-m", "not slow", "--timeout", "60"),
        ("-o", "addopts=", "-W", "error", "--rootdir", "backend"),
        ("--junitxml", "out.xml", "--confcutdir", "tests", "--ignore", "tests/x"),
        ("-qk", "foo"),
    ],
)
def test_b_pytest_with_only_options_and_option_values_is_refused(tmp_path, env, args):
    cp = run(tmp_path, env, "pytest", *args)
    assert (cp.returncode, "REFUSED" in cp.stderr) == (2, True)
    assert_refused(cp, env)


# c. -p plugin and --deselect values are not targets
def test_c_plugin_and_deselect_values_are_not_targets(tmp_path, env):
    cp = run(tmp_path, env, "pytest", "-p", "no:cacheprovider", "--deselect", "a::b")
    assert (cp.returncode, "REFUSED" in cp.stderr) == (2, True)
    assert_refused(cp, env)
    cp = run(tmp_path, env, "pytest", "-c", "backend/pyproject.toml", "--deselect=a::b")
    assert_refused(cp, env)


# d. a bare top-level test directory is the whole suite
@pytest.mark.parametrize(
    "target",
    ["tests", "tests/", "./tests", "backend/tests", "backend/tests/", "tests/unit",
     "tests/unit/", "tests/integration", "tests/integration//"],
)  # fmt: skip
def test_d_bare_top_level_test_directory_is_refused(tmp_path, env, target):
    cp = run(tmp_path, env, "pytest", "-q", target)
    assert (cp.returncode, "REFUSED" in cp.stderr) == (2, True)
    assert_refused(cp, env)


def test_d_two_bare_directories_are_still_whole_suite(tmp_path, env):
    cp = run(tmp_path, env, "pytest", "tests/unit", "tests/integration")
    assert (cp.returncode, "REFUSED" in cp.stderr) == (2, True)
    assert_refused(cp, env)


# M1. an absolute path to a top-level tree is the same tree
@pytest.mark.parametrize("rel", ["tests", "tests/unit", "tests/unit/", "backend/tests", "."])
def test_m1_absolute_path_to_a_bare_tree_is_refused(tmp_path, env, rel):
    cp = run(tmp_path, env, "pytest", "-q", str(REPO / rel))
    assert (cp.returncode, "REFUSED" in cp.stderr) == (2, True)
    assert_refused(cp, env)


# M2. a bare tree next to a narrower target still runs the whole tree
@pytest.mark.parametrize(
    "args",
    [
        ("tests/unit/test_x.py", "tests/unit"),
        ("-p", "no:cacheprovider", "tests/unit", "tests/unit/test_x.py"),
        ("tests/unit/sub/", "./tests"),
    ],
)
def test_m2_a_bare_tree_mixed_with_a_narrow_target_is_refused(tmp_path, env, args):
    cp = run(tmp_path, env, "pytest", *args)
    assert (cp.returncode, "REFUSED" in cp.stderr) == (2, True)
    assert_refused(cp, env)


# L1. `backend` is a top-level tree; `.` and `..` segments are normalised
@pytest.mark.parametrize(
    "target",
    ["backend", "backend/", "tests/unit/../unit", "./tests/./unit", "tests/unit/sub/..",
     "backend/../tests"],
)  # fmt: skip
def test_l1_backend_and_dot_segments_are_refused(tmp_path, env, target):
    cp = run(tmp_path, env, "pytest", target)
    assert (cp.returncode, "REFUSED" in cp.stderr) == (2, True)
    assert_refused(cp, env)


@needs_lockf
def test_l1_a_dot_segment_path_to_a_narrow_target_passes(tmp_path, env):
    cp = run(tmp_path, env, "pytest", "tests/unit/sub/../test_x.py")
    assert cp.returncode == 0, cp.stderr
    assert ran_with(env) == ["tests/unit/sub/../test_x.py"]


# e. explicit files, a narrower directory and node ids pass
@needs_lockf
@pytest.mark.parametrize(
    "args",
    [
        ("tests/unit/test_x.py",),
        ("-q", "tests/unit/sub/"),
        ("tests/unit/analytics_agent",),
        ("-q", "-k", "foo", "tests/unit/test_x.py::test_one"),
        ("-p", "no:cacheprovider", "tests/unit/sub", "tests/unit/test_x.py"),
        ("backend/src/x_test.py",),
    ],
)
def test_e_files_narrow_dirs_and_node_ids_pass(tmp_path, env, args):
    cp = run(tmp_path, env, "pytest", *args)
    assert cp.returncode == 0, cp.stderr
    assert ran_with(env) == list(args)


# f. python -m pytest and env / perl prefixes are recognised
@pytest.mark.parametrize(
    "cmd",
    [
        ("python", "-m", "pytest", "-q"),
        ("python3", "-m", "pytest"),
        ("/some/venv/bin/python", "-m", "pytest", "-k", "foo"),
        ("env", "PYTHONPATH=backend/src", "pytest", "-q"),
        ("env", "A=1", "B=2", "python3", "-m", "pytest", "tests/"),
        ("perl", "-e", "alarm shift; exec @ARGV", "600", "pytest", "-q"),
        ("PYTHONPATH=x", "pytest"),
    ],
)
def test_f_python_m_and_prefixes_are_recognised(tmp_path, env, cmd):
    cp = run(tmp_path, env, *cmd)
    assert (cp.returncode, "REFUSED" in cp.stderr) == (2, True)
    assert_refused(cp, env)


@needs_lockf
def test_f_prefixed_run_with_a_file_passes(tmp_path, env):
    python = str(Path(env["PATH"].split(":")[0]) / "python")
    cp = run(tmp_path, env, "env", "A=1", python, "-m", "pytest", "tests/unit/test_x.py")
    assert cp.returncode == 0, cp.stderr
    assert ran_with(env) == ["-m", "pytest", "tests/unit/test_x.py"]


# g. vitest with no file is refused; with a file it passes
@pytest.mark.parametrize(
    "cmd",
    [
        ("vitest",),
        ("vitest", "run"),
        ("npx", "vitest", "run", "-t", "name"),
        ("pnpm", "vitest", "--reporter", "dot"),
        ("pnpm", "exec", "vitest", "run"),
    ],
)
def test_g_vitest_with_no_file_is_refused(tmp_path, env, cmd):
    cp = run(tmp_path, env, *cmd)
    assert (cp.returncode, "REFUSED" in cp.stderr) == (2, True)
    assert_refused(cp, env)


@needs_lockf
def test_g_vitest_with_a_file_passes(tmp_path, env):
    cp = run(tmp_path, env, "vitest", "run", "src/lib/x.test.ts")
    assert cp.returncode == 0, cp.stderr
    assert ran_with(env) == ["run", "src/lib/x.test.ts"]


# h. --full allows a whole-suite run (fake pytest)
@needs_lockf
def test_h_full_allows_a_whole_suite_run(tmp_path, env):
    cp = run(tmp_path, env, "pytest", "-q", "tests/", opts=("--full",))
    assert cp.returncode == 0, cp.stderr
    assert ran_with(env) == ["-q", "tests/"]


@needs_lockf
def test_h_other_commands_run_as_given(tmp_path, env):
    cp = run(tmp_path, env, "sh", "-c", "echo hello")
    assert (cp.returncode, cp.stdout.strip()) == (0, "hello")


# i. the wall cap kills from outside by process group; the lock is free right after
@needs_lockf
def test_i_cap_terminates_a_sleeping_child_and_frees_the_lock(tmp_path, env):
    pid_file = tmp_path / "child.pid"
    t0 = time.monotonic()
    cp = run(
        tmp_path, env, "sh", "-c", f"echo $$ > {pid_file}; exec sleep 60", opts=("--max-s", "2")
    )
    took = time.monotonic() - t0
    assert cp.returncode == 124, (cp.returncode, cp.stderr)
    assert 1.5 < took < 10, took
    assert "max-s" in cp.stderr or "cap" in cp.stderr
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)
    t1 = time.monotonic()
    again = run(tmp_path, env, "true")
    assert again.returncode == 0 and time.monotonic() - t1 < 5, again.stderr


@needs_lockf
def test_i_cap_kills_a_child_that_ignores_term(tmp_path, env):
    env["JULI_TESTLOCK_GRACE_S"] = "1"  # default 10 s; shortened so the test stays fast
    pid_file = tmp_path / "child.pid"
    t0 = time.monotonic()
    cp = run(
        tmp_path,
        env,
        "bash",
        "-c",
        f'trap "" TERM; echo $$ > {pid_file}; exec sleep 60',
        opts=("--max-s", "1"),
    )
    assert cp.returncode == 124, (cp.returncode, cp.stderr)
    assert time.monotonic() - t0 < 10
    assert "KILL" in cp.stderr
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)
    assert run(tmp_path, env, "true").returncode == 0


def test_i_cap_defaults_and_grace_are_in_the_script():
    text = SCRIPT.read_text()
    assert "MAX_S=900" in text and "GRACE_S:-10" in text
    code = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))
    assert "lockf -k" in code and "mapfile" not in code and "declare -A" not in code
    assert ",," not in code and "^^" not in code  # bash 3.2: no case-changing expansions


# j. the command's exit code passes through
@needs_lockf
def test_j_exit_code_passes_through(tmp_path, env):
    assert run(tmp_path, env, "sh", "-c", "exit 3").returncode == 3


# k. a holder note is written next to the lock while running and removed after
@needs_lockf
def test_k_holder_note_is_written_and_removed(tmp_path, env):
    note = tmp_path / "pytest.lock.holder"
    seen = tmp_path / "seen.txt"
    cp = run(tmp_path, env, "sh", "-c", f"cat {note} > {seen}")
    assert cp.returncode == 0, cp.stderr
    text = seen.read_text()
    assert "pid=" in text and f"cat {note}" in text
    assert not note.exists()


@needs_lockf
def test_k_a_waiting_run_names_the_holder(tmp_path, env):
    note = tmp_path / "pytest.lock.holder"
    lock = tmp_path / "pytest.lock"
    env["JULI_TESTLOCK_POLL_S"] = "1"
    first = subprocess.Popen(
        [str(SCRIPT), "--lock", str(lock), "--", "sleep", "3"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 10
        while not note.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert note.exists()
        cp = run(tmp_path, env, "true")
        assert cp.returncode == 0, cp.stderr
        assert "held by" in cp.stderr and "sleep 3" in cp.stderr and "pid=" in cp.stderr
    finally:
        first.wait(timeout=20)


# n. idle cap (GAP-prepush-hang): no output for --idle-s seconds = HUNG, killed by group, exit 124
@needs_lockf
def test_n_idle_cap_kills_a_silent_command_and_frees_the_lock(tmp_path, env):
    env["JULI_TESTLOCK_GRACE_S"] = "1"
    pid_file = tmp_path / "child.pid"
    t0 = time.monotonic()
    cp = run(
        tmp_path,
        env,
        "sh",
        "-c",
        f"echo last-words-before-the-hang; echo $$ > {pid_file}; exec sleep 30",
        opts=("--idle-s", "2"),
    )
    took = time.monotonic() - t0
    assert cp.returncode == 124, (cp.returncode, cp.stdout, cp.stderr)
    assert 1.5 < took < 12, took
    assert "testlock: HUNG: no output for 2 s" in cp.stderr
    assert "last-words-before-the-hang" in cp.stdout  # streamed to the caller as it was written
    hung_tail = cp.stderr.split("HUNG", 1)[1]
    assert "last-words-before-the-hang" in hung_tail  # and repeated in the HUNG tail
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)
    t1 = time.monotonic()
    again = run(tmp_path, env, "true")
    assert again.returncode == 0 and time.monotonic() - t1 < 5, again.stderr


@needs_lockf
def test_n_a_slow_but_live_command_is_not_killed(tmp_path, env):
    t0 = time.monotonic()
    cp = run(
        tmp_path,
        env,
        "sh",
        "-c",
        "for i in 1 2 3 4 5; do echo tick $i; sleep 1; done; echo err-line >&2",
        opts=("--idle-s", "2"),
    )
    assert cp.returncode == 0, (cp.returncode, cp.stderr)
    assert time.monotonic() - t0 > 4  # ran longer in total than the idle cap
    assert [ln for ln in cp.stdout.splitlines() if ln.startswith("tick")] == [
        f"tick {i}" for i in range(1, 6)
    ]
    assert "err-line" in cp.stderr and "err-line" not in cp.stdout  # stderr stays stderr
    assert "HUNG" not in cp.stderr


def test_n_idle_s_needs_whole_seconds(tmp_path, env):
    cp = run(tmp_path, env, "true", opts=("--idle-s", "1.5"))
    assert cp.returncode == 2
    assert "--idle-s" in cp.stderr


# o. nested: lockf is not reentrant; a run that already holds the lock must not wait for itself
@needs_lockf
def test_o_testlock_inside_testlock_on_the_same_lock_does_not_deadlock(tmp_path, env):
    lock = str(tmp_path / "pytest.lock")
    inner = [str(SCRIPT), "--lock", lock, "--wait-s", "3", "--"]
    cp = subprocess.run(
        [*inner[:-1], "--", *inner, "sh", "-c", 'echo inner-ran "$JULI_TESTLOCK_HELD"'],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert cp.returncode == 0, (cp.returncode, cp.stderr)
    assert "inner-ran" in cp.stdout
    assert lock.rsplit("/", 1)[1] in cp.stdout  # the marker names the held lock


@needs_lockf
def test_o_a_nested_testlock_still_applies_its_caps(tmp_path, env):
    env["JULI_TESTLOCK_GRACE_S"] = "1"
    lock = str(tmp_path / "pytest.lock")
    t0 = time.monotonic()
    cp = subprocess.run(
        [str(SCRIPT), "--lock", lock, "--", str(SCRIPT), "--lock", lock, "--wait-s", "3"]
        + ["--idle-s", "1", "--", "sleep", "30"],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert cp.returncode == 124, (cp.returncode, cp.stderr)
    assert "HUNG" in cp.stderr
    assert time.monotonic() - t0 < 12


@needs_lockf
def test_o_an_outer_raw_lockf_on_the_same_lock_is_detected(tmp_path, env):
    lock = str(tmp_path / "pytest.lock")
    cp = subprocess.run(
        ["lockf", "-k", "-t", "5", lock, str(SCRIPT), "--lock", lock, "--wait-s", "3"]
        + ["--", "echo", "under-raw-lockf"],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert cp.returncode == 0, (cp.returncode, cp.stderr)
    assert "under-raw-lockf" in cp.stdout


def _lock_is_busy(lock: str) -> bool:
    return subprocess.run(["lockf", "-k", "-s", "-t", "0", lock, "true"]).returncode == 75


# p. a stale JULI_TESTLOCK_HELD (inherited by a process outside the holder's command) is not
# trusted: such a run takes the lock like any other (F2, verify v1)
# own_group: this run IS in the marked process group, so only the "lock is busy" probe can tell
# that the marker is stale (the holder ended and left a process of its group behind).
@needs_lockf
@pytest.mark.parametrize("own_group", [False, True])
def test_p_a_stale_held_marker_on_a_free_lock_still_takes_the_lock(tmp_path, env, own_group):
    lock = str(tmp_path / "pytest.lock")
    note = tmp_path / "pytest.lock.holder"
    env["JULI_TESTLOCK_HELD"] = lock  # left over from an earlier run; nothing holds the lock
    env["JULI_TESTLOCK_HELD_PG"] = str(os.getpgrp()) if own_group else "1"
    env["JULI_TESTLOCK_HELD_PIDS"] = str(os.getpid())  # alive: only the busy probe can tell
    cp = run(
        tmp_path,
        env,
        "sh",
        "-c",
        f"lockf -k -s -t 0 {lock} true; echo probe=$?; cat {note}",
    )
    assert cp.returncode == 0, cp.stderr
    assert "probe=75" in cp.stdout  # the lock was held while the command ran
    assert "pid=" in cp.stdout  # by this run, which wrote the holder note


@needs_lockf
def test_p_a_stale_held_marker_waits_for_another_holder(tmp_path, env):
    lock = str(tmp_path / "pytest.lock")
    holder = subprocess.Popen(["lockf", "-k", lock, "sleep", "5"], start_new_session=True, env=env)
    try:
        deadline = time.monotonic() + 5
        while not _lock_is_busy(lock) and time.monotonic() < deadline:
            time.sleep(0.05)
        env["JULI_TESTLOCK_HELD"] = lock  # inherited from that holder's tree, then detached
        env["JULI_TESTLOCK_HELD_PG"] = str(holder.pid)  # its group; this run is not in it
        env["JULI_TESTLOCK_HELD_PIDS"] = str(holder.pid)  # alive: only the group check can tell
        env["JULI_TESTLOCK_POLL_S"] = "1"
        cp = run(tmp_path, env, "echo", "ran-while-held", opts=("--wait-s", "1"))
        assert cp.returncode == 75, (cp.returncode, cp.stdout, cp.stderr)
        assert "ran-while-held" not in cp.stdout
        assert "waiting for" in cp.stderr
    finally:
        holder.kill()
        holder.wait(timeout=10)


# q. the idle cap ends the whole process group, not only the command's own pid (F3, mutant m2)
@needs_lockf
def test_q_idle_cap_kills_a_grandchild_that_ignores_term(tmp_path, env):
    env["JULI_TESTLOCK_GRACE_S"] = "1"
    gc_file = tmp_path / "gc.pid"
    inner = f'trap "" TERM; echo $$ > {gc_file}; exec sleep 30'
    cp = run(
        tmp_path,
        env,
        "sh",
        "-c",
        f"sh -c '{inner}' & echo started; wait",
        opts=("--idle-s", "1"),
    )
    gc = int(gc_file.read_text())
    try:
        assert cp.returncode == 124, (cp.returncode, cp.stderr)
        assert "KILL to process group" in cp.stderr
        assert "left in the process group" not in cp.stderr  # the idle kill took the group itself
        with pytest.raises(ProcessLookupError):
            os.kill(gc, 0)
    finally:
        try:
            os.kill(gc, 9)
        except ProcessLookupError:
            pass


# r. the HELD path on its own: a nested run whose parent chain to the outer lockf is broken
# (orphaned by a subshell that exited) is found only by JULI_TESTLOCK_HELD, not by the
# ancestor walk (F3, mutant m3)
@needs_lockf
def test_r_a_nested_run_outside_the_ancestor_chain_is_trusted_by_held(tmp_path, env):
    lock = str(tmp_path / "pytest.lock")
    out = tmp_path / "nested.out"
    pid_file = tmp_path / "nested.pid"
    nested = f"{SCRIPT} --lock {lock} --wait-s 1 -- echo nested-ran; echo rc=$?"
    script = (
        f"( sh -c '{nested}' > {out} 2>&1 & echo $! > {pid_file} ); "
        f'while kill -0 "$(cat {pid_file})" 2>/dev/null; do sleep 0.1; done'
    )
    env["JULI_TESTLOCK_POLL_S"] = "1"
    cp = run(tmp_path, env, "sh", "-c", script)
    assert cp.returncode == 0, cp.stderr
    text = out.read_text()
    assert "nested-ran" in text and "rc=0" in text, text


# s. nothing the command started outlives the lock: a background process left in the command's
# process group is ended before testlock returns (what makes trusting HELD_PG safe, F2)
@needs_lockf
def test_s_a_process_left_in_the_group_is_ended_before_the_lock_is_released(tmp_path, env):
    env["JULI_TESTLOCK_GRACE_S"] = "1"
    pid_file = tmp_path / "bg.pid"
    t0 = time.monotonic()
    cp = run(
        tmp_path,
        env,
        "sh",
        "-c",
        f"sh -c 'trap \"\" TERM; exec sleep 30' >/dev/null 2>&1 & echo $! > {pid_file}",
    )
    bg = int(pid_file.read_text())
    try:
        assert cp.returncode == 0, cp.stderr
        assert "left in the process group" in cp.stderr and "KILL" in cp.stderr
        assert time.monotonic() - t0 < 15
        with pytest.raises(ProcessLookupError):
            os.kill(bg, 0)
        assert not _lock_is_busy(str(tmp_path / "pytest.lock"))
    finally:
        try:
            os.kill(bg, 9)
        except ProcessLookupError:
            pass


# t. the lock holder dies (a TaskStop KILLs the inner part, or its lockf is TERMed or KILLed):
# the command's group is ended at once, so it does not run on without the lock next to the
# next holder's run (R1, re-verify of 95e99d3ac)
_BEAT = (
    'echo "$JULI_TESTLOCK_HELD_PIDS" > {d}/pids.tmp; echo "$JULI_TESTLOCK_HELD_PG" > {d}/pg.tmp; '
    "mv {d}/pg.tmp {d}/pg; mv {d}/pids.tmp {d}/pids; {trap}"
    "while :; do perl -MTime::HiRes=time -e 'printf \"%.3f\\n\", time' >> {d}/beats; "
    "sleep 0.05; done"
)


def _start_holder(
    tmp_path: Path, env: dict[str, str], trap: str = ""
) -> tuple[subprocess.Popen, int, list[int]]:
    lock = tmp_path / "pytest.lock"
    script = _BEAT.format(d=tmp_path, trap=trap)
    # The child keeps its own copy of the stderr fd; ours is closed once it has started.
    with open(tmp_path / "holder.err", "w") as err:
        holder = subprocess.Popen(
            [str(SCRIPT), "--lock", str(lock), "--", "sh", "-c", script],
            cwd=REPO,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=err,
            start_new_session=True,
        )
    deadline = time.monotonic() + 10
    while not (tmp_path / "pids").exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    pids = [int(p) for p in (tmp_path / "pids").read_text().split()]
    return holder, int((tmp_path / "pg").read_text()), pids


def _group_alive(pg: int) -> bool:
    try:
        os.killpg(pg, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _stop(holder: subprocess.Popen, pg: int) -> None:
    for g in (pg, holder.pid):
        try:
            os.killpg(g, 9)
        except (ProcessLookupError, PermissionError):
            pass
    holder.wait(timeout=10)


@needs_lockf
@pytest.mark.parametrize(
    ("victim", "sig"),
    [("inner", 9), ("lockf", 15), ("lockf", 9)],
    ids=["inner-KILL", "lockf-TERM", "lockf-KILL"],
)
def test_t_holder_loss_ends_the_command_group_and_no_run_overlaps(tmp_path, env, victim, sig):
    env["JULI_TESTLOCK_GRACE_S"] = "1"
    holder, pg, pids = _start_holder(tmp_path, env)
    try:
        lockf_pid, inner_pid = pids  # the lockf that holds the lock, then the inner part
        time.sleep(0.3)  # the command is running and beating
        os.kill(inner_pid if victim == "inner" else lockf_pid, sig)
        t_kill = time.time()
        other = tmp_path / "other"
        e2 = {k: v for k, v in env.items() if not k.startswith("JULI_TESTLOCK_HELD")}
        second = subprocess.run(
            [str(SCRIPT), "--lock", str(tmp_path / "pytest.lock"), "--wait-s", "10", "--",
             "perl", "-MTime::HiRes=time", "-e",
             f'open(my $f, ">", "{other}"); printf $f "%.3f\\n", time; '
             f'select(undef, undef, undef, 1.0); printf $f "%.3f\\n", time'],
            cwd=REPO, env=e2, capture_output=True, text=True, timeout=30,
        )  # fmt: skip
        assert second.returncode == 0, second.stderr
        start, end = (float(x) for x in other.read_text().split())
        deadline = t_kill + 1 + 1.5  # grace + margin
        while _group_alive(pg) and time.time() < deadline:
            time.sleep(0.05)
        assert not _group_alive(pg), "the orphaned command group is still running"
        beats = [float(x) for x in (tmp_path / "beats").read_text().split()]
        # no overlap: the orphan's last beat comes before the second run started (0.2 s margin
        # for the watchdog's 0.05 s poll and a beat already in flight)
        assert max(beats) <= start + 0.2, (max(beats), start, end)
        assert "the lock is not held" in (tmp_path / "holder.err").read_text()
    finally:
        _stop(holder, pg)


@needs_lockf
def test_t_holder_loss_kills_a_command_that_ignores_term(tmp_path, env):
    env["JULI_TESTLOCK_GRACE_S"] = "1"
    holder, pg, pids = _start_holder(tmp_path, env, trap="trap '' TERM; ")
    try:
        time.sleep(0.3)
        os.kill(pids[1], 9)  # the inner part
        t_kill = time.monotonic()
        while _group_alive(pg) and time.monotonic() < t_kill + 1 + 1.5:
            time.sleep(0.05)
        assert not _group_alive(pg)
        err = (tmp_path / "holder.err").read_text()
        assert "the lock is not held" in err and "KILL to process group" in err, err
    finally:
        _stop(holder, pg)


# u. a nested run inside an orphan (its group, the marker, a busy lock held by ANOTHER session)
# does not trust HELD when a holder pid is dead; with live holder pids the same run is trusted
@needs_lockf
@pytest.mark.parametrize("holder_alive", [False, True])
def test_u_a_nested_run_in_an_orphan_does_not_trust_held(tmp_path, env, holder_alive):
    lock = str(tmp_path / "pytest.lock")
    other = subprocess.Popen(["lockf", "-k", lock, "sleep", "5"], start_new_session=True, env=env)
    try:
        deadline = time.monotonic() + 5
        while not _lock_is_busy(lock) and time.monotonic() < deadline:
            time.sleep(0.05)
        dead = subprocess.Popen(["true"])
        dead.wait()
        env["JULI_TESTLOCK_HELD"] = lock
        env["JULI_TESTLOCK_HELD_PG"] = str(os.getpgrp())  # this run IS in the marked group
        env["JULI_TESTLOCK_HELD_PIDS"] = f"{other.pid} {os.getpid() if holder_alive else dead.pid}"
        env["JULI_TESTLOCK_POLL_S"] = "1"
        cp = run(tmp_path, env, "echo", "nested-ran", opts=("--wait-s", "1"))
        if holder_alive:
            assert cp.returncode == 0 and "nested-ran" in cp.stdout, (cp.returncode, cp.stderr)
        else:
            assert cp.returncode == 75, (cp.returncode, cp.stdout, cp.stderr)
            assert "nested-ran" not in cp.stdout and "waiting for" in cp.stderr
    finally:
        other.kill()
        other.wait(timeout=10)
