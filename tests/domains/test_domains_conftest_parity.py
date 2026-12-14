"""tests/domains/conftest.py re-exports every tests/unit/conftest.py fixture (autouse too)."""

from __future__ import annotations

import ast
from pathlib import Path

HERE = Path(__file__).resolve().parent
UNIT_CONFTEST = HERE.parent / "unit" / "conftest.py"


def _fixtures(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {
        node.name
        for node in tree.body
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and any("fixture" in ast.unparse(d) for d in node.decorator_list)
    }


def _reexported(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {
        alias.name
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module == "tests.unit.conftest"
        for alias in node.names
    }


def test_every_unit_fixture_is_reexported() -> None:
    unit = _fixtures(UNIT_CONFTEST)

    assert len(unit) >= 10
    assert _reexported(HERE / "conftest.py") == unit
