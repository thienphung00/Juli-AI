"""scripts/arch/extract.py resolves a route path that is a constant, and never invents a route.

DEBT-arch-extract-misses: ``@router.post(WEBHOOK_PATH)`` came out as the route ``POST {?}`` and the
real path was missing. A constant defined in the file or imported (also through a package
``__init__`` re-export) resolves; a path no static read resolves is listed apart, not as a route.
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
[module.core]
repo = "r"
level = "X"
paths = ["backend/src/juli_backend/**"]
"""
MODELS = """
from sqlalchemy.orm import declarative_base
Base = declarative_base()
"""
ROUTES = {
    "local": 'from fastapi import APIRouter\nPATH = "/hooks/local"\nrouter = APIRouter()\n\n\n'
    "@router.post(PATH)\nasync def local() -> dict:\n    return {}\n",
    "imported": "from fastapi import APIRouter\n"
    "from juli_backend.services.hook import HOOK_PATH\n"
    "router = APIRouter()\n\n\n"
    "@router.post(HOOK_PATH)\nasync def imported() -> dict:\n    return {}\n",
    "dynamic": "from fastapi import APIRouter\nfrom os import environ\n"
    "router = APIRouter()\n\n\n"
    '@router.get(environ["P"])\nasync def dynamic() -> dict:\n    return {}\n',
}
FILES = {
    f"{BE}/models/m.py": MODELS,
    f"{BE}/services/hook/__init__.py": "from juli_backend.services.hook.app import HOOK_PATH\n",
    f"{BE}/services/hook/app.py": 'HOOK_PATH = "/hooks/imported"\n',
    **{f"{BE}/api/routes/{name}.py": body for name, body in ROUTES.items()},
}


@pytest.fixture(scope="module")
def extracted(tmp_path_factory: pytest.TempPathFactory) -> dict:
    spec = importlib.util.spec_from_file_location(
        "arch_extract_rc", REPO / "scripts/arch/extract.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["arch_extract_rc"] = mod
    spec.loader.exec_module(mod)
    root = tmp_path_factory.mktemp("repo")
    for rel, body in FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    (root / "architecture.toml").write_text(TOML, encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    return mod.extract(root)


def test_a_constant_path_defined_in_the_file_resolves(extracted: dict) -> None:
    assert ("POST", "/v1/hooks/local") in {(r["method"], r["path"]) for r in extracted["routes"]}


def test_a_constant_path_imported_through_a_package_resolves(extracted: dict) -> None:
    assert ("POST", "/v1/hooks/imported") in {(r["method"], r["path"]) for r in extracted["routes"]}


def test_a_dynamic_path_is_not_a_route_and_is_listed_as_unresolved(extracted: dict) -> None:
    assert not [r for r in extracted["routes"] if "{?}" in r["path"] or r["fn"] == "dynamic"]
    assert [(r["method"], r["file"], r["fn"]) for r in extracted["unresolved_routes"]] == [
        ("GET", "dynamic", "dynamic")
    ]
    assert extracted["counts"]["routes"] == len(extracted["routes"]) == 2
