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
import subprocess
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "fasttrack" / "bin" / "testlock.sh"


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


def test_l1_a_dot_segment_path_to_a_narrow_target_passes(tmp_path, env):
    cp = run(tmp_path, env, "pytest", "tests/unit/sub/../test_x.py")
    assert cp.returncode == 0, cp.stderr
    assert ran_with(env) == ["tests/unit/sub/../test_x.py"]


# e. explicit files, a narrower directory and node ids pass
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


def test_g_vitest_with_a_file_passes(tmp_path, env):
    cp = run(tmp_path, env, "vitest", "run", "src/lib/x.test.ts")
    assert cp.returncode == 0, cp.stderr
    assert ran_with(env) == ["run", "src/lib/x.test.ts"]


# h. --full allows a whole-suite run (fake pytest)
def test_h_full_allows_a_whole_suite_run(tmp_path, env):
    cp = run(tmp_path, env, "pytest", "-q", "tests/", opts=("--full",))
    assert cp.returncode == 0, cp.stderr
    assert ran_with(env) == ["-q", "tests/"]


def test_h_other_commands_run_as_given(tmp_path, env):
    cp = run(tmp_path, env, "sh", "-c", "echo hello")
    assert (cp.returncode, cp.stdout.strip()) == (0, "hello")


# i. the wall cap kills from outside by process group; the lock is free right after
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
def test_j_exit_code_passes_through(tmp_path, env):
    assert run(tmp_path, env, "sh", "-c", "exit 3").returncode == 3


# k. a holder note is written next to the lock while running and removed after
def test_k_holder_note_is_written_and_removed(tmp_path, env):
    note = tmp_path / "pytest.lock.holder"
    seen = tmp_path / "seen.txt"
    cp = run(tmp_path, env, "sh", "-c", f"cat {note} > {seen}")
    assert cp.returncode == 0, cp.stderr
    text = seen.read_text()
    assert "pid=" in text and f"cat {note}" in text
    assert not note.exists()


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
