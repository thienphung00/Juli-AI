"""CI templates for the split repos: parse, pinned actions, documented secrets, not in .github."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = ROOT / "fasttrack" / "templates" / "ci"
README = TEMPLATES / "README.md"
USES = re.compile(r"uses:\s*(\S+)")
SECRET = re.compile(r"secrets\.([A-Za-z0-9_]+)")


def _templates() -> list[Path]:
    return sorted(TEMPLATES.glob("*/*.yml.tmpl"))


def _used_actions(text: str) -> set[str]:
    return {m for m in USES.findall(text) if not m.startswith("./")}


def _repo_actions() -> set[str]:
    found: set[str] = set()
    for wf in (ROOT / ".github" / "workflows").glob("*.yml"):
        found |= _used_actions(wf.read_text())
    return found


def check_template(text: str, readme: str, allowed: set[str]) -> list[str]:
    """Return the problems of one template text (empty list = fine)."""
    problems: list[str] = []
    try:
        doc = yaml.safe_load(text.replace("<OWNER>", "owner").replace("<REPO>", "repo"))
    except yaml.YAMLError as exc:
        return [f"not YAML: {exc}"]
    if not isinstance(doc, dict):
        return ["not a mapping"]
    # PyYAML reads the key `on` as True.
    if "on" not in doc and True not in doc:
        problems.append("no on:")
    if not doc.get("jobs"):
        problems.append("no jobs:")
    for action in sorted(_used_actions(text) - allowed):
        problems.append(f"action not used in this repo's workflows: {action}")
    for name in sorted(set(SECRET.findall(text))):
        if name != "GITHUB_TOKEN" and name not in readme:
            problems.append(f"secret missing from README: {name}")
    return problems


def test_three_repos_each_have_fast_check_and_gate() -> None:
    for repo in ("juli-connector", "juli-web", "juli-platform"):
        names = {p.name for p in (TEMPLATES / repo).glob("*.yml.tmpl")}
        required = {"fast-check.yml.tmpl", "gate.yml.tmpl"}
        assert names & required == required, repo


@pytest.mark.parametrize("path", _templates(), ids=lambda p: f"{p.parent.name}/{p.name}")
def test_template_is_valid(path: Path) -> None:
    assert check_template(path.read_text(), README.read_text(), _repo_actions()) == []


def test_templates_exist() -> None:
    assert len(_templates()) == 7


def test_nothing_under_github_is_a_template() -> None:
    assert list((ROOT / ".github").rglob("*.yml.tmpl")) == []
    assert (ROOT / ".github" / "workflows" / "juli-web").exists() is False


def test_planted_bad_template_is_red() -> None:
    bad = (
        "name: x\non: push\njobs:\n  j:\n    runs-on: ubuntu-latest\n    steps:\n"
        "      - uses: evil/action@v1\n      - run: echo ${{ secrets.NOT_IN_README }}\n"
    )
    problems = check_template(bad, README.read_text(), _repo_actions())
    assert len(problems) == 2
    assert any("evil/action@v1" in p for p in problems)
    assert any("NOT_IN_README" in p for p in problems)
    assert check_template("on: [\n", "", set())[0].startswith("not YAML")
