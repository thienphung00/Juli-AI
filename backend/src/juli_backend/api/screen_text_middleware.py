"""Rewrite the strings of the demo / ops screens' JSON answers into the screen number format.

Only JSON answers under ``/demo/`` and ``/ops/`` pass through ``screen_text``; exports (not
JSON), the Connector (``/ingest``, ``/connector``) and fill-job rows keep the old format.
"""

from __future__ import annotations

import json

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from juli_backend.services.screen_text import screen_json

_SCREEN_MARKERS = ("/demo/", "/ops/")
_EXCLUDED = ("/ingest", "/connector", "fill-jobs", "/fill", "/export")


def is_screen_path(path: str) -> bool:
    return any(m in path for m in _SCREEN_MARKERS) and not any(x in path for x in _EXCLUDED)


class ScreenTextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not is_screen_path(scope["path"]):
            await self.app(scope, receive, send)
            return
        start: Message | None = None
        chunks: list[bytes] = []
        passthrough = False

        async def wrapper(message: Message) -> None:
            nonlocal start, passthrough
            if passthrough:
                await send(message)
                return
            if message["type"] == "http.response.start":
                headers = {k.lower(): v for k, v in message.get("headers", [])}
                is_json = headers.get(b"content-type", b"").startswith(b"application/json")
                if not is_json or headers.get(b"content-encoding"):
                    passthrough = True
                    await send(message)
                    return
                start = message
                return
            chunks.append(message.get("body", b""))
            if message.get("more_body"):
                return
            body = b"".join(chunks)
            try:
                body = json.dumps(
                    screen_json(json.loads(body)), ensure_ascii=False, separators=(",", ":")
                ).encode()
            except ValueError:
                pass
            assert start is not None
            headers = [(k, v) for k, v in start["headers"] if k.lower() != b"content-length"]
            headers.append((b"content-length", str(len(body)).encode()))
            await send({**start, "headers": headers})
            await send({"type": "http.response.body", "body": body})

        await self.app(scope, receive, wrapper)
