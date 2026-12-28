"""D714 proof 1: exactly ONE code path can set ``decision_cards.key_enforced`` to true.

A scan of every module under ``backend/src`` (AST, not a convention), so a second setter fails
here the day it is written:

- a call keyword ``key_enforced=<x>`` is allowed with a literal ``False`` anywhere; the literal
  ``True`` only in ``writer.create_bottleneck_card`` (the bottleneck engine's entry point,
  D714) and exactly once; the bare name ``key_enforced`` only in ``writer._create``, the one
  function that builds the row, which takes it from its two callers;
- ``writer._create`` is called only by ``create_card`` (False) and ``create_bottleneck_card``
  (True), and named nowhere else;
- nothing assigns the attribute (``x.key_enforced = ...``), calls ``setattr`` with it, or names
  it in a string (a dict key for ``.values()``, raw SQL) -- docstrings and the two schema
  files (the migration, the model) aside.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

# a whole-tree AST scan: the 30 s default timed out under load (GitHub runners are slower)
pytestmark = pytest.mark.timeout(300)

REPO = Path(__file__).resolve().parents[3]
SRC = REPO / "backend/src"
WRITER = "juli_backend/domains/decisions/writer.py"
SCHEMA_FILES = {
    "juli_backend/database/migrations/versions/169_r5_decision_cards.py",
    "juli_backend/models/decision_cards.py",
}
COLUMN = "key_enforced"


def _docstrings(tree: ast.AST) -> set[int]:
    out: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                out.add(id(body[0].value))
    return out


def _scan(*, prefilter: bool = True) -> dict[str, list[str]]:
    """Every place that touches the column, by kind, as ``file:function:line``.

    ``prefilter`` skips files whose text names neither the column nor ``_create``;
    ``test_the_prefilter_hides_no_site`` proves it changes nothing."""
    found: dict[str, list[str]] = {
        "true": [],
        "false": [],
        "name_in_create": [],
        "other_value": [],
        "attribute_write": [],
        "setattr": [],
        "string": [],
        "_create_calls": [],
    }
    for path in sorted(SRC.rglob("*.py")):
        rel = str(path.relative_to(SRC))
        text = path.read_text(encoding="utf-8")
        # every site this scan records names the column or `_create` in the source text, so a
        # file with neither cannot add one; skipping it keeps the scan well under the 30 s test
        # timeout (parsing all of backend/src took ~25 s and timed out under load)
        if prefilter and COLUMN not in text and "_create" not in text:
            continue
        tree = ast.parse(text)
        docs = _docstrings(tree)
        parents: dict[int, str] = {}
        for fn in ast.walk(tree):
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for node in ast.walk(fn):
                    parents.setdefault(id(node), fn.name)
        for node in ast.walk(tree):
            where = f"{rel}:{parents.get(id(node), '<module>')}:{getattr(node, 'lineno', 0)}"
            if isinstance(node, ast.keyword) and node.arg == COLUMN:
                v = node.value
                if isinstance(v, ast.Constant) and v.value is True:
                    found["true"].append(where)
                elif isinstance(v, ast.Constant) and v.value is False:
                    found["false"].append(where)
                elif isinstance(v, ast.Name) and v.id == COLUMN and rel == WRITER:
                    found["name_in_create"].append(where)
                else:
                    found["other_value"].append(where)
            targets: list[ast.expr] = []
            if isinstance(node, ast.Assign):
                targets = list(node.targets)
            elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
                targets = [node.target]
            for t in targets:
                for sub in ast.walk(t):
                    if isinstance(sub, ast.Attribute) and sub.attr == COLUMN:
                        found["attribute_write"].append(where)
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "setattr"
                and any(isinstance(a, ast.Constant) and a.value == COLUMN for a in node.args)
            ):
                found["setattr"].append(where)
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and COLUMN in node.value
                and id(node) not in docs
                and rel not in SCHEMA_FILES
            ):
                found["string"].append(where)
            if (isinstance(node, ast.Name) and node.id == "_create") or (
                isinstance(node, ast.Attribute) and node.attr == "_create"
            ):
                if rel == WRITER or "decisions" in rel:
                    found["_create_calls"].append(where)
    return found


@pytest.fixture(scope="module")
def found() -> dict[str, list[str]]:
    return _scan()


def _fn(site: str) -> str:
    return ":".join(site.split(":")[:2])


def test_exactly_one_place_writes_true(found):
    assert [_fn(s) for s in found["true"]] == [f"{WRITER}:create_bottleneck_card"]


def test_the_row_builder_is_the_only_place_that_passes_the_value_through(found):
    assert [_fn(s) for s in found["name_in_create"]] == [f"{WRITER}:_create"]
    assert found["other_value"] == []


def test_the_row_builder_is_called_by_the_two_entry_points_only(found):
    callers = sorted(_fn(s) for s in found["_create_calls"])
    assert callers == [f"{WRITER}:create_bottleneck_card", f"{WRITER}:create_card"]


def test_nothing_else_can_flip_the_column(found):
    assert found["attribute_write"] == []
    assert found["setattr"] == []
    assert found["string"] == []


def test_the_scan_is_not_vacuous(found):
    """It sees the two known sites and the writer's two literal-False sites."""
    assert found["true"] and found["name_in_create"]
    assert {_fn(s) for s in found["false"]} >= {
        f"{WRITER}:create_card",
        f"{WRITER}:mirror_existing",
    }


def test_the_prefilter_hides_no_site(found):
    """The text prefilter that keeps the scan fast skips no file with a site: the full,
    unfiltered parse of backend/src finds exactly the same sites."""
    assert _scan(prefilter=False) == found
