"""ETL-MC-leaf: a route file moved twice (api/routes -> domains/ -> features/) keeps its routes.

After the move the file has two ``sys.modules`` shims naming it: the old layer path
(``api/routes/x.py``) and the M12 domain path (``domains/<d>/api/x.py``). The extractor reads a
moved file under its layer path, so the domain shim must never win; and a handler that the old
route module registers with ``router.get(path)(module.fn)`` through the domain path is read from
the file that shim names. Each test builds a tiny git repo and runs scripts/arch/extract.py on it.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
BE = "backend/src/juli_backend"
TOML = """
[module.market]
repo = "r"
level = "L4"
paths = ["backend/src/juli_backend/features/market/**", "backend/src/juli_backend/domains/**"]

[module.core]
repo = "r"
level = "X"
paths = ["backend/src/juli_backend/api/**", "backend/src/juli_backend/models/**"]
"""
MODELS = """
from sqlalchemy.orm import declarative_base
Base = declarative_base()
"""
ROUTE = """
from fastapi import APIRouter
router = APIRouter(prefix="/ops")


@router.get("/market")
async def market() -> dict:
    return {}
"""
HANDLER = """
async def keywords() -> dict:
    return {}
"""
REGISTERS = """
from fastapi import APIRouter
from juli_backend.domains.mk.api import kw_board as board
router = APIRouter(prefix="/ops")
router.get("/keywords")(board.keywords)
"""


def shim(target_module: str, name: str) -> str:
    return (
        "import sys\n"
        f"from {target_module} import {name} as _moved\n"
        "sys.modules[__name__] = _moved\n"
    )


@pytest.fixture(scope="module")
def extract_mod():
    spec = importlib.util.spec_from_file_location(
        "arch_extract_mt", REPO / "scripts/arch/extract.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["arch_extract_mt"] = mod
    spec.loader.exec_module(mod)
    return mod


def build(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, body in {f"{BE}/models/m.py": MODELS, **files}.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    (tmp_path / "architecture.toml").write_text(TOML, encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    return tmp_path


def test_a_file_with_a_layer_shim_and_a_domain_shim_keeps_its_route(extract_mod, tmp_path):
    new = "juli_backend.features.market.api"
    root = build(
        tmp_path,
        {
            f"{BE}/features/market/api/mk_route.py": ROUTE,
            # two shims name the moved file; the layer path (api/routes) must be its view
            f"{BE}/domains/mk/api/mk_route.py": shim(new, "mk_route"),
            f"{BE}/api/routes/mk_route.py": shim(new, "mk_route"),
        },
    )
    routes = extract_mod.extract(root)["routes"]
    assert [(r["method"], r["path"], r["file"], r["module"]) for r in routes] == [
        ("GET", "/v1/ops/market", "mk_route", "market")
    ]


def test_a_handler_registered_through_a_domain_shim_is_read_from_the_moved_file(
    extract_mod, tmp_path
):
    root = build(
        tmp_path,
        {
            f"{BE}/features/market/api/kw_board.py": HANDLER,
            f"{BE}/domains/mk/api/kw_board.py": shim(
                "juli_backend.features.market.api", "kw_board"
            ),
            f"{BE}/api/routes/kw_route.py": REGISTERS,
        },
    )
    routes = extract_mod.extract(root)["routes"]
    assert [(r["method"], r["path"], r["fn"]) for r in routes] == [
        ("GET", "/v1/ops/keywords", "keywords")
    ]
