"""No tracked file or path carries a name from the local public-repo names list (D340).

The repo is public. The names are kept outside it; only their sha256 hashes are committed
(``tests/fixtures/public_repo_name_hashes.txt``). See ``tests/support/public_repo_names.py``
for how text is tokenized, including the accepted blind spot: a name glued into an
all-lowercase compound with no word boundary is not caught.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.support import public_repo_names as names

PLANTED = "zebrafinch"


def _git_repo_with(tmp_path: Path, files: dict[str, str]) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for rel, body in files.items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    return tmp_path


def test_the_hash_list_is_not_empty_and_holds_only_sha256_hex():
    hashes = names.load_hashes()
    assert len(hashes) >= 1
    assert all(len(h) == 64 and set(h) <= set("0123456789abcdef") for h in hashes)


def test_tokens_split_on_separators_camel_case_and_digits():
    assert names.tokens("run_zebrafinch_poll") >= {"run", "zebrafinch", "poll"}
    assert names.tokens("ZebrafinchPollConfig") >= {"zebrafinch", "poll", "config"}
    assert names.tokens("ZEBRAFINCH02-450") >= {"zebrafinch", "02", "450"}
    assert names.tokens("out/zebrafinch-kpi.md") >= {"out", "zebrafinch", "kpi", "md"}
    assert "zebrafinch" not in names.tokens("xyzzebrafinchabc")  # the accepted blind spot


def test_a_planted_hashed_word_is_caught_in_content_and_in_a_path(tmp_path):
    repo = _git_repo_with(
        tmp_path,
        {
            "docs/clean.md": "nothing to see\n",
            "docs/note.md": "line one\nthe ZebrafinchPollConfig class\n",
            "scripts/zebrafinch_report.py": "x = 1\n",
            "blob.bin": "zebrafinch\0binary",
        },
    )
    hashes = frozenset({names.sha(PLANTED)})

    hits = names.find_hits(names.tracked_paths(repo), hashes, root=repo)

    assert hits == ["docs/note.md:2", "scripts/zebrafinch_report.py"]


# Runtime data matched against client sheets, left as is until the owner decides (W51 N1g):
# one old-format column header alias in a backend importer and the one test that uses it.
# Matched by their file:line, so the names stay out of this file.
_RUNTIME_DATA_ALLOWLIST = (
    "backend/src/juli_backend/services/" + "planned_changes/rows.py:66",
    "tests/unit/" + "test_planned_changes.py:112",
)


# Reads every tracked file (thousands): about 20 s alone, past the 30 s default on a loaded -n 4
# worker (CL-flake-chat-cards-daily-path, same cause: a fixed budget under load).
@pytest.mark.timeout(180)
def test_the_tracked_tree_carries_no_listed_name():
    hits = [
        h
        for h in names.find_hits(names.tracked_paths(), names.load_hashes())
        if h not in _RUNTIME_DATA_ALLOWLIST
    ]

    assert hits == [], (
        "public-repo name found (replace with client shop A / client_shop_a):\n" + "\n".join(hits)
    )
