"""The no-database suite runs the same test folders in every gate, and no folder is left out.

The full gate, the deploy and the local predeploy each build their file list with one
``find <dirs> -type f -name 'test_*.py'``. A folder missing from that list runs only when a PR
changes one of its files (GAP-web-owned-tests-not-in-gate: tests/web_owned sat outside it while its
README said every gate collected it). This pins the three lists together and makes every top-level
``tests/`` folder that holds test files either listed or named below with the job that runs it.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
LISTS = (
    ".github/workflows/fasttrack-gate.yml",
    ".github/workflows/fasttrack-deploy.yml",
    "fasttrack/predeploy.sh",
)
_FIND = re.compile(r"find ((?:tests/[a-z_]+ )+)-type f -name 'test_\*\.py'")

#: test folders outside the no-database list, each with the job that runs it
ELSEWHERE = {
    "tests/integration": "fasttrack/check.sh's Postgres shards (isolation, migrations, app role)",
}


def _dirs(path: str) -> list[str]:
    found = _FIND.findall((REPO / path).read_text(encoding="utf-8"))
    assert len(found) == 1, f"{path}: expected one test-file find, found {len(found)}"
    return found[0].split()


def test_every_gate_lists_the_same_test_folders():
    lists = {path: _dirs(path) for path in LISTS}
    first = lists[LISTS[0]]
    assert all(dirs == first for dirs in lists.values()), lists


def test_every_test_folder_is_listed_or_named_with_its_job():
    listed = set(_dirs(LISTS[0]))
    holding = {
        f"tests/{d.name}"
        for d in (REPO / "tests").iterdir()
        if d.is_dir() and any(d.rglob("test_*.py"))
    }
    missing = holding - listed - set(ELSEWHERE)
    assert not missing, f"test folders no gate runs as a whole: {sorted(missing)}"
    assert listed <= holding, f"listed folders without tests: {sorted(listed - holding)}"


def test_web_owned_is_in_the_list():
    assert "tests/web_owned" in _dirs(LISTS[0])


def test_the_pattern_refuses_a_list_it_cannot_read():
    assert _FIND.findall("find tests/unit -type d") == []
    assert _FIND.findall("find tests/unit tests/web_owned -type f -name 'test_*.py'") == [
        "tests/unit tests/web_owned "
    ]
