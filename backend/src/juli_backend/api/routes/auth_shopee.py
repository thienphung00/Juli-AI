"""Shopee connect routes, one flow parameterised by app (spec v3 §6.1 row 1, §6.7, D529).

- ``GET  /v1/auth/shopee/start?app=erp|ads|ams``  seller, writable shop -> ``{authorize_url}``
- ``GET  /v1/auth/shopee/callback``               Shopee's redirect (no Juli token): the app,
  user and shop come from the signed state; the code is exchanged with THAT app's partner key
- ``GET  /v1/auth/shopee/status``                 seller -> per app: connected / needs_reauth /
  revoked / not_connected, ``grant_expires_at``, ``expires_soon``, ``terms_pending``
- ``POST /v1/auth/shopee/disconnect?app=``        seller, writable shop: Juli-side revoke
- ``GET  /v1/auth/shopee/cancel?app=``            seller, writable shop -> ``{cancel_url}``
  (Shopee's cancel-authorization page, back to ``/deauthorized``)
- ``GET  /v1/auth/shopee/deauthorized?state=``    Shopee's redirect after a cancel: revoke

``/callback`` and ``/deauthorized`` are browser landings: every outcome (connected, revoked,
bad state, refused exchange) answers a 302 to the seller web app's Cài đặt page, with no query:
no token, no code and no error detail ever reaches a URL. The page refetches ``/status``.

No response carries a token, a code or a partner key; partner keys come from env only. A
missing app env answers 503 on start / cancel (Shopee API is off for that app only).
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timedelta
from enum import Enum
from typing import Any
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.api.dependencies import get_active_shop, require_writable_shop
from juli_backend.core.config.runtime import seller_app_base_url
from juli_backend.core.security import get_current_user, shopee_oauth
from juli_backend.core.security.exceptions import Unauthorized
from juli_backend.database import get_session
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.models.models import Shop, User
from juli_backend.repositories._base import utc_now_naive
from juli_backend.repositories.shopee_credentials import ShopeeCredentialRepo
from juli_backend.services import shopee_connect
from juli_backend.services.shop_connect_access import ensure_shop_writable_by
from juli_backend.services.shopee_connect import (
    APPS,
    DEFAULT_ENVIRONMENT,
    REGISTRY,
    ShopeeError,
    credentials_from_env,
)

router = APIRouter(prefix="/auth/shopee", tags=["auth"])
logger = logging.getLogger(__name__)

DEFAULT_REDIRECT_URI = "https://api.app-juli.com/v1/auth/shopee/callback"
DEFAULT_DEAUTHORIZED_URI = "https://api.app-juli.com/v1/auth/shopee/deauthorized"
#: a grant ending within this many days is flagged (the expiry notice uses the same window)
EXPIRES_SOON = timedelta(days=7)
NOT_CONFIGURED_DETAIL = "Kết nối Shopee cho ứng dụng này chưa được cấu hình"
#: the seller web app's Cài đặt page; ``SHOPEE_RETURN_URL`` overrides the whole URL
SETTINGS_PAGE_PATH = "/settings"
_LANDING_RESPONSES: dict[int | str, dict[str, Any]] = {
    302: {"description": "Back to the seller web app's Cài đặt page"}
}


class ShopeeApp(str, Enum):
    erp = "erp"
    ads = "ads"
    ams = "ams"


class AuthorizeUrl(BaseModel):
    authorize_url: str


class CancelUrl(BaseModel):
    cancel_url: str


class AppStatus(BaseModel):
    app: str
    label: str
    required: bool
    configured: bool
    #: connected | needs_reauth | revoked | not_connected
    state: str
    grant_expires_at: datetime | None
    #: ``now < end <= now + 7 days`` (the notice job's window)
    expires_soon: bool
    #: an active grant whose end has already passed
    expired: bool
    terms_pending: bool


class ShopeeStatus(BaseModel):
    environment: str
    apps: list[AppStatus]


def _sync_http() -> httpx.Client | None:
    """HTTP for token calls (``None``: ``ShopeeAuth`` opens its own). Tests replace it."""
    return None


def _async_http() -> httpx.AsyncClient | None:
    """HTTP for API calls (``None``: the client opens its own). Tests replace it."""
    return None


def _env(name: str, default: str) -> str:
    return os.environ.get(name, "").strip() or default


def _settings_page() -> RedirectResponse:
    """302 to Cài đặt. The URL is configuration only (``SHOPEE_RETURN_URL``, else
    ``SELLER_APP_BASE_URL`` + ``/settings``), never built from the request: no open redirect,
    and no query, so nothing from Shopee's answer lands in a URL or a browser history."""
    default = f"{seller_app_base_url()}{SETTINGS_PAGE_PATH}"
    return RedirectResponse(_env("SHOPEE_RETURN_URL", default), status_code=status.HTTP_302_FOUND)


