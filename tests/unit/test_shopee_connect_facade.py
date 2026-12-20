"""SAPI-C1 rework 5: the Shopee connect code respects the import-boundary contract.

``.importlinter.toml`` allows ``api -> services`` and ``workers -> services`` but not
``workers -> integrations``, and caps a cross-package import at
``juli_backend.<top>.<child>`` (``max_cross_package_depth = 2``). So the route and the worker
tasks reach Shopee through ``juli_backend.services.shopee_connect`` only, and that facade reaches
``juli_backend.integrations.shopee`` at depth 2 (the package re-exports its public surface).

The repo's AST boundary checker was archived with the legacy loop (D340), so this test pins the
rule for these modules until a live checker returns.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2] / "backend/src/juli_backend"
CALLERS = [
    "api/routes/auth_shopee.py",
    "workers/tasks/shopee_credential_refresh.py",
    "workers/tasks/shopee_grant_expiry_notice.py",
]
FACADE = "services/shopee_connect/__init__.py"


def _imports(relative: str, *, with_names: bool = True) -> list[str]:
    tree = ast.parse((ROOT / relative).read_text())
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
            if with_names:  # ``from juli_backend.services import shopee_connect`` = a submodule
                names.extend(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
    return names


@pytest.mark.parametrize("relative", CALLERS)
def test_callers_reach_shopee_only_through_the_service_facade(relative):
    modules = _imports(relative)
    assert not [m for m in modules if m.startswith("juli_backend.integrations")], relative
    assert "juli_backend.services.shopee_connect" in modules, relative


def test_the_facade_reaches_the_integration_at_depth_two():
    modules = _imports(FACADE, with_names=False)
    assert [m for m in modules if m.startswith("juli_backend.integrations")] == [
        "juli_backend.integrations.shopee"
    ]


def test_the_facade_is_the_same_objects_as_the_integration():
    from juli_backend.integrations.shopee import apps, errors, grants
    from juli_backend.services import shopee_connect

    assert shopee_connect.env_auth_for_app is grants.env_auth_for_app
    assert shopee_connect.read_grant_expiry is grants.read_grant_expiry
    assert shopee_connect.probe_ams_terms is grants.probe_ams_terms
    assert shopee_connect.open_client is grants.open_client
    assert shopee_connect.REGISTRY is apps.REGISTRY
    assert shopee_connect.credentials_from_env is apps.credentials_from_env
    assert shopee_connect.ShopeeError is errors.ShopeeError
