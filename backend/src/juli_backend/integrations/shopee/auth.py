"""Shopee authorization for one Juli app: links, code exchange, refresh (spec v3 §6.7).

- ``authorize_url(redirect_uri, state)``: Shopee's seller authorization page with ``partner_id,
  auth_type=seller, redirect_uri, response_type=code, state`` (the host verified in SAPI-V0);
- ``exchange_code(code, shop_id=... | main_account_id=...)``: ``POST /api/v2/auth/token/get``
  (code single use, valid 10 min);
- ``refresh_access_token(refresh_token, shopee_shop_id)``: ``POST /api/v2/auth/access_token/get``
  (access 4 h; the refresh token is single use and rotates on every call);
- ``cancel_authorization_url(redirect)``: the v2 ``shop/cancel_auth_partner`` link through which
  a seller withdraws the app; Shopee sends the browser back to ``redirect``.

Synchronous on purpose: callers run it in a worker thread (``asyncio.to_thread``), like the
TikTok auth. Token calls are public-signed with the app's partner key. Never logs a code, a
token or the key; a Shopee error raises a typed error carrying ``request_id``.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlencode

import httpx

from juli_backend.integrations.shopee.apps import ShopeeAppCredentials, authorize_host
from juli_backend.integrations.shopee.errors import ShopeeTransportError, error_from_body
from juli_backend.integrations.shopee.signing import sign_public

logger = logging.getLogger(__name__)

TOKEN_GET_PATH = "/api/v2/auth/token/get"
TOKEN_REFRESH_PATH = "/api/v2/auth/access_token/get"
CANCEL_AUTH_PATH = "/api/v2/shop/cancel_auth_partner"
DEFAULT_TIMEOUT = httpx.Timeout(10.0, connect=5.0)


class ShopeeAuth:
    def __init__(
        self,
        *,
        app: str,
        credentials: ShopeeAppCredentials,
        environment: str,
        base_url: str,
        http: httpx.Client | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.app = app
        self.environment = environment
        self._credentials = credentials
        self._base_url = base_url.rstrip("/")
        self._http = http
        self._clock = clock

    def authorize_url(self, redirect_uri: str, state: str) -> str:
        query = urlencode(
            {
                "partner_id": self._credentials.partner_id,
                "auth_type": "seller",
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "state": state,
            }
        )
        return f"{authorize_host(self.environment)}/auth?{query}"

    def cancel_authorization_url(self, redirect: str) -> str:
        timestamp = int(self._clock())
        query = urlencode(
            {
                "partner_id": self._credentials.partner_id,
                "timestamp": timestamp,
                "sign": self._sign(CANCEL_AUTH_PATH, timestamp),
                "redirect": redirect,
            }
        )
        return f"{self._base_url}{CANCEL_AUTH_PATH}?{query}"

    def exchange_code(
        self,
        code: str,
        *,
        shop_id: int | None = None,
        main_account_id: int | None = None,
    ) -> dict[str, Any]:
        if (shop_id is None) == (main_account_id is None):
            raise ValueError("exchange_code needs exactly one of shop_id or main_account_id")
        body: dict[str, Any] = {"code": code, "partner_id": self._credentials.partner_id}
        if shop_id is not None:
            body["shop_id"] = shop_id
        else:
            body["main_account_id"] = main_account_id
        return self._post(TOKEN_GET_PATH, body)

    def refresh_access_token(self, refresh_token: str, shopee_shop_id: int) -> dict[str, Any]:
        body = {
            "refresh_token": refresh_token,
            "partner_id": self._credentials.partner_id,
            "shop_id": shopee_shop_id,
        }
        return self._post(TOKEN_REFRESH_PATH, body)

    def _sign(self, path: str, timestamp: int) -> str:
        return sign_public(
            self._credentials.partner_id, self._credentials.partner_key, path, timestamp
        )

    def _post(self, path: str, body: Mapping[str, Any]) -> dict[str, Any]:
        timestamp = int(self._clock())
        params: dict[str, str | int] = {
            "partner_id": self._credentials.partner_id,
            "timestamp": timestamp,
            "sign": self._sign(path, timestamp),
        }
        http = self._http or httpx.Client(timeout=DEFAULT_TIMEOUT)
        try:
            resp = http.post(
                f"{self._base_url}{path}", params=params, json=dict(body), timeout=DEFAULT_TIMEOUT
            )
        except httpx.HTTPError as exc:
            logger.warning(
                "shopee_auth_transport_error",
                extra={
                    "shopee_app": self.app,
                    "shopee_path": path,
                    "error_type": type(exc).__name__,
                },
            )
            raise ShopeeTransportError("transport_error", type(exc).__name__) from None
        finally:
            if self._http is None:
                http.close()
        try:
            payload = resp.json()
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        error = error_from_body(payload, resp.status_code)
        logger.info(
            "shopee_auth_call",
            extra={
                "shopee_app": self.app,
                "shopee_path": path,
                "http_status": resp.status_code,
                "shopee_request_id": payload.get("request_id"),
                "shopee_error": error.error if error is not None else None,
            },
        )
        if error is not None:
            raise error
        return payload
