"""Delta ratchets (CF-3): a pin is counted against the PR's own merge base."""

from __future__ import annotations

import subprocess
import warnings
from pathlib import Path

import pytest

from eval import quality_detectors as qd
from eval.ratchet_base import (
    RatchetHint,
    base_tree,
    judge,
    judge_mapping,
    resolve_merge_base,
)


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True)
    return done.stdout


def _repo(root: Path) -> str:
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.invalid")
    _git(root, "config", "user.name", "t")
    (root / "tests").mkdir()
    (root / "tests" / "test_base.py").write_text("def test_ok():\n    assert 1 + 1 == 2\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")
    return _git(root, "rev-parse", "HEAD").strip()


def _commit_file(root: Path, rel: str, body: str) -> None:
    (root / rel).write_text(body)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", rel)


def test_a_pr_that_adds_one_fails_even_below_the_pin() -> None:
    verdict = judge(21, 27, 20, what="count")
    assert verdict.ok is False
    assert "raised it" in verdict.message


def test_a_tip_that_rose_with_a_pr_adding_none_passes() -> None:
    # the tip went 27 -> 28 through another PR; this PR's base already has 28 and adds nothing
    assert judge(28, 27, 28, what="count").ok is True
    assert judge_mapping({"a.py": 2}, {"a.py": 1}, {"a.py": 2}, what="m").ok is True


def test_a_pr_adding_to_a_file_over_a_risen_tip_still_fails() -> None:
    verdict = judge_mapping({"a.py": 3}, {"a.py": 1}, {"a.py": 2}, what="m")
    assert verdict.ok is False
    assert "'a.py': (3, 2)" in verdict.message


def test_a_pr_that_lowers_the_count_passes_with_the_hint() -> None:
    verdict = judge(25, 27, 27, what="count", lower_to="(PIN in x.py)")
    assert verdict.ok is True
    assert verdict.hint == "count fell to 25 (pin 27): lower the pin to 25. (PIN in x.py)"
    with pytest.warns(RatchetHint, match="lower the pin to 25"):
        verdict.assert_ok()


def test_no_hint_when_the_count_equals_the_pin() -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        judge(27, 27, 27, what="count").assert_ok()


def test_a_missing_merge_base_falls_back_to_the_absolute_check() -> None:
    assert judge(28, 27, None, what="count").ok is False
    assert judge(27, 27, None, what="count").ok is True
    assert judge_mapping({"a.py": 2}, {"a.py": 1}, None, what="m").ok is False
    assert judge_mapping({"b.py": 1}, {"a.py": 1}, None, what="m").ok is False


def test_resolve_merge_base_is_none_outside_a_repo_or_without_the_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("QUALITY_BASE_REF", raising=False)
    monkeypatch.delenv("GITHUB_BASE_REF", raising=False)
    assert resolve_merge_base(tmp_path) is None
    root = tmp_path / "r"
    root.mkdir()
    _repo(root)
    assert resolve_merge_base(root) is None  # origin/fasttrack/optimize-product is absent


def test_the_merge_base_is_the_fork_point_not_the_moved_tip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_BASE_REF", raising=False)
    fork = _repo(tmp_path)
    _git(tmp_path, "checkout", "-q", "-b", "pr")
    _commit_file(tmp_path, "tests/test_pr.py", "def test_pr():\n    assert 1\n")
    _git(tmp_path, "checkout", "-q", "main")
    _commit_file(tmp_path, "tests/test_tip.py", "def test_tip():\n    pass\n")  # another PR's debt
    _git(tmp_path, "checkout", "-q", "pr")
    monkeypatch.setenv("QUALITY_BASE_REF", "main")

    assert resolve_merge_base(tmp_path) == fork
    tree = base_tree(tmp_path, fork, ["tests"])
    assert tree is not None
    assert sorted(p.name for p in (tree / "tests").iterdir()) == ["test_base.py"]


def test_test_quality_ignores_a_tip_that_rose_and_fails_a_pr_that_adds(tmp_path: Path) -> None:
    """Acceptance for the weak_assertions / no_assert ratchet: only the PR's own delta counts."""
    _repo(tmp_path)
    _git(tmp_path, "checkout", "-q", "-b", "pr")
    _commit_file(tmp_path, "tests/test_pr.py", "def test_pr():\n    assert 2 > 1\n")
    _git(tmp_path, "checkout", "-q", "main")
    _commit_file(tmp_path, "tests/test_tip.py", "def test_tip():\n    run()\n")  # the tip rose
    _git(tmp_path, "checkout", "-q", "pr")

    clean = qd.compare_with_base(tmp_path, base="main", roots=("tests",))
    assert clean.regressions == []

    _commit_file(tmp_path, "tests/test_pr_bad.py", "def test_bad():\n    run()\n")
    bad = qd.compare_with_base(tmp_path, base="main", roots=("tests",))
    assert "rules.zero_assertion: 0 -> 1" in bad.regressions
