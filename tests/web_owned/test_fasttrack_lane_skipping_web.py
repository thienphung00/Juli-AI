"""TP-2 (batch-1228-egress): the lane classifier cases that name web-owned paths (the apps and
packages trees). Split from tests/unit/test_fasttrack_lane_skipping.py, whose no-web-reads guard
forbids web paths in tests/unit. Every assertion is unchanged."""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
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


# GAP-web-owned-tests-not-in-gate (#2551): a ui-pinned PR skips the unit lane, so check.sh must
# select tests/web_owned itself. The snippet below is cut from check.sh and run as is.
_SELECT = re.compile(
    r"^ *if printf '%s\\n' \"\$\{CHANGED_FILES\}\" \| \"\$\{PYTHON\}\" fasttrack/ci_lanes\.py "
    r"web-owned; then\n.*?^ *fi$",
    re.M | re.S,
)


def _check_sh_selects(changed: list[str]) -> list[str]:
    snippet = _SELECT.findall((REPO / "fasttrack" / "check.sh").read_text(encoding="utf-8"))
    assert len(snippet) == 1, "check.sh has no single ci_lanes.py web-owned selection"
    out = subprocess.run(
        ["bash", "-c", snippet[0]],
        cwd=REPO,
        env={**os.environ, "CHANGED_FILES": "\n".join(changed), "PYTHON": sys.executable},
        capture_output=True,
        text=True,
        check=True,
    )
    return sorted(out.stdout.split())


_WEB_OWNED = sorted(
    str(p.relative_to(REPO)) for p in (REPO / "tests" / "web_owned").rglob("test_*.py")
)


@pytest.mark.parametrize(
    "changed",
    [["apps/demo/src/a.tsx"], ["apps/landing/app/page.tsx"], ["packages/ui/src/b.tsx"],
     ["pnpm-lock.yaml"], ["backend/src/juli_backend/main.py", "apps/demo/src/a.tsx"]],
)  # fmt: skip
def test_check_sh_selects_every_web_owned_test_for_a_web_change(changed: list[str]) -> None:
    assert _check_sh_selects(changed) == _WEB_OWNED


@pytest.mark.parametrize(
    "changed",
    [["backend/src/juli_backend/main.py"], ["tests/unit/test_x.py"],
     ["packages/contracts/src/a.ts"], ["apps/connector/src/a.ts"], ["docs/adr/x.md"]],
)  # fmt: skip
def test_check_sh_adds_no_web_owned_test_for_other_changes(changed: list[str]) -> None:
    assert _check_sh_selects(changed) == []


def test_the_web_owned_rule_and_the_ui_pinned_lane_are_one_list() -> None:
    for path in ("apps/demo/x.tsx", "packages/theme/a.css", "turbo.json", "backend/src/a.py"):
        label = (lanes_mod.classify_path(path, CORPUS) or (set(), ""))[1]
        assert lanes_mod.is_ui_pinned(path) == (label == "ui-pinned"), path
