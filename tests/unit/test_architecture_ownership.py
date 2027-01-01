"""Every route, table, page and backend source file has an owning module (architecture.toml).

The generator (scripts/arch/extract.py) reads the repo itself and writes
docs/architecture/generated/architecture.json. This test fails when a route, table, page or
backend source file has no owning module, when a backend file has two, and when the committed
architecture.json or index.html is stale against a fresh run (drift). Same idea as
test_components_map.py, one level up.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.support import fresh_compare as fc

REPO = Path(__file__).resolve().parents[2]
EXTRACT = REPO / "scripts" / "arch" / "extract.py"
RENDER = REPO / "scripts" / "arch" / "render.py"
GENERATED = REPO / "docs" / "architecture" / "generated"
# The fresh extract reads ~6000 tracked files (about 10 s): more than 30 s when the box is loaded.
pytestmark = pytest.mark.timeout(180)
REGEN = "python scripts/arch/extract.py && python scripts/arch/render.py"


def _load(path: Path, name: str):
    assert path.exists(), (
        f"{path.relative_to(REPO)} is missing: the architecture generator is not built"
    )
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def extract_mod():
    return _load(EXTRACT, "arch_extract")


@pytest.fixture(scope="module")
def render_mod(extract_mod):
    return _load(RENDER, "arch_render")


@pytest.fixture(scope="module")
def fresh(extract_mod) -> dict:
    return extract_mod.extract(REPO)


def test_every_route_table_page_and_backend_file_has_an_owning_module(fresh):
    checks = fresh["checks"]
    for key in (
        "routes_without_module",
        "tables_without_module",
        "pages_without_module",
        "backend_files_without_module",
        "backend_files_in_two_modules",
    ):
        assert checks[key] == [], (
            f"{key}: {len(checks[key])} item(s) have no single owning module. Add or narrow a "
            f"glob in architecture.toml:\n" + "\n".join(map(str, checks[key][:60]))
        )
    assert checks["modules_without_level"] == [], (
        "every module in architecture.toml needs a level (X, L0, L1, L1b, L2, L3, L4, L5a, L5b, "
        f"L6): {checks['modules_without_level']}"
    )
    counts = fresh["counts"]
    assert counts["routes"] > 100 and counts["tables"] > 30 and counts["pages"] > 5, counts


def test_the_check_bites_on_a_route_nobody_owns(extract_mod, tmp_path):
    """A tiny repo whose architecture.toml owns nothing: the route and the file are reported."""
    routes = tmp_path / "backend/src/juli_backend/api/routes"
    routes.mkdir(parents=True)
    (routes / "dummy.py").write_text(
        "from fastapi import APIRouter\n"
        "router = APIRouter()\n\n\n"
        '@router.get("/dummy")\n'
        "def dummy():\n    return {}\n",
        encoding="utf-8",
    )
    (tmp_path / "architecture.toml").write_text(
        '[module.other]\nrepo = "juli-backend"\npaths = ["nothing/**"]\n', encoding="utf-8"
    )
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    data = extract_mod.extract(tmp_path)
    assert data["checks"]["routes_without_module"] == ["GET /v1/dummy"]
    assert data["checks"]["backend_files_without_module"] == [
        "backend/src/juli_backend/api/routes/dummy.py"
    ]


def test_committed_architecture_json_is_fresh(fresh):
    committed_path = GENERATED / "architecture.json"
    assert committed_path.exists(), f"{committed_path.relative_to(REPO)} is not committed"
    committed = json.loads(committed_path.read_text(encoding="utf-8"))
    stale = sorted(k for k in set(fresh) | set(committed) if fresh.get(k) != committed.get(k))
    assert stale == [], f"architecture.json is stale in {stale}. Regenerate: {REGEN}"


def test_committed_index_html_matches_the_render(fresh, render_mod):
    committed_path = GENERATED / "index.html"
    assert committed_path.exists(), f"{committed_path.relative_to(REPO)} is not committed"
    committed = committed_path.read_text(encoding="utf-8")
    rendered = render_mod.render(fresh)
    # Digests, never a bare == on the two pages: pytest's ndiff of a stale page never finishes.
    assert fc.digest(committed) == fc.digest(rendered), fc.stale_message(
        "docs/architecture/generated/index.html", committed, rendered, REGEN
    )


def test_a_tracked_file_absent_on_disk_still_counts(extract_mod, tmp_path):
    """A sparse worktree and a full checkout must give the same output."""
    routes = tmp_path / "backend/src/juli_backend/api/routes"
    routes.mkdir(parents=True)
    (routes / "gone.py").write_text(
        "from fastapi import APIRouter\nrouter = APIRouter()\n\n\n"
        '@router.get("/gone")\ndef gone():\n    return {}\n',
        encoding="utf-8",
    )
    (tmp_path / "architecture.toml").write_text(
        '[module.api]\nrepo = "juli-backend"\npaths = ["backend/**"]\n', encoding="utf-8"
    )
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    full = extract_mod.extract(tmp_path)
    (routes / "gone.py").unlink()
    sparse = extract_mod.extract(tmp_path)
    assert [r["path"] for r in full["routes"]] == ["/v1/gone"]
    assert sparse == full
