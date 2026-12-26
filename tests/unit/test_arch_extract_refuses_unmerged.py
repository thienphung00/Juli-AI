"""scripts/arch/extract.py refuses to run while the index has unmerged entries.

DEBT-arch-extract-misses: during a merge the tracked files carry conflict markers. A file that
does not parse is skipped without a word, so the map came out smaller and still looked valid.
"""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


def _load_extract():
    spec = importlib.util.spec_from_file_location("arch_extract", REPO / "scripts/arch/extract.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        capture_output=True,
        text=True,
        check=check,
    )


def _repo_with_a_conflict(root: Path) -> None:
    _git(root, "init", "-q", "-b", "trunk")
    (root / "a.py").write_text("x = 1\n", encoding="utf-8")
    _git(root, "add", "a.py")
    _git(root, "commit", "-q", "--no-verify", "-m", "base")
    _git(root, "checkout", "-q", "-b", "side")
    (root / "a.py").write_text("x = 2\n", encoding="utf-8")
    _git(root, "commit", "-q", "--no-verify", "-am", "side")
    _git(root, "checkout", "-q", "trunk")
    (root / "a.py").write_text("x = 3\n", encoding="utf-8")
    _git(root, "commit", "-q", "--no-verify", "-am", "trunk")
    merge = _git(root, "merge", "--no-edit", "side", check=False)
    assert merge.returncode != 0, "the fixture must leave a conflict"


def test_extract_refuses_an_index_with_unmerged_entries(tmp_path: Path) -> None:
    _repo_with_a_conflict(tmp_path)
    assert _git(tmp_path, "ls-files", "--unmerged").stdout.strip()
    with pytest.raises(SystemExit) as stop:
        _load_extract().extract(tmp_path)
    message = str(stop.value)
    assert "1 unmerged path(s)" in message
    assert "a.py" in message


def test_the_refusal_comes_before_the_config_is_read(tmp_path: Path) -> None:
    # No architecture.toml in the fixture: a FileNotFoundError here would mean the check moved
    # behind the config read and a conflicted architecture.toml could hide it.
    _repo_with_a_conflict(tmp_path)
    with pytest.raises(SystemExit) as stop:
        _load_extract().extract(tmp_path)
    assert "unmerged" in str(stop.value)


def test_a_clean_index_gets_past_the_check(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q", "-b", "trunk")
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    _git(tmp_path, "add", "a.py")
    with pytest.raises(FileNotFoundError) as missing:  # read after the check
        _load_extract().extract(tmp_path)
    assert "architecture.toml" in str(missing.value)
