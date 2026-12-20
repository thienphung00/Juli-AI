"""Typed Shopee errors and the one error mapping (spec v3 §6.1 row 3, §6.6 "AMS terms").

Shopee answers an application error as JSON ``{"error": "<code>", "message": ..., "request_id":
...}``, sometimes with HTTP 200, sometimes 4xx. The mapping:

- ``error_auth`` / ``invalid_acceess_token`` (Shopee's spelling, sandbox 2026-12-19) /
  ``invalid_access_token`` -> :class:`ShopeeAuthError` (the client refreshes once, retries once);
- ``error_param`` naming the refresh token ("Invalid refresh_token": the single-use token is
  spent or the grant ended) -> :class:`ShopeeAuthError` too: the grant needs the seller again;
- ``error_system_busy`` / ``error_inner`` -> :class:`ShopeeBusyError` (transient: backoff);
- a transport failure or HTTP 5xx with no Shopee code -> :class:`ShopeeTransportError` (transient);
- ``error_business`` "Please agree to the AMS T&C ..." -> :class:`ShopeeTermsPendingError`;
- anything else -> :class:`ShopeeApiError`.

An error's text is the Shopee code, Shopee's message and the request id: never a token, a
partner key or a request parameter.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

AUTH_ERRORS = frozenset({"error_auth", "invalid_acceess_token", "invalid_access_token"})
BUSY_ERRORS = frozenset({"error_system_busy", "error_inner"})
#: the AMS terms answer (``error_business``), matched on this phrase of Shopee's message
AMS_TERMS_PHRASE = "agree to the ams t&c"
#: an ``error_param`` whose message names the refresh token is an invalid grant, not a bad call
REFRESH_TOKEN_PHRASES = ("refresh_token", "refresh token")


class ShopeeModuleNotOwnedError(ValueError):
    """The app does not own the endpoint's module (``ads.*`` only via ``ads``, ``ams.*`` only
    via ``ams``, the rest via ``erp``). Raised before any HTTP."""


class ShopeeNotConfiguredError(RuntimeError):
    """The app's partner id / key are not in env: Shopee API is off for that app."""


class ShopeeError(Exception):
    """A Shopee answer that is not a success. ``transient`` = worth a later retry."""

    transient: bool = False
    #: only Shopee refusing the grant itself ends it (``needs_reauth``); read duck-typed by
    #: ``core.security.shopee_credential_refresh``, which cannot import this package
    needs_reauth: bool = False

    def __init__(
        self,
        error: str,
        message: str = "",
        request_id: str | None = None,
        *,
        http_status: int | None = None,
    ) -> None:
        self.error = error
        self.message = message
        self.request_id = request_id
        self.http_status = http_status
        super().__init__(f"{error}: {message} (request_id={request_id})")


class ShopeeAuthError(ShopeeError):
    """The access token (or, on a refresh, the refresh token) was refused."""

    needs_reauth = True


class ShopeeBusyError(ShopeeError):
    transient = True


class ShopeeTransportError(ShopeeError):
    transient = True


class ShopeeTermsPendingError(ShopeeError):
    """The shop has not accepted the AMS terms in Seller Centre (not an auth failure)."""


class ShopeeApiError(ShopeeError):
    """Any other Shopee application error."""


def is_ams_terms_error(error: str, message: str) -> bool:
    return error == "error_business" and AMS_TERMS_PHRASE in message.lower()


def is_invalid_refresh_token(error: str, message: str) -> bool:
    lowered = message.lower()
    return error == "error_param" and any(p in lowered for p in REFRESH_TOKEN_PHRASES)


def error_from_body(body: Mapping[str, Any], http_status: int) -> ShopeeError | None:
    """The typed error a response carries, or ``None`` for a success."""
    error = str(body.get("error") or "")
    message = str(body.get("message") or "")
    request_id = body.get("request_id")
    request_id = str(request_id) if request_id else None
    if not error:
        if http_status >= 500:
            return ShopeeTransportError(
                "http_error", f"HTTP {http_status}", request_id, http_status=http_status
            )
        if http_status >= 400:
            return ShopeeApiError(
                "http_error", f"HTTP {http_status}", request_id, http_status=http_status
            )
        return None
    if error in AUTH_ERRORS or is_invalid_refresh_token(error, message):
        cls: type[ShopeeError] = ShopeeAuthError
    elif error in BUSY_ERRORS:
        cls = ShopeeBusyError
    elif is_ams_terms_error(error, message):
        cls = ShopeeTermsPendingError
    else:
        cls = ShopeeApiError
    return cls(error, message, request_id, http_status=http_status)
