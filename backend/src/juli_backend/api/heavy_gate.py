"""At most a few heavy seller-screen requests at once per API process, so light routes keep a
connection (T1, S1 2026-12-29).

A heavy screen request holds one pooled connection for its whole run (150-200 statements). With
the API pool at 5 + 4, ten of them at once took every connection, and a light route
(``/juli/conversations``, ``shops/me``) waited behind them until the 10 s pool timeout (the local
load probe: 19 timeouts at 36 concurrent heavy requests, light p95 ~11 s).

:class:`HeavyRouteGateMiddleware` is pure ASGI, so it runs before routing and before every
dependency: a waiting request holds no connection (the session dependency, which applies the
tenant scope with ``SET LOCAL`` at ``api/dependencies.py``, has not run yet). A request that
cannot get a slot within :data:`HEAVY_WAIT_SECONDS` gets a 503 with ``Retry-After`` instead of
queuing forever, logged with its route. The pool is not raised (D785).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from typing import Any

logger = logging.getLogger(__name__)

#: The heavy seller-screen routes (GET, full path). One list, pinned by
#: ``tests/unit/test_t1_heavy_gate.py``; a new heavy screen route is added here.
HEAVY_ROUTES: tuple[str, ...] = (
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
_HEAVY = frozenset(HEAVY_ROUTES)


def env_knob(name: str, default: float, *, minimum: float, maximum: float) -> float:
    """A gate setting from the environment; a value that is not a number or lies outside
    [minimum, maximum] keeps the default (logged), so a typo never stops the API or gates all."""
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = float("nan")
    if not minimum <= value <= maximum:
        logger.warning("heavy_route_gate_bad_setting", extra={"setting": name})
        return default
    return value


#: Heavy requests running at once per process; the other connections of the 5 + 4 pool stay free.
HEAVY_LIMIT = int(env_knob("API_HEAVY_ROUTE_LIMIT", 6, minimum=1, maximum=9))
#: Longest wait for a slot, under the proxy's and the client's timeouts.
HEAVY_WAIT_SECONDS = env_knob("API_HEAVY_ROUTE_WAIT_SECONDS", 20.0, minimum=1, maximum=60)
RETRY_AFTER_SECONDS = 5
REJECTED_EVENT = "heavy_route_gate_rejected"

_slash = re.compile(r"/+$")


def is_heavy(method: str, path: str) -> bool:
    return method == "GET" and _slash.sub("", path) in _HEAVY


class HeavyRouteGateMiddleware:
    def __init__(
        self,
        app: Any,
        *,
        limit: int | None = None,
        wait_seconds: float | None = None,
    ) -> None:
        self.app = app
        self.limit = HEAVY_LIMIT if limit is None else limit
        self.wait_seconds = HEAVY_WAIT_SECONDS if wait_seconds is None else wait_seconds
        self._slots: asyncio.Semaphore | None = None

    def _semaphore(self) -> asyncio.Semaphore:
        if self._slots is None:  # created on the serving loop, on first use
            self._slots = asyncio.Semaphore(self.limit)
        return self._slots

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        path = scope.get("path", "")
        if scope.get("type") != "http" or not is_heavy(scope.get("method", ""), path):
            await self.app(scope, receive, send)
            return
        slots = self._semaphore()
        try:
            await asyncio.wait_for(slots.acquire(), timeout=self.wait_seconds)
        except TimeoutError:
            logger.warning(REJECTED_EVENT, extra={"route": path, "wait_s": self.wait_seconds})
            await _busy(send)
            return
        try:
            await self.app(scope, receive, send)
        finally:
            slots.release()


async def _busy(send: Any) -> None:
    body = json.dumps(
        {"detail": "Máy chủ đang bận, vui lòng thử lại sau ít giây.", "code": "busy"},
        ensure_ascii=False,
    ).encode()
    await send(
        {
            "type": "http.response.start",
            "status": 503,
            "headers": [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"retry-after", str(RETRY_AFTER_SECONDS).encode()),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
