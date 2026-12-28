"""ETL-B4: ``bottleneck_signals`` has ONE writer (an AST scan of ``backend/src``, not a convention).

- An INSERT, DELETE or UPDATE statement on the model (``insert(BottleneckSignal)``,
  ``delete(...)``, ``update(...)``, ``sa.*`` too, the model under any alias: ``import ... as``
  or a local name bound to it), an ORM object built from it (``BottleneckSignal(...)``, the
  ``session.add`` path), a ``session.merge`` in a module naming the model or table, a Core
  ``table(...)`` / ``Table(...)`` of the table name, or a raw SQL string that writes the table
  appears in ONE function: ``BottleneckSignalsRepo.replace``; the migration and the model
  aside, and no UPDATE at all.
- ``BottleneckSignalsRepo.replace`` is called from ONE function:
  ``jobs/bottleneck_signals.write_end_day`` (the chain step and the deploy backfill both go
  through it).
The sample shop's full reset deletes every non-kept shop table by catalog (a lifecycle delete,
not a writer); the table is a kept table on a reload (``services/sample_shop/reset.SEED_TABLES``).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "backend/src"
MODEL = "BottleneckSignal"
REPO_CLASS = "BottleneckSignalsRepo"
TABLE = "bottleneck_signals"
WRITER = "juli_backend/repositories/bottleneck_signals.py:BottleneckSignalsRepo.replace"
CALLER = "juli_backend/jobs/bottleneck_signals.py:write_end_day"
SCHEMA_FILES = {
    "juli_backend/database/migrations/versions/172_b4_bottleneck_signals.py",
    "juli_backend/models/bottleneck_signals.py",
}
VERBS = {"insert", "delete", "update"}
CORE_TABLES = {"table", "Table"}
RAW_WRITE = re.compile(
    rf"\b(INSERT\s+INTO|DELETE\s+FROM|UPDATE|TRUNCATE)\s+(public\.)?{TABLE}\b", re.I
)


def _docstrings(tree: ast.AST) -> set[int]:
    out: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                out.add(id(body[0].value))
    return out


def _owners(tree: ast.AST) -> dict[int, str]:
    """node id -> ``Class.function`` / ``function`` of the innermost enclosing def."""
    out: dict[int, str] = {}

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                visit(child, f"{prefix}{child.name}.")
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = f"{prefix}{child.name}"
                for sub in ast.walk(child):
                    out[id(sub)] = name
                visit(child, f"{name}.")
            else:
                visit(child, prefix)

    visit(tree, "")
    return out


def _name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _repo_names(fn: ast.AST) -> set[str]:
    """Local names bound to ``BottleneckSignalsRepo(...)`` inside one function."""
    out: set[str] = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            if _name(node.value.func) == REPO_CLASS:
                out |= {t.id for t in node.targets if isinstance(t, ast.Name)}
    return out


def _model_names(tree: ast.AST) -> set[str]:
    """The model's names in one module: itself, ``import ... as`` aliases and local names bound
    to it (``Model = BottleneckSignal`` / ``= module.BottleneckSignal``)."""
    out = {MODEL}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            out |= {a.asname for a in node.names if a.name == MODEL and a.asname}
        elif isinstance(node, ast.Assign) and _name(node.value) == MODEL:
            out |= {t.id for t in node.targets if isinstance(t, ast.Name)}
    return out


def scan(src: Path = SRC) -> dict[str, list[str]]:
    """Every write of the table and every ``replace`` call, as ``file:function``."""
    found: dict[str, list[str]] = {"writes": [], "updates": [], "replace_calls": []}
    for path in sorted(src.rglob("*.py")):
        rel = str(path.relative_to(src))
        text = path.read_text(encoding="utf-8")
        if MODEL not in text and TABLE not in text:
            continue
        tree = ast.parse(text)
        docs, owners, models = _docstrings(tree), _owners(tree), _model_names(tree)
        functions = [
            n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        ]
        bound = {id(n): _repo_names(fn) for fn in functions for n in ast.walk(fn)}
        for node in ast.walk(tree):
            where = f"{rel}:{owners.get(id(node), '<module>')}"
            if isinstance(node, ast.Call):
                verb, args = _name(node.func), node.args
                if verb in VERBS and args and _name(args[0]) in models:
                    found["updates" if verb == "update" else "writes"].append(where)
                if rel not in SCHEMA_FILES:
                    if verb in models:
                        found["writes"].append(where)  # an ORM row: the session.add path
                    core = args and isinstance(args[0], ast.Constant) and args[0].value == TABLE
                    if verb in CORE_TABLES and core:
                        found["writes"].append(where)  # a Core table of the name
                    if isinstance(node.func, ast.Attribute) and verb == "merge":
                        found["writes"].append(where)  # session.merge of a row
                if isinstance(node.func, ast.Attribute) and node.func.attr == "replace":
                    receiver = node.func.value
                    direct = isinstance(receiver, ast.Call) and _name(receiver.func) == REPO_CLASS
                    named = isinstance(receiver, ast.Name) and receiver.id in bound.get(
                        id(node), set()
                    )
                    if direct or named:
                        found["replace_calls"].append(where)
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docs
                and rel not in SCHEMA_FILES
                and RAW_WRITE.search(node.value)
            ):
                found["writes"].append(where)
    return found


@pytest.fixture(scope="module")
def found() -> dict[str, list[str]]:
    result = scan()
    print({k: v for k, v in result.items()})  # evidence: what the scan collected
    return result


def test_one_function_writes_the_table(found):
    assert sorted(set(found["writes"])) == [WRITER]
    assert sorted(found["writes"]) == [WRITER, WRITER]  # its DELETE and its INSERT


def test_nothing_updates_a_row(found):
    assert found["updates"] == []


def test_the_writer_is_called_from_one_function(found):
    assert found["replace_calls"] == [CALLER]


def test_the_scan_is_not_vacuous_and_sees_a_planted_second_writer(tmp_path):
    """A planted module with each banned shape is found (the guard can go red)."""
    pkg = tmp_path / "juli_backend" / "services"
    pkg.mkdir(parents=True)
    (pkg / "rogue.py").write_text(
        "from sqlalchemy import delete, insert, text, update\n"
        "from juli_backend.models.bottleneck_signals import BottleneckSignal\n"
        "from juli_backend.repositories.bottleneck_signals import BottleneckSignalsRepo\n\n"
        "async def a(session):\n"
        "    await session.execute(insert(BottleneckSignal), [])\n"
        "async def b(session):\n"
        "    session.add(BottleneckSignal(metric='x'))\n"
        "async def c(session):\n"
        "    await session.execute(text('DELETE FROM public.bottleneck_signals WHERE true'))\n"
        "async def d(session):\n"
        "    await session.execute(update(BottleneckSignal).values(stale=True))\n"
        "async def e(session, shop):\n"
        "    repo = BottleneckSignalsRepo(session)\n"
        "    await repo.replace(shop, 7, None, [])\n",
        encoding="utf-8",
    )
    planted = scan(tmp_path)
    rogue = "juli_backend/services/rogue.py"
    assert sorted(planted["writes"]) == [f"{rogue}:a", f"{rogue}:b", f"{rogue}:c"]
    assert planted["updates"] == [f"{rogue}:d"]
    assert planted["replace_calls"] == [f"{rogue}:e"]


def test_the_scan_sees_core_table_merge_and_aliased_model_writes(tmp_path):
    """Verify F5: a Core ``table(...)`` / ``sa.table(...)`` / ``Table(...)`` of the table, a
    ``session.merge`` of a row and a write through an aliased model are each found."""
    pkg = tmp_path / "juli_backend" / "services"
    pkg.mkdir(parents=True)
    (pkg / "sneaky.py").write_text(
        "import sqlalchemy as sa\n"
        "from sqlalchemy import Table, delete, insert, table, update\n"
        "from juli_backend.models.bottleneck_signals import BottleneckSignal as BS\n"
        "from juli_backend.models import bottleneck_signals\n\n"
        "async def f(session):\n"
        "    await session.execute(sa.insert(sa.table('bottleneck_signals')), [])\n"
        "async def g(session):\n"
        "    await session.execute(delete(table('bottleneck_signals')))\n"
        "async def h(session, row):\n"
        "    await session.merge(row)\n"
        "async def i(session):\n"
        "    await session.execute(insert(BS), [])\n"
        "async def j(session):\n"
        "    Model = bottleneck_signals.BottleneckSignal\n"
        "    await session.execute(delete(Model))\n"
        "async def k(session, md):\n"
        "    await session.execute(Table('bottleneck_signals', md).delete())\n"
        "async def m(session):\n"
        "    await session.execute(update(BS).values(stale=True))\n",
        encoding="utf-8",
    )
    planted = scan(tmp_path)
    rogue = "juli_backend/services/sneaky.py"
    assert sorted(set(planted["writes"])) == [f"{rogue}:{x}" for x in "fghijk"]
    assert planted["updates"] == [f"{rogue}:m"]
