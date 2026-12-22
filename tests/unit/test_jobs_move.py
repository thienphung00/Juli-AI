"""The jobs files live in ``jobs/``; their old ``workers/`` paths are shims (W3, ETL-MC-leaf).

Same pattern as ``tests/domains/market_forecast/test_shims_and_facade.py``: an old import path is
the SAME module object as the new one, the shim set is an identity set that may only shrink, and
the Celery registry (task names, beat table, routes) is exactly what it was before the move.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import juli_backend

ROOT = Path(juli_backend.__file__).parent
BASELINE = Path(__file__).parent / "fixtures" / "celery_registry_baseline.json"

TOP = (
    "celery_app",
    "agent_broker_guard",
    "agent_runtime_boot",
    "dispatch_binding",
    "reviewer_mark",
    "tenant_context_wrapper",
    "shop_chain",
)
TASKS = (
    "database",
    "ops_audit_retention",
    "ops_openai_alert",
    "privacy_account_purge",
    "reaper",
    "shop_chain",
)
# old dotted path -> new dotted path
MOVED = {f"juli_backend.workers.{n}": f"juli_backend.jobs.{n}" for n in TOP} | {
    f"juli_backend.workers.tasks.{n}": f"juli_backend.jobs.tasks.{n}" for n in TASKS
}

_REGISTRY = """
import json
from juli_backend.workers.celery_app import celery_app
celery_app.loader.import_default_modules()
c = celery_app.conf
print(json.dumps({
    "tasks": sorted(t for t in celery_app.tasks if not t.startswith("celery.")),
    "beat": {k: {"task": v["task"], "schedule": repr(v["schedule"]), "args": repr(v.get("args")),
                 "options": repr(v.get("options"))} for k, v in sorted(c.beat_schedule.items())},
    "task_routes": {k: repr(v) for k, v in sorted((c.task_routes or {}).items())},
}, sort_keys=True))
"""


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)
    env["DATABASE_URL"] = ""
    env.setdefault("SUPABASE_JWT_SECRET", "test-jwt-secret-collection-default")
    env.setdefault("SUPABASE_URL", "https://test-project.supabase.co")
    return env


@pytest.mark.parametrize(("old", "new"), sorted(MOVED.items()))
def test_old_path_is_the_same_module_object(old: str, new: str) -> None:
    assert importlib.import_module(old) is importlib.import_module(new)


@pytest.mark.parametrize("old", sorted(MOVED))
def test_old_path_is_a_shim_file(old: str) -> None:
    rel = Path(*old.split(".")[1:]).with_suffix(".py")
    assert "sys.modules[__name__] = _moved" in (ROOT / rel).read_text(encoding="utf-8")


def test_shim_set_is_exactly_moved() -> None:
    """Ratchet (D453 1): the shims aliasing jobs code are the ``MOVED`` set, no more."""
    found: set[str] = set()
    for path in ROOT.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "sys.modules[__name__] = _moved" not in text:
            continue
        match = re.search(r"^from ([\w.]+) import (\w+) as _moved$", text, re.M)
        if match and f"{match[1]}.{match[2]}" in MOVED.values():
            found.add("juli_backend." + ".".join(path.relative_to(ROOT).with_suffix("").parts))
    assert found == set(MOVED)


def test_string_patch_target_hits_the_live_code(monkeypatch: pytest.MonkeyPatch) -> None:
    new = importlib.import_module("juli_backend.jobs.tasks.database")
    monkeypatch.setattr("juli_backend.workers.tasks.database.get_async_database_url", lambda: "x")
    assert new.get_async_database_url() == "x"


def test_celery_registry_is_what_it_was_before_the_move() -> None:
    """Task names, the beat table and the routes, read in a fresh worker interpreter."""
    out = subprocess.run(
        [sys.executable, "-c", _REGISTRY], capture_output=True, text=True, env=_env(), timeout=120
    )
    assert out.returncode == 0, out.stderr[-2000:]
    now = json.loads(out.stdout.strip().splitlines()[-1])
    before = json.loads(BASELINE.read_text(encoding="utf-8"))
    assert now["tasks"] == before["tasks"]
    assert now["beat"] == before["beat"]
    assert now["task_routes"] == before["task_routes"]
    assert (
        len(before["tasks"]) >= 50 and len(before["beat"]) >= 20
    )  # a vacuous baseline is a failure


@pytest.mark.parametrize("module", sorted({*MOVED, *MOVED.values()}))
def test_cold_import_of_every_old_and_new_path(module: str) -> None:
    out = subprocess.run(
        [sys.executable, "-c", f"import importlib; importlib.import_module({module!r})"],
        capture_output=True,
        text=True,
        env=_env(),
        timeout=120,
    )
    assert out.returncode == 0, out.stderr[-1500:]