def _landing_failed(event: str, reason: str, app: str | None = None) -> RedirectResponse:
    """A failed landing logs a fixed reason code (no token, code or Shopee text) and goes back
    to Cài đặt like a success: the status the page refetches tells the seller what happened."""
    logger.warning(event, extra={"reason": reason, "shopee_app": app})
    return _settings_page()


def _partner_keys() -> dict[str, str]:
    keys = {}
    for app in APPS:
        creds = credentials_from_env(app, DEFAULT_ENVIRONMENT)
        if creds is not None:
            keys[app] = creds.partner_key
    return keys


def _auth(app: str):
    auth = shopee_connect.env_auth_for_app(app, DEFAULT_ENVIRONMENT, http=_sync_http())
    if auth is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=NOT_CONFIGURED_DETAIL)
    return auth


def _partner_key(app: str) -> str:
    creds = credentials_from_env(app, DEFAULT_ENVIRONMENT)
    if creds is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=NOT_CONFIGURED_DETAIL)
    return creds.partner_key


@router.get("/start", response_model=AuthorizeUrl)
async def shopee_oauth_start(
    app: ShopeeApp = Query(...),
    user: User = Depends(get_current_user),
    shop: Shop = Depends(require_writable_shop),
) -> AuthorizeUrl:
    """Shopee's authorization page for ``app`` and the shop in ``X-Shop-Id``."""
    state = shopee_oauth.mint_state(
        shopee_oauth.CONNECT,
        user_id=user.id,
        shop_id=shop.id,
        app=app.value,
        partner_key=_partner_key(app.value),
    )
    url = _auth(app.value).authorize_url(_env("SHOPEE_REDIRECT_URI", DEFAULT_REDIRECT_URI), state)
    return AuthorizeUrl(authorize_url=url)


