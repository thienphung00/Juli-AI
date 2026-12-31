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


# GAP-web-owned-tests-not-in-gate (#2551): a ui-pinned PR skips the unit lane, so check.sh selects
# tests/web_owned itself. The block between check.sh's markers is cut out and run as is.
_BLOCK = re.compile(r"^# >>> web-owned selection.*?^# <<< web-owned selection$", re.M | re.S)


def _run_block(
    changed: list[str], python: str = sys.executable
) -> subprocess.CompletedProcess[str]:
    blocks = _BLOCK.findall((REPO / "fasttrack" / "check.sh").read_text(encoding="utf-8"))
    assert len(blocks) == 1, "check.sh has no single web-owned selection block"
    return subprocess.run(
        ["bash", "-c", "set -euo pipefail\n" + blocks[0] + '\nprintf "%s\\n" "${WEB_OWNED_TESTS}"'],
        cwd=REPO,
        env={**os.environ, "CHANGED_ALL": "\n".join(changed), "PYTHON": python},
        capture_output=True,
        text=True,
    )


def _selected(changed: list[str]) -> list[str]:
    out = _run_block(changed)
    assert out.returncode == 0, out.stderr
    return sorted(out.stdout.split())


_WEB_OWNED = sorted(
    str(p.relative_to(REPO)) for p in (REPO / "tests" / "web_owned").rglob("test_*.py")
)


@pytest.mark.parametrize(
    "changed",
    [["apps/demo/src/a.tsx"], ["apps/landing/app/page.tsx"], ["packages/ui/src/b.tsx"],
     ["pnpm-lock.yaml"], ["backend/src/juli_backend/main.py", "apps/demo/src/a.tsx"],
     ["apps/demo/src/deleted-in-this-pr.tsx"]],
)  # fmt: skip
def test_check_sh_selects_every_web_owned_test_for_a_web_change(changed: list[str]) -> None:
    """The last case is a path that no longer exists: CHANGED_ALL keeps deletions and renames."""
    assert len(_WEB_OWNED) > 20
    assert _selected(changed) == _WEB_OWNED


@pytest.mark.parametrize(
    "changed",
    [["backend/src/juli_backend/main.py"], ["tests/unit/test_x.py"],
     ["packages/contracts/src/a.ts"], ["apps/connector/src/a.ts"], ["docs/adr/x.md"], []],
)  # fmt: skip
def test_check_sh_adds_no_web_owned_test_for_other_changes(changed: list[str]) -> None:
    assert _selected(changed) == []


def test_a_crashing_classifier_fails_the_step_instead_of_selecting_nothing(tmp_path: Path) -> None:
    crash = tmp_path / "python"
    crash.write_text("#!/bin/sh\necho Traceback >&2\nexit 1\n", encoding="utf-8")
    crash.chmod(0o755)
    out = _run_block(["apps/demo/src/a.tsx"], python=str(crash))
    assert out.returncode == 2
    assert "web-owned exited 1" in out.stderr


def test_check_sh_keeps_deletions_in_the_list_the_block_reads() -> None:
    check = (REPO / "fasttrack" / "check.sh").read_text(encoding="utf-8")
    changed_all = check[check.index('CHANGED_ALL="$(') : check.index("# >>> web-owned selection")]
    # core.quotepath=false: git would otherwise quote a non-ASCII path and the classifier miss it
    assert 'git -c core.quotepath=false diff --name-only --no-renames "${BASE}"' in changed_all
    assert "git -c core.quotepath=false ls-files --others" in changed_all
    assert "--diff-filter" not in changed_all
    assert "printf '%s\\n' \"${WEB_OWNED_TESTS}\"" in check


def test_the_pr_fast_check_runs_check_sh_for_a_web_change() -> None:
    pr = (REPO / ".github" / "workflows" / "fasttrack-pr.yml").read_text(encoding="utf-8")
    assert "git -c core.quotepath=false diff --name-only --no-renames HEAD^1 HEAD" in pr
    assert "git -c core.quotepath=false diff --name-only --diff-filter=d HEAD^1 HEAD" in pr
    assert "python3 fasttrack/ci_lanes.py web-owned < /tmp/changed_all.txt" in pr
    assert 'if [ "${web}" = true ]; then python=true; fi' in pr
    assert 'echo "python=${python}"' in pr


def test_the_web_owned_rule_and_the_ui_pinned_lane_are_one_list() -> None:
    for path in ("apps/demo/x.tsx", "packages/theme/a.css", "turbo.json", "backend/src/a.py"):
        label = (lanes_mod.classify_path(path, CORPUS) or (set(), ""))[1]
        assert lanes_mod.is_ui_pinned(path) == (label == "ui-pinned"), path
