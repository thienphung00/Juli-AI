"""TikTok Business account-holder OAuth redirect callback."""

from __future__ import annotations

import asyncio
import logging
import os

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.config.runtime import require_env
from juli_backend.core.security import get_current_user
from juli_backend.core.security.exceptions import Unauthorized
from juli_backend.core.security.oauth_state import verify_oauth_state
from juli_backend.database import get_session
from juli_backend.integrations.tiktok import (
    AuthenticationError,
    TikTokBusinessAccountHolderAuth,
)
from juli_backend.models.models import User
from juli_backend.services.tiktok.business_account_holder_store import (
    account_holder_merchant_id,
    persist_account_holder_tokens,
)
from juli_backend.services.tiktok.business_oauth_start import (
    ACCOUNT_HOLDER_FLOW,
    BusinessOAuthStartResult,
    account_holder_authorize_url,
    account_holder_redirect_uri,
)

router = APIRouter(
    prefix="/auth/tiktok/business/account-holder",
    tags=["auth"],
)

logger = logging.getLogger(__name__)


class TikTokBusinessAccountHolderCallbackResult(BaseModel):
    """Infrastructure-only account-holder callback response (no persisted tokens)."""

    status: str
    message: str
    subject_id_present: bool | None = None
    access_token_expires_in: int | None = None


# Before TikTok approves the app there is no App ID / secret. A reviewer opening the
# redirect URI must get a clear client error, never a 5xx (smoke-checklist runbook).
NOT_CONFIGURED_DETAIL = (
    "TikTok Business OAuth is not configured yet (the app is awaiting TikTok approval); "
    "authorization cannot be completed"
)

#: TikTok answered with a token Juli cannot keep yet (e.g. a long-term advertiser token with no
#: refresh token or expiry): say so, never "ok" with nothing stored.
NOT_STORED_DETAIL = "TikTok Business token received but could not be stored"


def get_business_account_holder_auth() -> TikTokBusinessAccountHolderAuth | None:
    try:
        app_id = require_env("TIKTOK_BUSINESS_APP_ID")
        app_secret = require_env("TIKTOK_BUSINESS_APP_SECRET")
    except RuntimeError:
        return None

    base_url = os.environ.get(
        "TIKTOK_BUSINESS_API_BASE_URL", "https://business-api.tiktok.com"
    ).strip()
    if not base_url:
        base_url = "https://business-api.tiktok.com"

    return TikTokBusinessAccountHolderAuth(
        app_id=app_id,
        app_secret=app_secret,
        base_url=base_url,
    )


@router.get("/start", response_model=BusinessOAuthStartResult)
async def tiktok_business_account_holder_start(
    user: User = Depends(get_current_user),
) -> BusinessOAuthStartResult:
    """The TikTok account holder authorization URL for the signed-in seller (JWT user only)."""
    try:
        app_id = require_env("TIKTOK_BUSINESS_APP_ID")
        app_secret = require_env("TIKTOK_BUSINESS_APP_SECRET")
    except RuntimeError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=NOT_CONFIGURED_DETAIL
        ) from None
    return BusinessOAuthStartResult(
        authorize_url=account_holder_authorize_url(user.id, app_id=app_id, app_secret=app_secret)
    )


@router.get("/callback", response_model=TikTokBusinessAccountHolderCallbackResult)
async def tiktok_business_account_holder_callback(
    auth_code: str | None = Query(default=None),
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    auth_client: TikTokBusinessAccountHolderAuth | None = Depends(get_business_account_holder_auth),
    session: AsyncSession = Depends(get_session),
) -> TikTokBusinessAccountHolderCallbackResult:
    """Accept TikTok Business account-holder redirect and exchange ``auth_code``.

    The ``www.tiktok.com/v2/auth/authorize`` redirect carries ``code``; the Business docs name it
    ``auth_code``. Either is accepted."""
    auth_code = auth_code or code
    if not auth_code:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing required query parameter: auth_code",
        )
    if not state:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing required query parameter: state",
        )

    if auth_client is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=NOT_CONFIGURED_DETAIL)
    app_secret = require_env("TIKTOK_BUSINESS_APP_SECRET")

    try:
        user_id = verify_oauth_state(
            state, secret=app_secret, expected_flow=ACCOUNT_HOLDER_FLOW
        ).user_id
    except Unauthorized as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc

    logger.info(
        "tiktok_business_account_holder_code_received",
        extra={"user_id": str(user_id), "auth_code_len": len(auth_code)},
    )

    try:
        token_data = await asyncio.to_thread(
            auth_client.exchange_auth_code, auth_code, redirect_uri=account_holder_redirect_uri()
        )
    except AuthenticationError as exc:
        logger.warning(
            "tiktok_business_account_holder_token_exchange_failed",
            extra={
                "user_id": str(user_id),
                "tiktok_error_code": exc.code,
                "request_id": exc.request_id,
            },
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="TikTok token exchange failed",
        ) from None

    if not await persist_account_holder_tokens(session, token_data, user_id=user_id):
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=NOT_STORED_DETAIL)
    await session.commit()

    expires_in = token_data.get("expires_in") or token_data.get("access_token_expire_in")
    subject_id = account_holder_merchant_id(token_data)

    logger.info(
        "tiktok_business_account_holder_token_exchange_completed",
        extra={
            "user_id": str(user_id),
            "subject_id_present": bool(subject_id),
            "access_token_expires_in": expires_in,
        },
    )

    return TikTokBusinessAccountHolderCallbackResult(
        status="ok",
        message="Account-holder OAuth callback accepted; token exchange completed",
        subject_id_present=bool(subject_id),
        access_token_expires_in=expires_in,
    )
