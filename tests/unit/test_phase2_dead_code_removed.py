"""Split Phase 2 (batch-1214-p2a, track a2): dead code and retired routes stay deleted.

- ``GET /v1/demo/analytics`` and ``POST /v1/ops/contract-shops`` (both answered 410) are
  gone from the app, and so are the ETL-D1 no-caller routes (``REMOVED_ROUTES``).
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

#: ETL-D1 (D440, owner D554): the no-caller routes, 0 calls in the 17-day access-log window.
_OPS = "/v1/ops/shops/{shop_id}"
REMOVED_ROUTES = (
    ("GET", "/v1/demo/analytics"),
    ("POST", "/v1/ops/contract-shops"),
    ("GET", "/v1/action-cards"),
    ("GET", "/v1/action-cards/{workflow_key}/inputs"),
    ("POST", "/v1/action-cards/refresh"),
    ("GET", "/v1/creators"),
    ("GET", "/v1/creators/{creator_id}/content"),
    ("POST", "/v1/orders/{order_id}/confirm-shipment"),
    ("POST", "/v1/outcomes"),
    ("GET", "/v1/workflow-outcomes/{approval_id}"),
    ("GET", "/v1/demo/shopee/recommendations/plans"),
    ("GET", "/v1/demo/shopee/recommendations/plans/{plan_id}"),
    ("GET", "/v1/demo/shopee/channel-split/combined"),
    ("GET", "/debug/tiktok/verify-connection"),
    ("GET", "/v1/ops/runtime-env"),
    ("GET", f"{_OPS}/soft-drift"),
    ("GET", f"{_OPS}/shopee/fee-backtest"),
    ("GET", f"{_OPS}/shopee/recommendations/sim-priors"),
    ("POST", f"{_OPS}/shopee/recommendations/sim-priors"),
    ("POST", f"{_OPS}/proposals/{{proposal_id}}/revise"),
    ("GET", f"{_OPS}/shopee/recommendations/plans"),
    ("GET", f"{_OPS}/shopee/recommendations/plans/{{plan_id}}"),
)
#: Kept on purpose (owner D554): a caller exists or the route is a break-glass tool.
KEPT_ROUTES = (
    ("GET", "/v1/demo/photos/{shop_id}/{token}"),
    ("POST", f"{_OPS}/shopee/recommendations/requeue"),
    ("POST", f"{_OPS}/shopee/recommendations/backfill-codes"),
    ("GET", "/v1/orders"),
    ("GET", f"{_OPS}/shopee/recommendations/plans/code/{{code}}"),
)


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


def test_the_retired_routes_are_absent_from_the_app() -> None:
    routes = _app_routes()
    assert ("GET", "/v1/demo/analysis") in routes, "the route walk found no /v1 routes"
    for method, path in REMOVED_ROUTES:
        assert (method, path) not in routes, f"{method} {path} is still registered"


def test_the_kept_routes_are_still_registered() -> None:
    routes = _app_routes()
    for method, path in KEPT_ROUTES:
        assert (method, path) in routes, f"{method} {path} was removed but is on the keep list"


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
