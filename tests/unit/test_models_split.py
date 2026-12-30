"""``models/models.py`` split per backend module (split Phase 2, item P2-A1).

The split moves classes between files and nothing else. Three proofs:

* ``models.py`` is a re-export shim: it defines no table or mapped class itself.
* ``Base.metadata`` (every table, column, key, index and constraint) and the
  mapper relationships equal the snapshot taken on the batch base.
* every public name ``models.models`` exported on the base is still exported.

After a deliberate model change: ``JULI_WRITE_FIXTURES=1 pytest tests/unit/test_models_split.py``
and commit the snapshot.
"""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path
from typing import Any

import juli_backend.models.models as models_shim  # runs models/__init__: every model
from juli_backend.orm_base import Base
from tests.support import fresh_compare as fc

FIXTURES = Path(__file__).parent / "fixtures"
SNAPSHOT = FIXTURES / "models_metadata_snapshot.txt"
NAMES = FIXTURES / "models_models_public_names.json"
SHIM_SOURCE = Path(models_shim.__file__)
REGEN = "JULI_WRITE_FIXTURES=1 pytest tests/unit/test_models_split.py"


def _default(value: Any) -> Any:
    if value is None:
        return None
    arg = getattr(value, "arg", value)
    if callable(arg):
        return f"callable:{getattr(arg, '__name__', type(arg).__name__)}"
    if hasattr(arg, "compile"):
        return f"sql:{arg.compile()}"
    return f"scalar:{arg!r}"


def _server_default(value: Any) -> Any:
    if value is None:
        return None
    arg = getattr(value, "arg", value)
    return f"sql:{arg.compile() if hasattr(arg, 'compile') else arg}"


def dump_metadata() -> dict[str, Any]:
    """Every table and mapper fact the split must not change, in a stable order."""
    tables: dict[str, Any] = {}
    for name in sorted(Base.metadata.tables):
        table = Base.metadata.tables[name]
        tables[name] = {
            # name, type, nullable, pk, default, server_default, onupdate,
            # server_onupdate, index, unique
            "columns": [
                [
                    c.name,
                    repr(c.type),
                    c.nullable,
                    c.primary_key,
                    _default(c.default),
                    _server_default(c.server_default),
                    _default(c.onupdate),
                    _server_default(c.server_onupdate),
                    c.index,
                    c.unique,
                ]
                for c in table.columns
            ],
            "primary_key": [c.name for c in table.primary_key.columns],
            "foreign_keys": sorted(
                [fk.parent.name, fk.target_fullname, fk.ondelete, fk.onupdate, fk.name]
                for fk in table.foreign_keys
            ),
            "indexes": sorted(
                [
                    str(ix.name),
                    [str(e) for e in ix.expressions],
                    ix.unique,
                    sorted(
                        (k, str(v.compile()) if hasattr(v, "compile") else repr(v))
                        for k, v in ix.dialect_kwargs.items()
                    ),
                ]
                for ix in table.indexes
            ),
            "constraints": sorted(
                [
                    type(con).__name__,
                    str(con.name),
                    sorted(c.name for c in getattr(con, "columns", [])),
                    str(con.sqltext) if hasattr(con, "sqltext") else None,
                ]
                for con in table.constraints
            ),
        }
    mappers = {
        m.class_.__name__ + "@" + str(m.local_table.fullname): sorted(
            [
                rel.key,
                rel.mapper.class_.__name__,
                rel.back_populates,
                rel.direction.name,
                rel.uselist,
            ]
            for rel in m.relationships
        )
        for m in Base.registry.mappers
    }
    return {"tables": tables, "mappers": dict(sorted(mappers.items()))}


def render(dump: dict[str, Any]) -> str:
    """One line per table and per mapper, so a diff names the object that changed."""
    lines = [
        f"{section} {key} {json.dumps(value, sort_keys=True, separators=(',', ':'))}"
        for section in ("tables", "mappers")
        for key, value in dump[section].items()
    ]
    return "\n".join(lines) + "\n"


def public_names() -> list[str]:
    return sorted(n for n in dir(models_shim) if not n.startswith("_"))


def test_shim_defines_no_table_or_class() -> None:
    tree = ast.parse(SHIM_SOURCE.read_text())
    defined = [
        node.name if isinstance(node, ast.ClassDef) else ast.unparse(node)[:60]
        for node in tree.body
        if isinstance(node, ast.ClassDef | ast.FunctionDef | ast.Assign | ast.AnnAssign)
        and not (isinstance(node, ast.Assign) and _is_all(node))
    ]

    assert defined == [], f"models.py must only re-export, found: {defined}"


def _is_all(node: ast.Assign) -> bool:
    return any(isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets)


def test_metadata_equals_the_base_snapshot() -> None:
    rendered = render(dump_metadata())
    if os.environ.get("JULI_WRITE_FIXTURES") == "1":
        SNAPSHOT.write_text(rendered, encoding="utf-8")
    committed = SNAPSHOT.read_text(encoding="utf-8")

    # Digests, never a bare == on the 300 KB snapshot: pytest's ndiff of it can hang.
    assert fc.digest(committed) == fc.digest(rendered), fc.stale_message(
        "tests/unit/fixtures/models_metadata_snapshot.txt", committed, rendered, REGEN
    )


def test_every_base_public_name_is_still_exported() -> None:
    expected = json.loads(NAMES.read_text())

    assert sorted(set(expected) - set(public_names())) == []


def test_each_mapped_class_lives_in_one_module_file() -> None:
    shim_classes = {
        name: obj
        for name in public_names()
        if isinstance(obj := getattr(models_shim, name), type)
        and issubclass(obj, Base)
        and obj.__module__.startswith("juli_backend.models.")
    }
    in_shim = sorted(n for n, c in shim_classes.items() if c.__module__ == models_shim.__name__)

    assert in_shim == []
    assert len(shim_classes) == 41
