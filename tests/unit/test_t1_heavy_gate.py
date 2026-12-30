"""T1 heavy-route gate (S1 2026-12-29): the list is pinned, a waiting request holds no connection
(it never reaches the handler or its dependencies), and a capped wait answers 503 + Retry-After."""

from __future__ import annotations

import asyncio
import logging

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from juli_backend.api import heavy_gate
from juli_backend.api.heavy_gate import HEAVY_ROUTES, HeavyRouteGateMiddleware, is_heavy

PINNED = (
    "/v1/demo/shopee/channel-split",
    "/v1/demo/shopee/channel-split/products",
    "/v1/demo/shopee/metric-view",
    "/v1/demo/shopee/matrix",
    "/v1/demo/shopee/kol-section",
    "/v1/demo/shopee/exports/tong-quan.xlsx",
    "/v1/demo/shopee/exports/ke-hoach.xlsx",
    "/v1/demo/shopee/recommendations",
    "/v1/demo/shopee/recommendations/plan",
)


def test_the_heavy_route_list_is_pinned():
    assert HEAVY_ROUTES == PINNED, "a change to the heavy list is a reviewed change: update both"


def test_every_heavy_route_is_a_real_get_route_of_the_app():
    """Against the served app's effective route table (see test_route_auth_invariant: newer
    FastAPI resolves included routers lazily, through iter_route_contexts)."""
    from juli_backend.api.main import app

    try:
        from fastapi.routing import iter_route_contexts
    except ImportError:  # older FastAPI: app.routes is already flat
        routes = list(app.routes)
    else:
        routes = list(iter_route_contexts(app.routes))
    gets = {r.path for r in routes if "GET" in (getattr(r, "methods", None) or set())}
    assert len(gets) > 50, "the route walk found almost nothing: the walk is broken"
    assert set(HEAVY_ROUTES) <= gets, set(HEAVY_ROUTES) - gets


def test_only_heavy_gets_are_gated():
    assert is_heavy("GET", "/v1/demo/shopee/channel-split/") is True
    assert is_heavy("POST", "/v1/demo/shopee/recommendations/plan") is False
    assert is_heavy("GET", "/v1/demo/shopee/recommendations/execution") is False
    assert is_heavy("GET", "/v1/demo/juli/conversations") is False


def _app(entered: list[str], release: asyncio.Event, *, limit: int, wait: float):
    async def heavy(request: Request) -> JSONResponse:
        entered.append("heavy")  # where the session dependency would check out a connection
        await release.wait()
        return JSONResponse({"ok": True})

    async def light(request: Request) -> JSONResponse:
        entered.append("light")
        return JSONResponse({"ok": True})

    app = Starlette(
        routes=[
            Route("/v1/demo/shopee/channel-split", heavy),
            Route("/v1/demo/juli/conversations", light),
        ]
    )
    app.add_middleware(HeavyRouteGateMiddleware, limit=limit, wait_seconds=wait)
    return app


async def test_a_waiting_heavy_request_never_reaches_its_handler_and_light_routes_pass():
    entered: list[str] = []
    release = asyncio.Event()
    app = _app(entered, release, limit=1, wait=5)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        first = asyncio.create_task(c.get("/v1/demo/shopee/channel-split"))
        second = asyncio.create_task(c.get("/v1/demo/shopee/channel-split"))
        await asyncio.sleep(0.1)
        assert entered == ["heavy"]  # the second waits in the gate: no handler, no connection
        assert (await c.get("/v1/demo/juli/conversations")).status_code == 200
        release.set()
        assert (await first).status_code == 200
        assert (await second).status_code == 200
    assert entered.count("heavy") == 2


async def test_a_capped_wait_answers_503_with_retry_after_and_logs_the_route(caplog):
    entered: list[str] = []
    release = asyncio.Event()
    app = _app(entered, release, limit=1, wait=0.1)
    caplog.set_level(logging.WARNING, logger=heavy_gate.__name__)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        first = asyncio.create_task(c.get("/v1/demo/shopee/channel-split"))
        await asyncio.sleep(0.05)
        busy = await c.get("/v1/demo/shopee/channel-split")
        release.set()
        await first
    assert busy.status_code == 503
    assert busy.headers["retry-after"] == str(heavy_gate.RETRY_AFTER_SECONDS)
    assert busy.json()["code"] == "busy"
    rec = [r for r in caplog.records if r.getMessage() == heavy_gate.REJECTED_EVENT]
    assert rec and rec[0].route == "/v1/demo/shopee/channel-split"


async def test_a_handler_that_raises_gives_its_slot_back():
    async def boom(request: Request) -> JSONResponse:
        raise RuntimeError("handler failed")

    app = Starlette(routes=[Route("/v1/demo/shopee/channel-split", boom)])
    app.add_middleware(HeavyRouteGateMiddleware, limit=1, wait_seconds=0.2)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        for _ in range(3):  # with a leaked slot the 2nd would wait 0.2 s and answer 503
            assert (await c.get("/v1/demo/shopee/channel-split")).status_code == 500


def test_a_bad_setting_keeps_the_default(monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger=heavy_gate.__name__)
    for raw in ("six", "0", "-1", "50", "nan", ""):
        monkeypatch.setenv("API_HEAVY_ROUTE_LIMIT", raw)
        assert heavy_gate.env_knob("API_HEAVY_ROUTE_LIMIT", 6, minimum=1, maximum=9) == 6, raw
    monkeypatch.setenv("API_HEAVY_ROUTE_LIMIT", "4")
    assert heavy_gate.env_knob("API_HEAVY_ROUTE_LIMIT", 6, minimum=1, maximum=9) == 4
    monkeypatch.delenv("API_HEAVY_ROUTE_LIMIT")
    assert heavy_gate.env_knob("API_HEAVY_ROUTE_LIMIT", 6, minimum=1, maximum=9) == 6
    bad = [r for r in caplog.records if r.getMessage() == "heavy_route_gate_bad_setting"]
    assert len(bad) == 6
