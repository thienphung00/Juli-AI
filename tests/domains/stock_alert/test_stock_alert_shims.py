"""Stock alert moved to ``juli_backend.domains.stock_alert`` (split Phase 2, Wave C step 1).

Every old import path is a ``sys.modules`` alias of the moved module (the same object, so a
monkeypatch by dotted string and the routers ``api/app.py`` mounts hit the live code), the facade
exports what other modules use, and the ``[forbidden.stock_alert]`` contract exists.
"""

from __future__ import annotations

import importlib
import sys
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
NEW = "juli_backend.domains.stock_alert"
SERVICES = (
    "cards", "compose", "data", "eligibility", "forecast", "history", "job", "links", "mail",
    "recipients", "restock", "settings", "stock_basis", "unsubscribe",
)  # fmt: skip
MOVED: dict[str, str] = {
    **{f"juli_backend.services.stock_alert.{m}": f"{NEW}.services.{m}" for m in SERVICES},
    "juli_backend.models.stock_alert": f"{NEW}.models.stock_alert",
    "juli_backend.api.routes.demo_stock_alert": f"{NEW}.api.demo_stock_alert",
    "juli_backend.api.routes.ops_stock_alert": f"{NEW}.api.ops_stock_alert",
    "juli_backend.workers.tasks.stock_alert": f"{NEW}.workers.stock_alert",
}


@pytest.mark.parametrize(("old", "new"), sorted(MOVED.items()))
def test_the_old_path_is_the_moved_module(old: str, new: str) -> None:
    moved = importlib.import_module(new)

    assert importlib.import_module(old) is moved
    assert sys.modules[old] is moved
    assert moved.__name__ == new


def test_a_patch_by_old_dotted_string_hits_the_live_code(monkeypatch: pytest.MonkeyPatch) -> None:
    from juli_backend.domains.stock_alert.services import job

    sentinel = object()
    monkeypatch.setattr("juli_backend.services.stock_alert.job.compose", sentinel)

    assert job.compose is sentinel


def test_app_mounts_the_moved_routers() -> None:
    from juli_backend.api.routes import demo_stock_alert, ops_stock_alert
    from juli_backend.domains.stock_alert.api import demo_stock_alert as demo
    from juli_backend.domains.stock_alert.api import ops_stock_alert as ops

    assert demo_stock_alert.router is demo.router
    assert demo_stock_alert.public_router is demo.public_router
    assert ops_stock_alert.router is ops.router


def test_the_daily_task_keeps_its_name() -> None:
    from juli_backend.workers.celery_app import celery_app
    from juli_backend.workers.tasks import stock_alert

    assert stock_alert.STOCK_ALERT_TASK == "juli_backend.stock_alert_daily"
    assert celery_app.tasks["juli_backend.stock_alert_daily"].name == stock_alert.STOCK_ALERT_TASK


def test_the_facade_exports_what_other_modules_use() -> None:
    facade = importlib.import_module(f"{NEW}.facade")

    assert sorted(facade.__all__) == sorted(
        [
            "COVER_DAYS", "LEAD_DAYS", "ShopeeStockHistory", "cards", "data", "forecast",
            "history", "is_sample_shop", "restock", "stock_basis", "stock_warnings",
        ]
    )  # fmt: skip
    for name in facade.__all__:
        assert getattr(facade, name) is not None, name


def test_the_forbidden_contract_is_declared() -> None:
    data = tomllib.loads((REPO / ".importlinter.toml").read_text(encoding="utf-8"))
    block = data["forbidden"]["stock_alert"]

    assert block["domain"] == NEW
    assert {f"{NEW}.services", f"{NEW}.models", f"{NEW}.api", f"{NEW}.workers"} <= set(
        block["internals"]
    )
