"""CF-1: fasttrack/bin/prepush.sh fails on a stale pin and prints the regenerate command.

Each case builds a tiny temp repo that holds a copy of the script plus stub generators, so the
exit code and the hint are the script's own behaviour (no full suite, no network).
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "fasttrack" / "bin" / "prepush.sh"
TESTLOCK = REPO / "fasttrack" / "bin" / "testlock.sh"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _run(
    root: Path, only: str, *extra: str, env_extra: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(root / "fasttrack/bin/prepush.sh"), "--only", only, *extra],
        cwd=root,
        capture_output=True,
        text=True,
        env={
            "PATH": "/usr/bin:/bin",
            "PYTHON": sys.executable,
            "HOME": str(root),
            "TMPDIR": str(root),
            "JULI_WORK_DIR": str(root / "work"),  # never the shared workspace test lock
            **(env_extra or {}),
        },
        timeout=120,
        check=False,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    dest = tmp_path / "fasttrack" / "bin" / "prepush.sh"
    dest.parent.mkdir(parents=True)
    shutil.copy(SCRIPT, dest)
    shutil.copy(TESTLOCK, dest.parent / "testlock.sh")
    return tmp_path


def _contracts_stub(root: Path, stale: bool) -> None:
    body = (
        "import sys\n"
        f"stale = {stale}\n"
        "if '--check' in sys.argv and stale:\n"
        "    print('stale: contracts/x.json')\n"
        "    raise SystemExit(1)\n"
    )
    _write(root / "scripts/contracts/generate.py", body)


def test_a_stale_contract_exits_nonzero_with_the_regenerate_command(repo: Path) -> None:
    _contracts_stub(repo, stale=True)
    done = _run(repo, "contracts")
    assert done.returncode == 1
    assert "HINT: fix with: python scripts/contracts/generate.py" in done.stdout
    assert "contracts   FAIL" in done.stdout


def test_a_fresh_contract_passes(repo: Path) -> None:
    _contracts_stub(repo, stale=False)
    done = _run(repo, "contracts")
    assert done.returncode == 0
    assert "contracts   PASS" in done.stdout
    assert "HINT" not in done.stdout


def test_a_stale_architecture_render_is_caught(repo: Path) -> None:
    gen = repo / "docs/architecture/generated"
    _write(gen / "architecture.json", '{"counts": 1}\n')
    _write(gen / "index.html", "<html>old</html>")
    _write(repo / "scripts/arch/extract.py", _ARCH_EXTRACT)
    _write(repo / "scripts/arch/render.py", _ARCH_RENDER)
    done = _run(repo, "arch")
    assert done.returncode == 1
    assert "python scripts/arch/extract.py && python scripts/arch/render.py" in done.stdout


def test_a_fresh_architecture_render_passes(repo: Path) -> None:
    gen = repo / "docs/architecture/generated"
    _write(gen / "architecture.json", '{"counts": 2}\n')
    _write(gen / "index.html", "<html>2</html>")
    _write(repo / "scripts/arch/extract.py", _ARCH_EXTRACT)
    _write(repo / "scripts/arch/render.py", _ARCH_RENDER)
    done = _run(repo, "arch")
    assert done.returncode == 0
    assert "arch        PASS" in done.stdout


def test_a_drifted_ratchet_baseline_is_caught_with_the_tighten_command(repo: Path) -> None:
    _write(repo / "eval/__init__.py", "")
    _write(repo / "eval/ratchets.py", "raise SystemExit(1)\n")
    done = _run(repo, "ratchets")
    assert done.returncode == 1
    assert "python -m eval.ratchets tighten --write" in done.stdout


def test_a_failing_guard_test_fails_the_script_and_a_passing_one_does_not(repo: Path) -> None:
    _write(repo / "tests/test_ok.py", "def test_ok():\n    assert 1 + 1 == 2\n")
    _write(repo / "tests/test_bad.py", "def test_bad():\n    assert 1 + 1 == 3\n")
    _write(repo / "fasttrack/guard_tests.txt", "# comment\ntests/test_ok.py\n")
    green = _run(repo, "guards")
    assert green.returncode == 0
    assert "guards      PASS" in green.stdout
    _write(repo / "fasttrack/guard_tests.txt", "# comment\ntests/test_ok.py\ntests/test_bad.py\n")
    red = _run(repo, "guards")
    assert red.returncode == 1
    assert "guards      FAIL" in red.stdout


def test_an_empty_guard_list_is_a_failure_not_a_pass(repo: Path) -> None:
    _write(repo / "fasttrack/guard_tests.txt", "# nothing listed\n")
    done = _run(repo, "guards")
    assert done.returncode == 1
    assert "0 tests is a failure" in done.stdout


def test_a_skipped_guard_is_a_failure_except_for_a_missing_database(repo: Path) -> None:
    _write(
        repo / "tests/test_skip.py",
        "import pytest\n\n\ndef test_a():\n    assert True\n\n\n"
        "def test_b():\n    pytest.skip('the base ref is not fetched')\n",
    )
    _write(repo / "fasttrack/guard_tests.txt", "tests/test_skip.py\n")
    assert _run(repo, "guards").returncode == 1
    _write(
        repo / "tests/test_skip.py",
        "import pytest\n\n\ndef test_a():\n    assert True\n\n\n"
        "def test_b():\n    pytest.skip('DATABASE_URL is not set')\n",
    )
    assert _run(repo, "guards").returncode == 0


def test_guards_run_in_parallel_with_xdist_and_serial_turns_it_off(repo: Path) -> None:
    pytest.importorskip("xdist")
    _write(repo / "tests/test_a.py", "def test_a():\n    assert True\n")
    _write(repo / "tests/test_b.py", "def test_b():\n    assert True\n")
    _write(repo / "fasttrack/guard_tests.txt", "tests/test_a.py\ntests/test_b.py\n")
    fast = _run(repo, "guards", "--jobs", "2")
    assert fast.returncode == 0
    assert "pytest-xdist, 2 workers" in fast.stdout
    assert "2 passed" in fast.stdout
    slow = _run(repo, "guards", "--serial")
    assert slow.returncode == 0
    assert "guards: serial (one process)" in slow.stdout
    assert "2 passed" in slow.stdout


def test_the_safeties_still_hold_under_xdist(repo: Path) -> None:
    pytest.importorskip("xdist")
    _write(repo / "tests/test_ok.py", "def test_ok():\n    assert True\n")
    _write(repo / "tests/test_bad.py", "def test_bad():\n    assert 1 == 2\n")
    _write(
        repo / "tests/test_skip.py",
        "import pytest\n\n\ndef test_s():\n    pytest.skip('the base ref is not fetched')\n",
    )
    _write(
        repo / "tests/test_db.py",
        "import pytest\n\n\ndef test_d():\n    pytest.skip('DATABASE_URL is not set')\n",
    )
    _write(repo / "fasttrack/guard_tests.txt", "tests/test_ok.py\ntests/test_bad.py\n")
    assert _run(repo, "guards", "--jobs", "2").returncode == 1
    _write(repo / "fasttrack/guard_tests.txt", "tests/test_ok.py\ntests/test_skip.py\n")
    skipped = _run(repo, "guards", "--jobs", "2")
    assert skipped.returncode == 1
    assert "a guard test skipped" in skipped.stdout
    _write(repo / "fasttrack/guard_tests.txt", "tests/test_ok.py\ntests/test_db.py\n")
    assert _run(repo, "guards", "--jobs", "2").returncode == 0
    _write(repo / "fasttrack/guard_tests.txt", "# empty\n")
    assert _run(repo, "guards", "--jobs", "2").returncode == 1


def test_the_guard_list_can_come_from_another_path(repo: Path) -> None:
    _write(repo / "tests/test_x.py", "def test_x():\n    assert True\n")
    other = repo / "elsewhere" / "list.txt"
    _write(other, "tests/test_x.py\n")
    done = _run(repo, "guards", "--guards", str(other), "--serial")
    assert done.returncode == 0
    assert "1 passed" in done.stdout


def test_a_serial_tail_test_runs_alone_after_the_parallel_pass(repo: Path) -> None:
    pytest.importorskip("xdist")
    _write(
        repo / "tests/test_a.py",
        "def test_a():\n    assert True\n\n\ndef test_t():\n    assert True\n",
    )
    _write(repo / "fasttrack/guard_tests.txt", "tests/test_a.py\n")
    _write(repo / "fasttrack/guard_serial_tests.txt", "tests/test_a.py::test_t\n")
    done = _run(repo, "guards", "--jobs", "2")
    assert done.returncode == 0
    assert "serial tail (1 test(s)" in done.stdout
    assert "1 passed" in done.stdout
    _write(
        repo / "tests/test_a.py",
        "def test_a():\n    assert True\n\n\ndef test_t():\n    assert 1 == 2\n",
    )
    assert _run(repo, "guards", "--jobs", "2").returncode == 1


def test_a_database_skip_is_tolerated_only_when_it_says_the_url_is_not_set(repo: Path) -> None:
    """Same rule as fasttrack-pr.yml: only a 'DATABASE_URL is not set' skip passes."""
    _write(repo / "fasttrack/guard_tests.txt", "tests/test_pg.py\n")
    body = (
        "import pytest\n\n\ndef test_a():\n    assert True\n\n\n"
        "def test_b():\n    pytest.skip({!r})\n"
    )
    for reason, code in (
        ("DATABASE_URL points at a non-disposable database", 1),
        ("needs a reachable Postgres DATABASE_URL", 1),
        ("DATABASE_URL is not set to a reachable Postgres instance", 0),
    ):
        _write(repo / "tests/test_pg.py", body.format(reason))
        assert _run(repo, "guards", "--serial").returncode == code, reason


def _db_repo(
    repo: Path, db_body: str, plain_body: str = "def test_p():\n    assert True\n"
) -> None:
    _write(repo / "tests/test_db.py", db_body)
    _write(repo / "tests/test_plain.py", plain_body)
    _write(repo / "fasttrack/guard_tests.txt", "tests/test_plain.py\ntests/test_db.py\n")
    _write(repo / "fasttrack/guard_db_tests.txt", "tests/test_db.py\n")


_DB_FAILS = "def test_d1():\n    assert False\n\n\ndef test_d2():\n    assert False\n"


def test_without_a_database_the_db_guards_are_not_run_and_one_note_says_so(repo: Path) -> None:
    _db_repo(repo, _DB_FAILS)
    done = _run(repo, "guards", "--serial")
    assert done.returncode == 0
    assert (
        "NOTE: 2 database guards not run locally (no DATABASE_URL); the fast check runs them"
        in done.stdout
    )
    assert "1 passed" in done.stdout


def test_without_a_database_an_unexpected_skip_in_a_guard_that_runs_still_fails(
    repo: Path,
) -> None:
    _db_repo(
        repo,
        _DB_FAILS,
        "import pytest\n\n\ndef test_p():\n    assert True\n\n\n"
        "def test_q():\n    pytest.skip('base ref missing')\n",
    )
    assert _run(repo, "guards", "--serial").returncode == 1


def test_with_a_database_the_db_guards_run_in_a_serial_tail_after_the_parallel_pass(
    repo: Path,
) -> None:
    pytest.importorskip("xdist")
    _db_repo(
        repo,
        "import os\n\n\ndef test_d1():\n    assert os.environ['DATABASE_URL']\n\n\n"
        "def test_d2():\n    assert os.environ['DATABASE_URL']\n",
        "import os\n\n\ndef test_p():\n    assert 'DATABASE_URL' not in os.environ\n",
    )
    done = _run(repo, "guards", "--jobs", "2", env_extra={"DATABASE_URL": "postgresql://x/y"})
    assert done.returncode == 0
    assert "serial tail (1 test(s)" in done.stdout
    assert "NOTE:" not in done.stdout
    assert "1 passed" in done.stdout and "2 passed" in done.stdout


def test_with_a_database_a_failing_or_unexpectedly_skipped_db_guard_still_fails(
    repo: Path,
) -> None:
    env = {"DATABASE_URL": "postgresql://x/y"}
    _db_repo(repo, _DB_FAILS)
    assert _run(repo, "guards", "--serial", env_extra=env).returncode == 1
    _db_repo(
        repo,
        "import pytest\n\n\ndef test_d1():\n    assert True\n\n\n"
        "def test_d2():\n    pytest.skip('DATABASE_URL points at a non-disposable database')\n",
    )
    assert _run(repo, "guards", "--serial", env_extra=env).returncode == 1


# GAP-prepush-hang: a guard step that stops printing is killed by testlock's idle cap, recorded
# FAIL with HUNG and the last test, and the script exits nonzero within the cap (not a hang).
# The caps come from testlock.sh, which needs lockf(1) (macOS); without it steps run directly.
needs_lockf = pytest.mark.skipif(shutil.which("lockf") is None, reason="needs lockf(1) (macOS)")
_HANG = {"PREPUSH_IDLE_S": "2", "PREPUSH_STEP_MAX_S": "60", "JULI_TESTLOCK_GRACE_S": "1"}

# R2 (re-verify of 95e99d3ac): a real pytest can take longer to start than the 2 s idle cap (an
# anaconda python with many plugins: 6.4 s of silence), so the idle tests never run a real
# pytest. PYTHON is a /bin/sh stand-in: `-m pytest` runs a scenario script whose timing the test
# sets (a `pytest -v` shaped stream); anything else (`--version`, `-c`) goes to the real python,
# outside the idle cap.
_HUNG_PYTEST = (
    'echo "tests/test_hang.py::test_fine PASSED"\n'
    'printf "tests/test_hang.py::test_sleeps_forever "\n'
    "exec sleep 30\n"
)
_SLOW_PYTEST = (
    'for i in 0 1 2 3; do sleep 1; echo "tests/test_slow.py::test_slow_$i PASSED"; done\n'
    'echo "4 passed in 4.01s"\n'
)
_PLAIN_PYTEST = 'echo "tests/test_plain.py::test_p PASSED"\necho "1 passed in 0.01s"\n'


def _fake_python(repo: Path, scenario: str) -> dict[str, str]:
    fake = repo / "fakebin" / "python"
    _write(
        fake,
        "#!/bin/sh\n"
        'if [ "$1" = -m ] && [ "$2" = pytest ]; then\n'
        "  shift 2\n"
        '  case " $* " in *" --collect-only "*)\n'  # the database-guard count: two node ids
        '    echo "tests/test_db.py::test_d1"; echo "tests/test_db.py::test_d2"; exit 0 ;;\n'
        "  esac\n"
        '  exec /bin/sh "$FAKE_PYTEST" "$@"\n'
        "fi\n"
        'exec "$REAL_PYTHON" "$@"\n',
    )
    fake.chmod(0o755)
    _write(repo / "fakebin" / "pytest.sh", scenario)
    return {
        "PYTHON": str(fake),
        "REAL_PYTHON": sys.executable,
        "FAKE_PYTEST": str(repo / "fakebin" / "pytest.sh"),
    }


@needs_lockf
def test_a_hung_guard_step_is_recorded_fail_hung_with_the_last_test(repo: Path) -> None:
    _write(
        repo / "tests/test_hang.py",
        "import time\n\n\ndef test_fine():\n    assert True\n\n\n"
        "def test_sleeps_forever():\n    time.sleep(30)\n",
    )
    _write(repo / "fasttrack/guard_tests.txt", "tests/test_hang.py\n")
    t0 = time.monotonic()
    done = _run(repo, "guards", "--serial", env_extra={**_HANG, **_fake_python(repo, _HUNG_PYTEST)})
    took = time.monotonic() - t0
    assert done.returncode == 1, done.stdout
    assert took < 20, took
    assert "guards      FAIL" in done.stdout
    assert "HUNG" in done.stdout
    assert "test_sleeps_forever" in done.stdout.split(">>> guards: FAIL", 1)[1]


def test_a_slow_but_live_guard_step_is_not_killed(repo: Path) -> None:
    body = "".join(f"\n\ndef test_slow_{i}():\n    time.sleep(1)\n" for i in range(4))
    _write(repo / "tests/test_slow.py", "import time\n" + body)
    _write(repo / "fasttrack/guard_tests.txt", "tests/test_slow.py\n")
    done = _run(repo, "guards", "--serial", env_extra={**_HANG, **_fake_python(repo, _SLOW_PYTEST)})
    assert done.returncode == 0, done.stdout
    assert "guards      PASS" in done.stdout
    assert "4 passed" in done.stdout
    assert "HUNG" not in done.stdout


@needs_lockf
def test_prepush_under_an_outer_lockf_on_the_same_lock_does_not_deadlock(repo: Path) -> None:
    _write(repo / "tests/test_ok.py", "def test_ok():\n    assert True\n")
    _write(repo / "fasttrack/guard_tests.txt", "tests/test_ok.py\n")
    lock = repo / "work" / "_tools" / "pytest.lock"
    lock.parent.mkdir(parents=True)
    done = subprocess.run(
        ["lockf", "-k", "-t", "5", str(lock), "bash", str(repo / "fasttrack/bin/prepush.sh")]
        + ["--only", "guards", "--serial"],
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
        },
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert "guards      PASS" in done.stdout


def _under_outer_lockf(repo: Path, fake: dict[str, str]) -> subprocess.CompletedProcess[str]:
    lock = repo / "work" / "_tools" / "pytest.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        ["lockf", "-k", "-t", "5", str(lock), "bash", str(repo / "fasttrack/bin/prepush.sh")]
        + ["--only", "guards", "--serial"],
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
            **_HANG,
            **fake,
        },
        timeout=60,
        check=False,
    )


# F1 (verify v1): testlock's own lines (the outer-lockf note, a waiting line) come before the
# test output; the HUNG record must still name the last test, not "unknown".
@needs_lockf
def test_a_hung_step_after_a_testlock_line_still_names_the_last_test(repo: Path) -> None:
    _write(
        repo / "tests/test_hang.py",
        "import time\n\n\ndef test_fine():\n    assert True\n\n\n"
        "def test_sleeps_forever():\n    time.sleep(30)\n",
    )
    _write(repo / "fasttrack/guard_tests.txt", "tests/test_hang.py\n")
    done = _under_outer_lockf(repo, _fake_python(repo, _HUNG_PYTEST))
    assert done.returncode == 1, (done.stdout, done.stderr)
    record = done.stdout.split(">>> guards: FAIL", 1)[1].splitlines()[0]
    assert "last test seen: tests/test_hang.py::test_sleeps_forever" in record, record


# F6 (verify v1): the database-guard collect step runs under the lock too; a wait for the lock
# must be visible, not swallowed with the collect output.
@needs_lockf
def test_the_db_guard_collect_step_shows_the_testlock_lines(repo: Path) -> None:
    _db_repo(repo, _DB_FAILS)
    done = _under_outer_lockf(repo, _fake_python(repo, _PLAIN_PYTEST))
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert "NOTE: 2 database guards not run locally" in done.stdout
    lines = [ln for ln in done.stderr.splitlines() if ln.startswith("testlock: ")]
    # the collect step's line; the guards pass keeps its testlock lines in its own output file
    assert len(lines) == 1 and "outer lockf" in lines[0], done.stderr


def test_the_step_caps_have_loaded_machine_defaults() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert "PREPUSH_IDLE_S:-600" in text
    assert "PREPUSH_STEP_MAX_S:-1800" in text
    assert "testlock.sh" in text


def test_the_real_script_reads_the_guard_list_instead_of_copying_it() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert "fasttrack/guard_tests.txt" in text
    assert "tests/unit/test_ratchets.py" not in text


_ARCH_EXTRACT = (
    "import argparse, json\n"
    "ap = argparse.ArgumentParser()\n"
    "ap.add_argument('--out')\n"
    "a = ap.parse_args()\n"
    "open(a.out, 'w').write(json.dumps({'counts': 2}) + '\\n')\n"
)
_ARCH_RENDER = (
    "import argparse, json\n"
    "ap = argparse.ArgumentParser()\n"
    "ap.add_argument('--in', dest='src')\n"
    "ap.add_argument('--out')\n"
    "a = ap.parse_args()\n"
    "n = json.load(open(a.src))['counts']\n"
    "open(a.out, 'w').write(f'<html>{n}</html>')\n"
)
