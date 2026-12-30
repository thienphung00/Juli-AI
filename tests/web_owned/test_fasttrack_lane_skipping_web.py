"""TP-2 (batch-1228-egress): the lane classifier cases that name web-owned paths (the apps and
packages trees). Split from tests/unit/test_fasttrack_lane_skipping.py, whose no-web-reads guard
forbids web paths in tests/unit. Every assertion is unchanged."""

from __future__ import annotations

import importlib.util
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, REPO / "fasttrack" / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


lanes_mod = _load("ci_lanes")

CORPUS = 'docs/adr "adr" tests/ tiktok_api'  # names a pinned docs tree, as the real tests do


def _decide(paths: list[str]) -> dict[str, str]:
    return {k: v[0] for k, v in lanes_mod.classify(paths, CORPUS).items()}


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        (["apps/connector/src/a.ts"], {"frontend": "run", "unit": "skip", "check": "skip"}),
        (["apps/demo/src/a.tsx"], {"frontend": "run", "unit": "skip", "check": "run"}),
        (["packages/contracts/src/a.ts"], {"frontend": "run", "unit": "run", "check": "run"}),
        (
            ["docs/x.md", "apps/connector/a.ts"],
            {"frontend": "run", "unit": "skip", "check": "skip"},
        ),
        (["apps/newapp/src/a.ts"], {"frontend": "run", "unit": "run", "check": "run"}),
        (["apps/README.md"], {"frontend": "run", "unit": "run", "check": "run"}),
        (["packages/newpkg/index.ts"], {"frontend": "run", "unit": "run", "check": "run"}),
        (["packages/README.md"], {"frontend": "run", "unit": "run", "check": "run"}),
        (["packages/ui/src/a.ts"], {"frontend": "run", "unit": "skip", "check": "run"}),
    ],
)
def test_classifier_table_web_paths(paths: list[str], expected: dict[str, str]) -> None:
    assert _decide(paths) == expected


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd, capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip


def test_a_rename_across_dirs_lists_both_sides(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "apps/connector").mkdir(parents=True)
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend/mod.py").write_text("x = 1\n" * 20)
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "base")
    _git(tmp_path, "checkout", "-q", "-b", "topic")
    _git(tmp_path, "mv", "backend/mod.py", "apps/connector/mod.py")
    _git(tmp_path, "commit", "-q", "-m", "move")
    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        paths = lanes_mod.changed_paths("main", "topic")
        bad = lanes_mod.changed_paths("nope", "topic")
    finally:
        os.chdir(cwd)
    assert sorted(paths or []) == ["apps/connector/mod.py", "backend/mod.py"]
    assert bad is None
    assert _decide(paths or [])["unit"] == "run"


def test_a_web_doc_a_test_names_is_not_inert() -> None:
    assert lanes_mod.is_inert_doc("apps/a.md", "") is False
