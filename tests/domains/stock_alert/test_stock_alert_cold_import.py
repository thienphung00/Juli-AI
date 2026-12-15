"""Every stock alert module, old path and new, imports as the FIRST import of a fresh process.

In-process tests cannot see an import cycle: conftest has already loaded ``juli_backend.models``.
"""

from __future__ import annotations

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.domains.stock_alert.test_stock_alert_shims import MOVED, NEW, REPO

PACKAGES = (
    "juli_backend.services.stock_alert",
    NEW,
    f"{NEW}.facade",
    f"{NEW}.services",
    f"{NEW}.models",
    f"{NEW}.api",
    f"{NEW}.workers",
)
MODULES = sorted({*MOVED, *MOVED.values(), *PACKAGES})


def _cold_import(module: str) -> tuple[str, int, str]:
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(REPO / "backend" / "src"), str(REPO)]),
        "DATABASE_URL": "",
    }
    done = subprocess.run(
        [sys.executable, "-c", f"import {module}"],
        capture_output=True,
        text=True,
        env=env,
        cwd=REPO,
        timeout=120,
        check=False,
    )
    return module, done.returncode, done.stderr


@pytest.mark.timeout(300)
def test_every_stock_alert_module_imports_first_in_a_fresh_process() -> None:
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_cold_import, MODULES))

    failed = {m: (err.strip().splitlines() or [str(code)])[-1] for m, code, err in results if code}
    assert len(results) == len(MODULES) >= 30
    assert failed == {}