@router.get("/callback", response_class=RedirectResponse, responses=_LANDING_RESPONSES)
async def shopee_oauth_callback(
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    shop_id: int | None = Query(default=None),
    main_account_id: int | None = Query(default=None),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    """Verify the state, re-check the shop, exchange the code, store the grant, then read the
    grant's end (``erp``) or the AMS terms state (``ams``); those two reads never fail the
    connect. Every outcome is a 302 to Cài đặt."""
    failed = "shopee_oauth_callback_failed"
    if not code or not state or (shop_id is None) == (main_account_id is None):
        return _landing_failed(failed, "missing_params")
    try:
        verified = shopee_oauth.verify_state(
            shopee_oauth.CONNECT, state, partner_keys=_partner_keys()
        )
        shop = await ensure_shop_writable_by(
            session, user_id=verified.user_id, shop_id=verified.shop_id, platform="shopee"
        )
    except Unauthorized:
        return _landing_failed(failed, "invalid_state")

    app = verified.app
    auth = shopee_connect.env_auth_for_app(app, DEFAULT_ENVIRONMENT, http=_sync_http())
    if auth is None:
        return _landing_failed(failed, "not_configured", app)
    try:
        token_data = await asyncio.to_thread(
            auth.exchange_code, code, shop_id=shop_id, main_account_id=main_account_id
        )
        shopee_shop_id = shopee_oauth.connected_shopee_shop_id(
            token_data, shop_id=shop_id, main_account_id=main_account_id
        )
    except ShopeeError as exc:
        logger.warning(
            "shopee_oauth_token_exchange_failed",
            extra={
                "shopee_app": app,
                "shopee_error": exc.error,
                "shopee_request_id": exc.request_id,
            },
        )
        return _settings_page()
    except ValueError:
        return _landing_failed(failed, "unexpected_shop", app)

    async with with_shop_scope(session, shop.id):
        try:
            await shopee_oauth.store_connected_grant(
                session,
                shop_id=shop.id,
                business_id=shop.business_id,
                app=app,
                environment=DEFAULT_ENVIRONMENT,
                token_data=token_data,
                shopee_shop_id=shopee_shop_id,
                main_account_id=main_account_id,
            )
        except ValueError:
            await session.rollback()
            return _landing_failed(failed, "incomplete_token_answer", app)
        if app == "erp":
            await shopee_connect.read_grant_expiry(session, shop.id, http=_async_http())
        elif app == "ams":
            await shopee_connect.probe_ams_terms(session, shop.id, http=_async_http())
        await session.commit()
    logger.info("shopee_oauth_connected", extra={"shop_id": str(shop.id), "shopee_app": app})
    return _settings_page()


def _state_of(grant_status: str | None) -> str:
    if grant_status is None:
        return "not_connected"
    return {"active": "connected"}.get(grant_status, grant_status)


@router.get("/status", response_model=ShopeeStatus)
async def shopee_connection_status(
    shop: Shop = Depends(get_active_shop),
    session: AsyncSession = Depends(get_session),
) -> ShopeeStatus:
    """Per app, the shop's grant state; a shop with no grant answers ``not_connected``."""
    grants = {
        g.app: g
        for g in await ShopeeCredentialRepo(session).list_for_shop(shop.id)
        if g.environment == DEFAULT_ENVIRONMENT
    }
    now = utc_now_naive()
    soon = now + EXPIRES_SOON
    apps = []
    for app in APPS:
        grant = grants.get(app)
        active = grant is not None and grant.status == "active"
        expires = grant.grant_expires_at if grant is not None else None
        apps.append(
            AppStatus(
                app=app,
                label=REGISTRY[app].label_vi,
                required=REGISTRY[app].required,
                configured=credentials_from_env(app, DEFAULT_ENVIRONMENT) is not None,
                state=_state_of(grant.status if grant is not None else None),
                grant_expires_at=expires,
                expires_soon=bool(active and expires is not None and now < expires <= soon),
                expired=bool(active and expires is not None and expires <= now),
                terms_pending=bool(grant is not None and active and grant.terms_pending),
            )
        )
    return ShopeeStatus(environment=DEFAULT_ENVIRONMENT, apps=apps)


@router.post("/disconnect", response_model=AppStatus)
async def shopee_disconnect(
    app: ShopeeApp = Query(...),
    shop: Shop = Depends(require_writable_shop),
    session: AsyncSession = Depends(get_session),
) -> AppStatus:
    """Juli-side disconnect: the grant becomes ``revoked`` (Connector reads are unaffected)."""
    await ShopeeCredentialRepo(session).revoke(shop.id, app.value, DEFAULT_ENVIRONMENT)
    await session.commit()
    logger.info("shopee_disconnected", extra={"shop_id": str(shop.id), "shopee_app": app.value})
    current = await shopee_connection_status(shop=shop, session=session)
    return next(a for a in current.apps if a.app == app.value)


@router.get("/cancel", response_model=CancelUrl)
async def shopee_cancel_start(
    app: ShopeeApp = Query(...),
    user: User = Depends(get_current_user),
    shop: Shop = Depends(require_writable_shop),
) -> CancelUrl:
    """Shopee's cancel-authorization page; Shopee sends the browser back to ``/deauthorized``."""
    state = shopee_oauth.mint_state(
        shopee_oauth.CANCEL,
        user_id=user.id,
        shop_id=shop.id,
        app=app.value,
        partner_key=_partner_key(app.value),
    )
    landing = _env("SHOPEE_DEAUTHORIZED_URI", DEFAULT_DEAUTHORIZED_URI)
    redirect = f"{landing}?{urlencode({'state': state})}"
    return CancelUrl(cancel_url=_auth(app.value).cancel_authorization_url(redirect))


@router.get("/deauthorized", response_class=RedirectResponse, responses=_LANDING_RESPONSES)
async def shopee_deauthorized(
    state: str | None = Query(default=None),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    """The landing after a seller cancelled at Shopee: only a cancel state Juli signed for this
    shop and app revokes, so an unauthenticated GET cannot revoke anyone's grant. Every
    outcome is a 302 to Cài đặt."""
    failed = "shopee_deauthorized_failed"
    if not state:
        return _landing_failed(failed, "missing_params")
    try:
        verified = shopee_oauth.verify_state(
            shopee_oauth.CANCEL, state, partner_keys=_partner_keys()
        )
    except Unauthorized:
        return _landing_failed(failed, "invalid_state")
    async with with_shop_scope(session, verified.shop_id):
        await ShopeeCredentialRepo(session).revoke(
            verified.shop_id, verified.app, DEFAULT_ENVIRONMENT
        )
        await session.commit()
    logger.info(
        "shopee_deauthorized",
        extra={"shop_id": str(verified.shop_id), "shopee_app": verified.app},
    )
    return _settings_page()
