"""Split Phase 2 (batch-1214-p2a, track a2): dead code and retired routes stay deleted.

- ``GET /v1/demo/analytics`` and ``POST /v1/ops/contract-shops`` (both answered 410) are
  gone from the app.
- No module under ``juli_backend`` imports a deleted package.
- The deleted package directories do not exist.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

try:
    from fastapi.routing import iter_route_contexts as _iter_route_contexts
except ImportError:  # pragma: no cover - older FastAPI has a flat app.routes
    _iter_route_contexts = None

BACKEND_SRC = Path(__file__).resolve().parents[2] / "backend" / "src" / "juli_backend"

#: Packages deleted by this track (dotted path below ``juli_backend``).
DELETED_PACKAGES = (
    "services.alerts",
    "services.demo_execution",
    "services.ingestion",
    "services.analytics_kpi_precompute",
)

REMOVED_ROUTES = (("GET", "/v1/demo/analytics"), ("POST", "/v1/ops/contract-shops"))


def _app_routes() -> set[tuple[str, str]]:
    from juli_backend.api.app import create_app

    found: set[tuple[str, str]] = set()
    app = create_app()
    candidates: Any = _iter_route_contexts(app.routes) if _iter_route_contexts else app.routes
    for route in candidates:
        path = getattr(route, "path", None)
        for method in getattr(route, "methods", None) or ():
            found.add((method, path))
    return found


def test_the_two_retired_routes_are_absent_from_the_app() -> None:
    routes = _app_routes()
    assert ("GET", "/v1/demo/analysis") in routes, "the route walk found no /v1 routes"
    for method, path in REMOVED_ROUTES:
        assert (method, path) not in routes, f"{method} {path} is still registered"


def test_no_module_imports_a_deleted_package() -> None:
    offenders: list[str] = []
    for path in sorted(BACKEND_SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
            for name in names:
                for pkg in DELETED_PACKAGES:
                    dotted = f"juli_backend.{pkg}"
                    if name == dotted or name.startswith(dotted + "."):
                        offenders.append(f"{path.relative_to(BACKEND_SRC)}: {name}")
    assert not offenders, offenders


def test_the_deleted_package_directories_do_not_exist() -> None:
    for pkg in DELETED_PACKAGES:
        assert not (BACKEND_SRC / pkg.replace(".", "/")).exists(), pkg
