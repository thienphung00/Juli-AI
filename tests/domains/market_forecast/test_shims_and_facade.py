"""Market lives in ``features/market``; forecast is still in ``domains/market_forecast``.

Old paths are shims.

Phase 2 Wave C step 1 (D453): an old import path is the SAME module object as the new one
(``sys.modules`` alias), so string patch targets and router identity keep working until Phase 5.
"""

from __future__ import annotations

import importlib

import pytest

DOMAIN = "juli_backend.domains.market_forecast"  # forecast half, still here until phase 2
MARKET = "juli_backend.features.market"

# old dotted path -> new dotted path
MOVED = {
    "juli_backend.services.forecast.noise": f"{DOMAIN}.services.forecast.noise",
    "juli_backend.services.forecast.triggers": f"{DOMAIN}.services.forecast.triggers",
    "juli_backend.services.market_stats": f"{MARKET}.services.market_stats",
    "juli_backend.services.shop_keywords.collection": f"{MARKET}.services.keywords.collection",
    "juli_backend.services.shop_keywords.dashboard": f"{MARKET}.services.keywords.dashboard",
    "juli_backend.services.shop_keywords.metrics": f"{MARKET}.services.keywords.metrics",
    "juli_backend.models.market": f"{MARKET}.models.market",
    "juli_backend.api.routes.demo_shopee_market": f"{MARKET}.api.demo_shopee_market",
    "juli_backend.api.routes.ops_shopee_market": f"{MARKET}.api.ops_shopee_market",
    "juli_backend.api.routes.shopee_market_common": f"{MARKET}.api.shopee_market_common",
    # the domain paths of the market half (W3 move to features/market)
    f"{DOMAIN}.facade": f"{MARKET}.facade",
    f"{DOMAIN}.services.market_stats": f"{MARKET}.services.market_stats",
    f"{DOMAIN}.services.keywords.collection": f"{MARKET}.services.keywords.collection",
    f"{DOMAIN}.services.keywords.dashboard": f"{MARKET}.services.keywords.dashboard",
    f"{DOMAIN}.services.keywords.metrics": f"{MARKET}.services.keywords.metrics",
    f"{DOMAIN}.models.market": f"{MARKET}.models.market",
    f"{DOMAIN}.api.demo_shopee_market": f"{MARKET}.api.demo_shopee_market",
    f"{DOMAIN}.api.ops_shopee_market": f"{MARKET}.api.ops_shopee_market",
    f"{DOMAIN}.api.ops_shopee_keywords": f"{MARKET}.api.ops_shopee_keywords",
    f"{DOMAIN}.api.shopee_market_common": f"{MARKET}.api.shopee_market_common",
}


@pytest.mark.parametrize(("old", "new"), sorted(MOVED.items()))
def test_old_path_is_the_same_module_object(old: str, new: str) -> None:
    assert importlib.import_module(old) is importlib.import_module(new)


@pytest.mark.parametrize("old", sorted(MOVED))
def test_old_path_is_a_shim_file(old: str) -> None:
    from pathlib import Path

    import juli_backend

    rel = Path(*old.split(".")[1:]).with_suffix(".py")
    text = (Path(juli_backend.__file__).parent / rel).read_text(encoding="utf-8")
    assert "sys.modules[__name__]" in text


def test_string_patch_target_hits_the_live_code(monkeypatch: pytest.MonkeyPatch) -> None:
    new = importlib.import_module(f"{DOMAIN}.services.forecast.triggers")
    monkeypatch.setattr("juli_backend.services.forecast.triggers.clears_band", lambda *a: "hit")
    assert new.clears_band(1, 2) == "hit"


def test_router_identity_is_kept() -> None:
    for old, new in MOVED.items():
        if "routes" in old and "common" not in old:
            assert importlib.import_module(old).router is importlib.import_module(new).router


