"""TikTok Business Advertiser OAuth redirect URL — public Marketing API callback."""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from collections.abc import Sequence

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.api.dependencies import require_writable_shop
from juli_backend.core.config.runtime import require_env
from juli_backend.core.security import get_current_user
from juli_backend.core.security.exceptions import Unauthorized
from juli_backend.database import get_session
from juli_backend.integrations.tiktok import (
    AuthenticationError,
    TikTokBusinessAdvertiserAuth,
)
from juli_backend.integrations.tiktok.business import TikTokBusinessClient
from juli_backend.models.models import Shop, User
from juli_backend.services.ingest.tiktok_ads import client_factory_from_env
from juli_backend.services.shop_connect_access import ensure_shop_writable_by
from juli_backend.services.tiktok.advertiser_oauth_store import (
    advertiser_ids_of,
    persist_advertiser_oauth_tokens,
)
from juli_backend.services.tiktok.business_advertiser_oauth import (
    TikTokBusinessAdvertiserOAuthCallbackResult,
    TikTokBusinessAdvertiserOAuthService,
)
from juli_backend.services.tiktok.business_oauth_start import (
    BusinessOAuthStartResult,
    advertiser_authorize_url,
)

router = APIRouter(prefix="/auth/tiktok/business", tags=["auth"])
logger = logging.getLogger(__name__)

DEFAULT_BUSINESS_API_BASE_URL = "https://business-api.tiktok.com"


# Before TikTok approves the app there is no App ID / secret. A reviewer opening the
# redirect URI must get a clear client error, never a 5xx (smoke-checklist runbook).
NOT_CONFIGURED_DETAIL = (
    "TikTok Business OAuth is not configured yet (the app is awaiting TikTok approval); "
    "authorization cannot be completed"
)

#: TikTok answered with a token Juli cannot keep yet (e.g. a long-term advertiser token with no
#: refresh token or expiry): say so, never "ok" with nothing stored.
NOT_STORED_DETAIL = "TikTok Business token received but could not be stored"


def _ads_client(token: str) -> TikTokBusinessClient:
    """The Business API client for the new advertiser token (tests replace it)."""
    return client_factory_from_env()(token)


def _store_ids_for_shop(
    token: str, advertiser_ids: Sequence[str], numeric_shop_id: str
) -> dict[str, str]:
    """Owner Q155: each advertiser's GMV Max store that is this shop (its id equals the shop's
    numeric TikTok shop id), read from ``/gmv_max/store/list/``. GET only. Any failure maps
    nothing: the grant is stored all the same and the daily job maps by the shop's id."""
    try:
        client = _ads_client(token)
        return {
            advertiser_id: numeric_shop_id
            for advertiser_id in advertiser_ids
            if numeric_shop_id in client.gmv_max_store_ids(advertiser_id)
        }
    except Exception as exc:
        # type only: a message can carry ids
        logger.warning(
            "tiktok_business_advertiser_store_list_failed",
            extra={"error_type": type(exc).__name__},
        )
        return {}


def get_business_advertiser_oauth_service() -> TikTokBusinessAdvertiserOAuthService | None:
    try:
        app_secret = require_env("TIKTOK_BUSINESS_APP_SECRET")
        app_id = require_env("TIKTOK_BUSINESS_APP_ID")
    except RuntimeError:
        return None

    base_url = os.environ.get("TIKTOK_BUSINESS_API_BASE_URL", DEFAULT_BUSINESS_API_BASE_URL).strip()
    if not base_url:
        base_url = DEFAULT_BUSINESS_API_BASE_URL

    business_auth = TikTokBusinessAdvertiserAuth(
        app_id=app_id,
        app_secret=app_secret,
        base_url=base_url,
    )
    return TikTokBusinessAdvertiserOAuthService(
        app_secret=app_secret,
        business_auth=business_auth,
    )


@router.get("/start", response_model=BusinessOAuthStartResult)
async def tiktok_business_advertiser_oauth_start(
    user: User = Depends(get_current_user),
    shop: Shop = Depends(require_writable_shop),
) -> BusinessOAuthStartResult:
    """The advertiser authorization URL for the signed-in seller and the shop in ``X-Shop-Id``
    (the user comes from the JWT only, the shop from the authorized header; a read-only shop is
    refused with 403). Answered as JSON so the browser's XHR can carry the bearer token and then
    navigate."""
    try:
        app_id = require_env("TIKTOK_BUSINESS_APP_ID")
        app_secret = require_env("TIKTOK_BUSINESS_APP_SECRET")
    except RuntimeError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=NOT_CONFIGURED_DETAIL
        ) from None
    return BusinessOAuthStartResult(
        authorize_url=advertiser_authorize_url(
            user.id, shop_id=shop.id, app_id=app_id, app_secret=app_secret
        )
    )


def _start_backfill(shop_id: uuid.UUID, advertiser_ids: list[str]) -> None:
    """Queue the 90-day backfill for newly linked advertisers. Runs after the commit and never
    raises: the grant is stored either way, and the daily job reads the link the next night."""
    try:
        from juli_backend.workers.tasks import tiktok_ads_daily as tasks

        tasks.tiktok_ads_backfill_task.delay(str(shop_id), list(advertiser_ids))
    except Exception:  # broker down: the daily job still picks the link up
        logger.warning("tiktok_ads_backfill_enqueue_failed", extra={"shop_id": str(shop_id)})


@router.get("/callback", response_model=TikTokBusinessAdvertiserOAuthCallbackResult)
async def tiktok_business_advertiser_oauth_callback(
    code: str | None = Query(default=None),
    auth_code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    oauth_service: TikTokBusinessAdvertiserOAuthService | None = Depends(
        get_business_advertiser_oauth_service
    ),
    session: AsyncSession = Depends(get_session),
) -> TikTokBusinessAdvertiserOAuthCallbackResult:
    """Accept the TikTok Business advertiser OAuth redirect and store the grant.

    TikTok appends ``auth_code`` to the advertiser redirect URL; ``code`` is accepted too. Order:
    verify the signed state (user + shop), check that user may still write that shop, and only
    then exchange the code; store the grant and its links on that shop, commit, queue the
    backfill."""
    code = auth_code or code
    if not code:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing required query parameter: code",
        )
    if not state:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing required query parameter: state",
        )
    if oauth_service is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=NOT_CONFIGURED_DETAIL)

    try:
        verified = oauth_service.verify_state(state)
        user_id, shop_id = verified.user_id, verified.shop_id
        shop = await ensure_shop_writable_by(
            session, user_id=user_id, shop_id=shop_id, platform="tiktok"
        )
        numeric_shop_id = shop.tiktok_numeric_shop_id
        token_data = await oauth_service.exchange_code(code, user_id=user_id)
        token = token_data.get("access_token")
        store_ids: dict[str, str] = {}
        if numeric_shop_id and isinstance(token, str) and token.strip():
            store_ids = await asyncio.to_thread(
                _store_ids_for_shop, token, advertiser_ids_of(token_data), numeric_shop_id
            )
        saved = await persist_advertiser_oauth_tokens(
            session, token_data, user_id=user_id, shop_id=shop_id, store_ids=store_ids
        )
        if saved is None:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=NOT_STORED_DETAIL)
        await session.commit()
    except Unauthorized as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc
    except AuthenticationError:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="TikTok token exchange failed",
        ) from None
    if saved.new_advertiser_ids:
        _start_backfill(shop_id, saved.new_advertiser_ids)
    return oauth_service.accepted(len(saved.advertiser_ids))
