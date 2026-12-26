"""No pipeline tool carries a fixed home path in its code (DEBT-harness-repo-args).

The tools must run from any checkout and, after the repo split, from another repo. A worktree
finds the main checkout through git (`--git-common-dir`), the workspace through `Path.home()`
or `JULI_WORK_DIR`. Comments, docs, logs and the local-folder map are not code and are left.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HOME_PATH = re.compile(r"/Users/[A-Za-z0-9._-]+/|/home/[A-Za-z0-9._-]+/")


def _tool_files() -> list[Path]:
    out = subprocess.run(
        ["git", "-C", str(REPO), "ls-files", "fasttrack"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split("\n")
    return [REPO / p for p in out if p.endswith((".py", ".sh")) and (REPO / p).is_file()]


def _code_lines(path: Path) -> list[tuple[int, str]]:
    lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    return [(n, ln) for n, ln in enumerate(lines, 1) if not ln.lstrip().startswith("#")]


def test_the_scan_covers_the_tools() -> None:
    names = {p.name for p in _tool_files()}
    assert {"state.py", "predeploy.sh", "tag-deploy.sh", "pg-test.sh", "metric_diff.py"} <= names
    assert len(names) > 20


def test_no_tool_has_a_fixed_home_path_in_its_code() -> None:
    hits = [
        f"{path.relative_to(REPO)}:{n}: {line.strip()[:120]}"
        for path in _tool_files()
        for n, line in _code_lines(path)
        if HOME_PATH.search(line)
    ]
    assert hits == []


def test_the_shell_tools_find_the_main_checkout_through_git() -> None:
    for rel in (
        "fasttrack/predeploy.sh",
        "fasttrack/bin/pg-test.sh",
        "fasttrack/bin/tag-deploy.sh",
    ):
        text = (REPO / rel).read_text(encoding="utf-8")
        assert "--git-common-dir" in text, rel
        assert (
            '"${MAIN_ROOT}/.venv/bin/python"' in text or "${MAIN_ROOT}/.venv/bin/python}" in text
        ), rel
