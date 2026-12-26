"""ETL-V2: the architecture extractor records writers and readers per table, and file_modules.

Each test builds a tiny git repo (models + one service/repository file) and runs the extractor on
it, so a change to the detection shows up as a named access kind going missing, not as a count
drifting in the real tree. Static best-effort extraction: see ``table_access_of`` in
scripts/arch/extract.py.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
EXTRACT = REPO / "scripts" / "arch" / "extract.py"
BE = "backend/src/juli_backend"
MODELS = """
from sqlalchemy.orm import declarative_base
Base = declarative_base()


class Widget(Base):
    __tablename__ = "widgets"


class Gadget(Base):
    __tablename__ = "gadgets"
"""
TOML = '[module.all]\nrepo = "r"\npaths = ["backend/**"]\n'


@pytest.fixture(scope="module")
def extract_mod():
    spec = importlib.util.spec_from_file_location("arch_extract_ta", EXTRACT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["arch_extract_ta"] = mod
    spec.loader.exec_module(mod)
    return mod


def build(tmp_path: Path, files: dict[str, str], toml: str = TOML) -> Path:
    files = {f"{BE}/models/m.py": MODELS, **files}
    for rel, body in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    (tmp_path / "architecture.toml").write_text(toml, encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    return tmp_path


def access(extract_mod, tmp_path, body: str, table: str = "widgets"):
    src = (
        "from juli_backend.models.m import Widget, Gadget\n"
        "from sqlalchemy import insert, update, delete, select, text\n"
        "from sqlalchemy.dialects.postgresql import insert as pg_insert\n\n" + body
    )
    root = build(tmp_path, {f"{BE}/services/svc/mod.py": src})
    data = extract_mod.extract(root)
    ta = data["table_access"][table]
    writes = [(s["function"], s["op"]) for s in ta["write_sites"]]
    reads = [s["function"] for s in ta["read_sites"]]
    return writes, reads, data


@pytest.mark.parametrize(
    ("body", "op"),
    [
        ("def f(s):\n    s.add(Widget(a=1))\n", "add"),
        ("def f(s):\n    row = Widget(a=1)\n    s.add(row)\n", "add"),
        ("def f(s):\n    s.add_all([Widget(a=i) for i in range(3)])\n", "add"),
        ("def f(s):\n    s.merge(Widget(a=1))\n", "merge"),
        ("def f():\n    return Widget(a=1)\n", "build"),
        ("async def f(s):\n    r = await s.get(Widget, 1)\n    await s.delete(r)\n", "delete"),
        ("async def f(s):\n    r = await s.get(Widget, 1)\n    r.a = 2\n", "update"),
        ("def f(s):\n    s.execute(insert(Widget).values(a=1))\n", "insert"),
        ("def f(s):\n    s.execute(update(Widget).values(a=1))\n", "update"),
        ("def f(s):\n    s.execute(delete(Widget).where(Widget.a == 1))\n", "delete"),
        ("def f(s):\n    s.execute(Widget.__table__.insert(), [])\n", "insert"),
        (
            "def f(s):\n    s.execute(pg_insert(Widget).values(a=1).on_conflict_do_update("
            "index_elements=['a'], set_={}))\n",
            "upsert",
        ),
        (
            "def f(s):\n    s.execute(insert(Widget).values(a=1).on_conflict_do_nothing())\n",
            "upsert",
        ),
        ('def f(s):\n    s.execute(text("INSERT INTO widgets (a) VALUES (1)"))\n', "insert"),
        ('def f(s):\n    s.execute(text("UPDATE widgets SET a = 2 WHERE b = 1"))\n', "update"),
        ('def f(s):\n    s.execute(text("DELETE FROM widgets WHERE b = 1"))\n', "delete"),
        (
            'def f(s):\n    s.execute(text("INSERT INTO widgets (a) VALUES (1) '
            'ON CONFLICT (a) DO NOTHING"))\n',
            "upsert",
        ),
        ("def f(s):\n    _upsert_rows(s, Widget, [])\n", "upsert"),
        # GAP-arch-writer-param-mutation: a row passed in as a parameter
        ("def f(row: Widget, now):\n    row.a = now\n", "update"),
        ('def f(row: "Widget | None"):\n    row.a += 1\n', "update"),
        ("async def f(s, row: Widget):\n    await s.delete(row)\n", "delete"),
        # a local alias of the model class, and a loop over model classes
        ("def f(s):\n    t = Widget\n    s.execute(delete(t))\n", "delete"),
        ("def f(s):\n    for m in (Widget,):\n        s.execute(delete(m))\n", "delete"),
    ],
)
def test_one_write_kind_is_recorded_with_its_op(extract_mod, tmp_path, body, op):
    writes, _, _ = access(extract_mod, tmp_path, body)
    assert ("f", op) in writes, writes
    assert all(w[0] == "f" for w in writes)


@pytest.mark.parametrize(
    "body",
    [
        "def f(s):\n    return s.execute(select(Widget)).all()\n",
        "def f(s):\n    return s.execute(select(Widget.a)).all()\n",
        "def f(s):\n    return s.query(Widget).all()\n",
        "async def f(s):\n    return await s.get(Widget, 1)\n",
        "def f(s):\n    return s.execute(select(Gadget).join(Widget)).all()\n",
        'def f(s):\n    return s.execute(text("SELECT a FROM widgets WHERE b = 1"))\n',
        'def f(s):\n    return s.execute(text("SELECT a FROM gadgets g JOIN widgets w ON 1=1"))\n',
    ],
)
def test_one_read_kind_is_recorded(extract_mod, tmp_path, body):
    writes, reads, _ = access(extract_mod, tmp_path, body)
    assert reads == ["f"], reads
    assert writes == []


def test_a_delete_from_statement_is_a_write_and_not_also_a_read(extract_mod, tmp_path):
    writes, reads, _ = access(
        extract_mod,
        tmp_path,
        'def f(s):\n    s.execute(text("DELETE FROM widgets WHERE b = 1"))\n',
    )
    assert writes == [("f", "delete")] and reads == []


def test_prose_and_docstrings_are_not_sql(extract_mod, tmp_path):
    body = (
        'def f():\n    """INSERT INTO widgets then UPDATE widgets SET a."""\n'
        '    return "data from widgets is stored"\n'
    )
    writes, reads, _ = access(extract_mod, tmp_path, body)
    assert writes == [] and reads == []


def test_methods_are_named_class_dot_method(extract_mod, tmp_path):
    body = "class Repo:\n    def save(self, s):\n        s.add(Widget(a=1))\n"
    writes, _, _ = access(extract_mod, tmp_path, body)
    assert writes == [("Repo.save", "add")]


def test_repository_helper_counts_as_the_repository_file_with_via_callers(extract_mod, tmp_path):
    repo = (
        "from juli_backend.models.m import Widget\nfrom sqlalchemy import insert\n\n\n"
        "class WidgetRepo:\n"
        "    def create(self, s):\n        self._put(s)\n\n"
        "    def _put(self, s):\n        s.execute(insert(Widget).values(a=1))\n"
    )
    svc = (
        "from juli_backend.repositories.widget import WidgetRepo\n\n\n"
        "def run(s):\n    WidgetRepo().create(s)\n"
    )
    other = "def run(s):\n    s.create(1)\n"  # same call name, never imports the repository
    root = build(
        tmp_path,
        {
            f"{BE}/repositories/widget.py": repo,
            f"{BE}/services/a/use.py": svc,
            f"{BE}/services/b/other.py": other,
        },
    )
    ta = extract_mod.extract(root)["table_access"]["widgets"]
    assert ta["writer_files"] == [f"{BE}/repositories/widget.py"]
    (site,) = ta["write_sites"]
    assert (site["function"], site["op"]) == ("WidgetRepo._put", "insert")
    assert site["via_callers"] == [f"{BE}/services/a/use.py"]


def test_two_writer_files_and_the_never_read_checks(extract_mod, tmp_path):
    a = "def f(s):\n    s.add(Widget(a=1))\n"
    b = "def g(s):\n    s.execute(update(Widget).values(a=1))\n"
    c = "def h(s):\n    return s.query(Gadget).all()\n"
    head = "from juli_backend.models.m import Widget, Gadget\nfrom sqlalchemy import update\n\n"
    root = build(
        tmp_path,
        {
            f"{BE}/services/a/a.py": head + a,
            f"{BE}/services/b/b.py": head + b,
            f"{BE}/services/c/c.py": head + c,
        },
    )
    checks = extract_mod.extract(root)["checks"]
    assert checks["tables_with_multiple_writers"] == {
        "widgets": [f"{BE}/services/a/a.py", f"{BE}/services/b/b.py"]
    }
    assert checks["tables_written_never_read"] == ["widgets"]
    assert checks["tables_without_static_writer"] == ["gadgets"]
    assert "tables_without_writer" not in checks  # renamed: no visible writer is not "orphan"


def test_output_is_deterministic(extract_mod, tmp_path):
    _, _, data = access(extract_mod, tmp_path, "def f(s):\n    s.add(Widget(a=1))\n")
    again = extract_mod.extract(tmp_path)
    assert extract_mod.dumps(data) == extract_mod.dumps(again)


def test_file_modules_lists_owned_unowned_and_double_owned_files_sorted(extract_mod, tmp_path):
    toml = (
        '[module.one]\nrepo = "r"\npaths = ["backend/src/juli_backend/services/svc/**"]\n'
        '[module.two]\nrepo = "r"\npaths = ["backend/src/juli_backend/services/svc/both.py"]\n'
    )
    root = build(
        tmp_path,
        {
            f"{BE}/services/svc/owned.py": "X = 1\n",
            f"{BE}/services/svc/both.py": "X = 1\n",
            f"{BE}/services/other/free.py": "X = 1\n",
            "tests/unit/test_x.py": "X = 1\n",
            "docs/architecture/generated/architecture.json": "{}\n",
        },
        toml,
    )
    data = extract_mod.extract(root)
    fm = data["file_modules"]
    by_path = dict(fm)
    assert by_path[f"{BE}/services/svc/owned.py"] == "one"
    assert by_path[f"{BE}/services/svc/both.py"] is None  # two owners
    assert by_path[f"{BE}/services/other/free.py"] is None  # no owner
    assert "tests/unit/test_x.py" not in by_path
    assert not any(p.startswith("docs/architecture/generated/") for p in by_path)
    assert fm == sorted(fm)
    assert sum(1 for _, m in fm if m == "one") == data["modules"][0]["files"]


def test_a_parameter_without_a_model_annotation_is_not_a_row(extract_mod, tmp_path):
    writes, _, _ = access(extract_mod, tmp_path, "def f(row, other: int):\n    row.a = 1\n")
    assert writes == []


def test_a_dynamic_delete_is_recorded_on_the_named_tables_but_is_no_writer(extract_mod, tmp_path):
    """sample_shop/reset.py: ``sa.delete(t)`` on tables chosen at run time. Closest static form:
    the tables the file names in module-level constants, minus a ``KEEP*`` constant."""
    reset = (
        "import sqlalchemy as sa\n\n"
        'KEEP_TABLES = frozenset({"public.gadgets"})\n'
        'GENERATED = frozenset({f"public.{t}" for t in ("widgets", "not_a_table")})\n\n\n'
        "def _delete(table_name):\n"
        "    t = sa.table(table_name)\n"
        "    return sa.delete(t)\n"
    )
    root = build(tmp_path, {f"{BE}/services/reset/reset.py": reset})
    data = extract_mod.extract(root)
    widgets = data["table_access"]["widgets"]
    assert [(w["function"], w["op"]) for w in widgets["write_sites"]] == [
        ("_delete", "delete_dynamic")
    ]
    assert widgets["writer_files"] == []  # left out of both writer checks
    assert data["table_access"]["gadgets"]["write_sites"] == []
    checks = data["checks"]
    assert checks["dynamic_deletes"] == [f"{BE}/services/reset/reset.py:_delete"]
    assert "widgets" in checks["tables_without_static_writer"]
    assert checks["tables_with_multiple_writers"] == {}


# w5-r5 t1 (GAP-w5-one-writer-test-missing): rows the extractor did not follow, found on the tree.
_ONE = (
    "async def _one(s) -> Widget | None:\n"
    "    return (await s.execute(select(Widget))).scalar_one_or_none()\n\n\n"
)
_PAIR = (
    "async def _pair(s) -> tuple[Gadget, Widget]:\n"
    "    return (await s.execute(select(Gadget, Widget))).one()\n\n\n"
)
_PAIRS = (
    "async def _pairs(s) -> list[tuple[Gadget, Widget]]:\n"
    "    return list((await s.execute(select(Gadget, Widget))).all())\n\n\n"
)


@pytest.mark.parametrize(
    ("body", "op"),
    [
        # (a) a tuple unpacked from a same-file helper typed tuple[Gadget, Widget]
        (_PAIR + "async def f(s):\n    g, w = await _pair(s)\n    w.a = 1\n", "update"),
        (_PAIRS + "async def f(s):\n    for g, w in await _pairs(s):\n        w.a = 1\n", "update"),
        (
            _PAIRS + "async def f(s):\n    rows = await _pairs(s)\n    for _, w in rows:\n"
            "        w.a = 1\n",
            "update",
        ),
        # (b) a loop over a list loaded in the same function
        (
            "async def f(s):\n    rows = (await s.scalars(select(Widget))).all()\n"
            "    for w in rows:\n        w.a = 1\n",
            "update",
        ),
        # (d) a row returned by a same-file helper typed Widget | None
        (_ONE + "async def f(s):\n    row = await _one(s)\n    await s.delete(row)\n", "delete"),
        (_ONE + "async def f(s):\n    row = await _one(s)\n    row.a = 2\n", "update"),
    ],
)
def test_a_row_reached_through_a_helper_or_a_loop_is_followed(extract_mod, tmp_path, body, op):
    writes, _, _ = access(extract_mod, tmp_path, body)
    assert ("f", op) in writes, writes


def test_the_unpacked_neighbour_of_a_row_is_not_a_row_of_its_table(extract_mod, tmp_path):
    body = _PAIR + "async def f(s):\n    g, w = await _pair(s)\n    w.a = 1\n"
    writes, _, _ = access(extract_mod, tmp_path, body, table="gadgets")
    assert writes == []


def test_a_row_named_inside_another_models_constructor_is_not_written(extract_mod, tmp_path):
    """(e) ``s.add(Gadget(widget_id=w.id))`` adds a gadget; the widget ``w`` is only read."""
    body = "def f(s, w: Widget):\n    s.add(Gadget(widget_id=w.id))\n"
    writes, _, _ = access(extract_mod, tmp_path, body)
    assert writes == []
    gadgets, _, _ = access(extract_mod, tmp_path / "g", body, table="gadgets")
    assert gadgets == [("f", "add")]


def test_a_loaded_row_put_in_a_set_or_passed_to_a_call_is_not_added(extract_mod, tmp_path):
    body = (
        "async def f(s, seen):\n    rows = (await s.scalars(select(Widget))).all()\n"
        "    for w in rows:\n        seen.add(w)\n        s.add(Gadget(day=day_of(w.at)))\n"
    )
    writes, _, _ = access(extract_mod, tmp_path, body)
    assert writes == []


def test_writers_are_classified_by_kind_and_only_real_writers_count(extract_mod, tmp_path):
    """GAP-w5-one-writer-test-missing: the sample-shop seed, a factory that only builds a row and
    the sample-shop reset are kinds of their own; only ``real`` writers make a second writer."""
    head = "from juli_backend.models.m import Widget, Gadget\nfrom sqlalchemy import update\n\n"
    reset = (
        "import sqlalchemy as sa\n\n"
        'GENERATED = frozenset({"public.widgets", "public.gadgets"})\n\n\n'
        "def _delete(name):\n    t = sa.table(name)\n    return sa.delete(t)\n"
    )
    root = build(
        tmp_path,
        {
            f"{BE}/services/a/a.py": head + "def f(s):\n    s.add(Widget(a=1))\n",
            f"{BE}/services/b/b.py": head + "def g(s):\n    s.execute(update(Widget))\n",
            f"{BE}/services/c/c.py": head + "def h(s):\n    s.add(Gadget(a=1))\n",
            f"{BE}/services/d/d.py": head + "def k():\n    return Gadget(a=1)\n",
            f"{BE}/services/sample_shop/seed.py": head + "def m(s):\n    s.add(Gadget(a=2))\n",
            f"{BE}/services/sample_shop/reset.py": reset,
        },
    )
    data = extract_mod.extract(root)
    assert data["table_access"]["gadgets"]["writer_kinds"] == {
        f"{BE}/services/c/c.py": "real",
        f"{BE}/services/d/d.py": "build",
        f"{BE}/services/sample_shop/reset.py": "reset",
        f"{BE}/services/sample_shop/seed.py": "sample_seed",
    }
    checks = data["checks"]
    assert checks["tables_with_multiple_real_writers"] == {
        "widgets": [f"{BE}/services/a/a.py", f"{BE}/services/b/b.py"]
    }
    assert set(checks["tables_with_multiple_writers"]) == {"gadgets", "widgets"}
