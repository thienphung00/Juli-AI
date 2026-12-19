"""The one Shopee API client for the three apps (spec v3 §6.1 row 3, D529).

``ShopeeClient(app, credentials, base_url, grant).call(path, params=..., body=...)`` signs a
shop API call with the app's partner key and the grant's access token, and maps Shopee's answer:

- ``error_auth`` / ``invalid_acceess_token``: ONE reactive refresh through the grant, ONE retry;
  a second refusal, or a refresh that ended in ``needs_reauth``, raises :class:`ShopeeAuthError`;
- ``error_system_busy`` / ``error_inner`` / transport 5xx: backoff 1 s, 2 s, ... up to
  ``max_attempts`` tries, then :class:`ShopeeBusyError` / :class:`ShopeeTransportError`;
- AMS terms not accepted: the grant's ``terms_pending`` is set, :class:`ShopeeTermsPendingError`
  (the grant stays ``active``);
- ``request_id`` is captured on every response (logged, and carried on errors).

The client refuses a module its app does not own before any HTTP. Timeouts: 10 s per request.
The access token and partner key never reach a log line or an error message.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from juli_backend.integrations.shopee.apps import ShopeeAppCredentials, ensure_app_owns
from juli_backend.integrations.shopee.errors import (
    ShopeeAuthError,
    ShopeeError,
    ShopeeTermsPendingError,
    ShopeeTransportError,
    error_from_body,
)
from juli_backend.integrations.shopee.signing import sign_shop

logger = logging.getLogger(__name__)

#: Shopee takes the access token and signature in the QUERY string, and httpx logs every
#: request URL at INFO ("HTTP Request: GET https://...?access_token=..."). This filter on the
#: ``httpx`` logger masks both before any handler sees the record (found by SEC's log test).
_SECRET_QUERY = re.compile(r"((?:access_token|refresh_token|sign|code)=)[^&\s\"']+")


class _RedactShopeeQuery(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 -- a malformed record is left as it is
            return True
        redacted = _SECRET_QUERY.sub(r"\1***", message)
        if redacted != message:
            record.msg = redacted
            record.args = None
        return True


def install_httpx_redaction() -> None:
    """Idempotent: one redaction filter on the ``httpx`` logger."""
    httpx_logger = logging.getLogger("httpx")
    if not any(isinstance(f, _RedactShopeeQuery) for f in httpx_logger.filters):
        httpx_logger.addFilter(_RedactShopeeQuery())


install_httpx_redaction()

DEFAULT_TIMEOUT = httpx.Timeout(10.0, connect=5.0)
DEFAULT_MAX_ATTEMPTS = 3
_BACKOFF_BASE_SECONDS = 1.0


class GrantHandle(Protocol):
    """What the client needs from one stored grant (shop, app)."""

    app: str
    shopee_shop_id: int

    async def access_token(self) -> str: ...

    async def force_refresh(self) -> str | None:
        """Refresh now; the new access token, or ``None`` when the grant needs re-auth."""
        ...

    async def set_terms_pending(self, pending: bool) -> None: ...


@dataclass(frozen=True)
class ShopeeResponse:
    body: dict[str, Any]
    request_id: str | None


class ShopeeClient:
    def __init__(
        self,
        *,
        app: str,
        credentials: ShopeeAppCredentials,
        base_url: str,
        grant: GrantHandle,
        http: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.time,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ) -> None:
        self._app = app
        self._credentials = credentials
        self._base_url = base_url.rstrip("/")
        self._grant = grant
        self._http = http
        self._sleep = sleep
        self._clock = clock
        self._max_attempts = max_attempts

    @property
    def app(self) -> str:
        return self._app

    async def call(
        self,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        body: Mapping[str, Any] | None = None,
    ) -> ShopeeResponse:
        """One shop API call: GET with ``params``, or POST with a JSON ``body``."""
        ensure_app_owns(self._app, path)
        refreshed = False
        attempt = 0
        while True:
            attempt += 1
            token = await self._grant.access_token()
            status, payload = await self._send(path, token, params, body)
            error = error_from_body(payload, status)
            request_id = _request_id(payload)
            self._log(path, status, request_id, error)
            if error is None:
                return ShopeeResponse(body=payload, request_id=request_id)
            if isinstance(error, ShopeeAuthError) and not refreshed:
                refreshed = True
                if await self._grant.force_refresh() is None:
                    raise error
                continue
            if isinstance(error, ShopeeTermsPendingError):
                await self._grant.set_terms_pending(True)
                raise error
            if error.transient and attempt < self._max_attempts:
                await self._sleep(_BACKOFF_BASE_SECONDS * 2 ** (attempt - 1))
                continue
            raise error

    async def _send(
        self,
        path: str,
        token: str,
        params: Mapping[str, Any] | None,
        body: Mapping[str, Any] | None,
    ) -> tuple[int, dict[str, Any]]:
        timestamp = int(self._clock())
        shop_id = self._grant.shopee_shop_id
        query: dict[str, Any] = dict(params or {})
        query.update(
            partner_id=self._credentials.partner_id,
            timestamp=timestamp,
            access_token=token,
            shop_id=shop_id,
            sign=sign_shop(
                self._credentials.partner_id,
                self._credentials.partner_key,
                path,
                timestamp,
                token,
                shop_id,
            ),
        )
        url = f"{self._base_url}{path}"
        http = self._http or httpx.AsyncClient(timeout=DEFAULT_TIMEOUT)
        try:
            if body is None:
                resp = await http.get(url, params=query, timeout=DEFAULT_TIMEOUT)
            else:
                resp = await http.post(url, params=query, json=dict(body), timeout=DEFAULT_TIMEOUT)
        except httpx.HTTPError as exc:
            # type only: an httpx message can carry the URL, and the URL carries the token
            return 599, {"error": "", "message": type(exc).__name__}
        finally:
            if self._http is None:
                await http.aclose()
        try:
            payload = resp.json()
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        return resp.status_code, payload

    def _log(self, path: str, status: int, request_id: str | None, error: ShopeeError | None):
        logger.info(
            "shopee_api_call",
            extra={
                "shopee_app": self._app,
                "shopee_path": path,
                "http_status": status,
                "shopee_request_id": request_id,
                "shopee_error": error.error if error is not None else None,
            },
        )


def _request_id(payload: Mapping[str, Any]) -> str | None:
    value = payload.get("request_id")
    return str(value) if value else None


__all__ = ["GrantHandle", "ShopeeClient", "ShopeeResponse", "ShopeeTransportError"]
