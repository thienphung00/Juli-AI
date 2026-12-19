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

No response carries a token, a code or a partner key; partner keys come from env only. A
missing app env answers 503 on start / cancel (Shopee API is off for that app only).
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timedelta
from enum import Enum
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.api.dependencies import get_active_shop, require_writable_shop
from juli_backend.core.security import get_current_user, shopee_oauth
from juli_backend.core.security.exceptions import Unauthorized
from juli_backend.database import get_session
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.integrations.shopee import grants as shopee_grants
from juli_backend.integrations.shopee.apps import (
    APPS,
    DEFAULT_ENVIRONMENT,
    REGISTRY,
    credentials_from_env,
)
from juli_backend.integrations.shopee.errors import ShopeeError
from juli_backend.models.models import Shop, User
from juli_backend.repositories._base import utc_now_naive
from juli_backend.repositories.shopee_credentials import ShopeeCredentialRepo
from juli_backend.services.tiktok.advertiser_oauth_store import ensure_shop_writable_by

router = APIRouter(prefix="/auth/shopee", tags=["auth"])
logger = logging.getLogger(__name__)

DEFAULT_REDIRECT_URI = "https://api.app-juli.com/v1/auth/shopee/callback"
DEFAULT_DEAUTHORIZED_URI = "https://api.app-juli.com/v1/auth/shopee/deauthorized"
#: a grant ending within this many days is flagged (the expiry notice uses the same window)
EXPIRES_SOON = timedelta(days=7)
NOT_CONFIGURED_DETAIL = "Kết nối Shopee cho ứng dụng này chưa được cấu hình"


class ShopeeApp(str, Enum):
    erp = "erp"
    ads = "ads"
    ams = "ams"


class AuthorizeUrl(BaseModel):
    authorize_url: str


class CancelUrl(BaseModel):
    cancel_url: str


class CallbackResult(BaseModel):
    status: str
    app: str


class AppStatus(BaseModel):
    app: str
    label: str
    required: bool
    configured: bool
    #: connected | needs_reauth | revoked | not_connected
    state: str
    grant_expires_at: datetime | None
    expires_soon: bool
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


def _partner_keys() -> dict[str, str]:
    keys = {}
    for app in APPS:
        creds = credentials_from_env(app, DEFAULT_ENVIRONMENT)
        if creds is not None:
            keys[app] = creds.partner_key
    return keys


def _auth(app: str):
    auth = shopee_grants.env_auth_for_app(app, DEFAULT_ENVIRONMENT, http=_sync_http())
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


@router.get("/callback", response_model=CallbackResult)
async def shopee_oauth_callback(
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    shop_id: int | None = Query(default=None),
    main_account_id: int | None = Query(default=None),
    session: AsyncSession = Depends(get_session),
) -> CallbackResult:
    """Verify the state, re-check the shop, exchange the code, store the grant, then read the
    grant's end (``erp``) or the AMS terms state (``ams``); those two reads never fail the
    connect."""
    if not code:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Missing query parameter: code")
    if not state:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Missing query parameter: state")
    if (shop_id is None) == (main_account_id is None):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, detail="Expected exactly one of shop_id, main_account_id"
        )
    try:
        verified = shopee_oauth.verify_state(
            shopee_oauth.CONNECT, state, partner_keys=_partner_keys()
        )
        shop = await ensure_shop_writable_by(
            session, user_id=verified.user_id, shop_id=verified.shop_id
        )
    except Unauthorized as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc

    app = verified.app
    auth = _auth(app)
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
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, detail="Shopee token exchange failed"
        ) from None
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None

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
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY, detail="Shopee token answer incomplete"
            ) from None
        if app == "erp":
            await shopee_grants.read_grant_expiry(session, shop.id, http=_async_http())
        elif app == "ams":
            await shopee_grants.probe_ams_terms(session, shop.id, http=_async_http())
        await session.commit()
    logger.info("shopee_oauth_connected", extra={"shop_id": str(shop.id), "shopee_app": app})
    return CallbackResult(status="connected", app=app)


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
    soon = utc_now_naive() + EXPIRES_SOON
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
                expires_soon=bool(active and expires is not None and expires <= soon),
                terms_pending=bool(active and grant.terms_pending),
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


@router.get("/deauthorized", response_model=CallbackResult)
async def shopee_deauthorized(
    state: str | None = Query(default=None),
    session: AsyncSession = Depends(get_session),
) -> CallbackResult:
    """The landing after a seller cancelled at Shopee: only a cancel state Juli signed for this
    shop and app revokes, so an unauthenticated GET cannot revoke anyone's grant."""
    if not state:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Missing query parameter: state")
    try:
        verified = shopee_oauth.verify_state(
            shopee_oauth.CANCEL, state, partner_keys=_partner_keys()
        )
    except Unauthorized as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    async with with_shop_scope(session, verified.shop_id):
        await ShopeeCredentialRepo(session).revoke(
            verified.shop_id, verified.app, DEFAULT_ENVIRONMENT
        )
        await session.commit()
    logger.info(
        "shopee_deauthorized",
        extra={"shop_id": str(verified.shop_id), "shopee_app": verified.app},
    )
    return CallbackResult(status="revoked", app=verified.app)