def test_keyword_board_route_is_registered_once_on_the_ops_router() -> None:
    mod = importlib.import_module("juli_backend.api.routes.ops_shopee_keywords")

    routes = list(mod.router.routes)
    paths = [(getattr(r, "path"), sorted(getattr(r, "methods"))) for r in routes]
    assert paths[0] == ("/ops/shops/{shop_id}/shopee/keywords", ["GET"])
    board = importlib.import_module(f"{MARKET}.api.ops_shopee_keywords")
    assert getattr(routes[0], "endpoint") is board.ops_shopee_keywords


def test_facade_exports_the_consumer_surface() -> None:
    facade = importlib.import_module(f"{MARKET}.facade")
    for name in (
        "within_noise",
        "period_band",
        "MIN_PCT",
        "NON_UPLIFT_KINDS",
        "LeverForecast",
        "trg",
        "market_stats",
    ):
        assert hasattr(facade, name), name
    noise = importlib.import_module("juli_backend.services.forecast.noise")

    assert facade.within_noise is noise.within_noise


def test_module_doc_exists() -> None:
    from pathlib import Path

    import juli_backend

    doc = Path(juli_backend.__file__).parent / "features/market/MODULE.md"
    assert doc.is_file() is True


def test_forecast_stays_pure() -> None:
    import ast
    from pathlib import Path

    import juli_backend

    root = Path(juli_backend.__file__).parent / "domains/market_forecast/services/forecast"
    files = list(root.glob("*.py"))
    assert len(files) >= 3
    banned: list[tuple[str, str]] = []
    for path in files:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            mods = []
            if isinstance(node, ast.ImportFrom) and node.module:
                mods = [node.module]
            elif isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            for mod in mods:
                if mod.startswith(
                    ("sqlalchemy", "juli_backend.models", "juli_backend.repositories")
                ) or mod.startswith("juli_backend.database"):
                    banned.append((path.name, mod))
    assert banned == []


def test_route_key_of_moved_handlers_is_the_pre_move_key() -> None:
    """The reviewer gate keys endpoints by ``route_key``; the move must not change it."""
    from juli_backend.api.reviewer import route_key

    for name in ("demo_shopee_market", "ops_shopee_market", "ops_shopee_keywords"):
        router = importlib.import_module(f"juli_backend.api.routes.{name}").router
        endpoints = [getattr(r, "endpoint") for r in router.routes if hasattr(r, "endpoint")]
        assert endpoints
        if name == "ops_shopee_keywords":
            endpoints = endpoints[:1]
        keys = [route_key(e) for e in endpoints]
        assert [k.split(":")[0] for k in keys if k] == [f"juli_backend.api.routes.{name}"] * len(
            endpoints
        )


def _all_module_paths() -> list[str]:
    extra = [
        f"{MARKET}.services.keywords",
        f"{MARKET}.models",
    ]
    return sorted({*MOVED, *MOVED.values(), *extra})


@pytest.mark.parametrize("module", _all_module_paths())
def test_cold_import_of_every_old_and_new_path(module: str) -> None:
    """A fresh process imports each path without ``juli_backend.models`` loaded first."""
    import subprocess
    import sys

    done = subprocess.run(
        [sys.executable, "-c", f"import {module}"], capture_output=True, text=True, timeout=120
    )
    assert (done.returncode, done.stderr[-400:]) == (0, "")


def test_shim_set_is_exactly_moved() -> None:
    """Ratchet (D453 1): the shim files aliasing this module's code are the ``MOVED`` set, no more.

    A new shim must be added to ``MOVED`` on purpose; a Phase 5 removal shrinks both.
    """
    import re
    from pathlib import Path

    import juli_backend

    root = Path(juli_backend.__file__).parent
    found: set[str] = set()
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "sys.modules[__name__] = _moved" not in text:
            continue
        match = re.search(r"^from ([\w.]+) import (\w+) as _moved$", text, re.M)
        if match and (f"{match[1]}.{match[2]}" in MOVED.values()):
            found.add("juli_backend." + ".".join(path.relative_to(root).with_suffix("").parts))
    assert found == set(MOVED)
