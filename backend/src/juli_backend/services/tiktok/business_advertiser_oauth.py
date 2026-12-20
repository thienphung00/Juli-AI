"""TikTok Business advertiser OAuth callback: verify the signed state, exchange the code.

The route (``api/routes/auth_tiktok_business_advertiser.py``) orders the steps: verify the
state (user + shop), check the user may write that shop, and only then exchange the code, so
a forged or foreign state never spends a TikTok auth code."""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import NamedTuple

from pydantic import BaseModel

from juli_backend.core.security.exceptions import Unauthorized
from juli_backend.core.security.oauth_state import verify_oauth_state
from juli_backend.integrations.tiktok import (
    AuthenticationError,
    TikTokBusinessAdvertiserAuth,
)
from juli_backend.services.tiktok.business_oauth_start import ADVERTISER_FLOW

logger = logging.getLogger(__name__)


class AdvertiserOAuthState(NamedTuple):
    """What a verified advertiser state names. Unpacks as ``(user_id, shop_id)``."""

    user_id: uuid.UUID
    shop_id: uuid.UUID


class TikTokBusinessAdvertiserOAuthCallbackResult(BaseModel):
    """Infrastructure-only Business advertiser OAuth callback response."""

    status: str
    message: str
    advertiser_id_present: bool | None = None


class TikTokBusinessAdvertiserOAuthService:
    """Validates Business OAuth callback parameters and exchanges auth codes."""

    def __init__(
        self,
        *,
        app_secret: str,
        business_auth: TikTokBusinessAdvertiserAuth,
    ) -> None:
        self._app_secret = app_secret
        self._business_auth = business_auth

    def verify_state(self, state: str) -> AdvertiserOAuthState:
        """The Juli user and shop the state names; only a state minted by ``.../start`` for this
        flow. The signed payload carries the shop id in its ``business_id`` slot (the key is
        shared with the account-holder flow, where it holds a business id, and stays so that a
        state minted before this change still verifies); this is where it gets its real name.
        A state with no shop (minted before R0) is refused: a grant always has a shop."""
        verified = verify_oauth_state(state, secret=self._app_secret, expected_flow=ADVERTISER_FLOW)
        if verified.business_id is None:
            raise Unauthorized("OAuth state names no shop")
        return AdvertiserOAuthState(user_id=verified.user_id, shop_id=verified.business_id)

    async def exchange_code(self, code: str, *, user_id: uuid.UUID) -> dict:
        """Exchange the auth code; the code itself is never logged, only its length."""
        logger.info(
            "tiktok_business_advertiser_oauth_code_received",
            extra={"user_id": str(user_id), "code_len": len(code)},
        )
        try:
            token_data = await asyncio.to_thread(self._business_auth.exchange_code, code)
        except AuthenticationError as exc:
            logger.warning(
                "tiktok_business_advertiser_oauth_token_exchange_failed",
                extra={
                    "user_id": str(user_id),
                    "tiktok_error_code": exc.code,
                    "request_id": exc.request_id,
                },
            )
            raise
        advertiser_ids = token_data.get("advertiser_ids")
        logger.info(
            "tiktok_business_advertiser_oauth_token_exchange_completed",
            extra={
                "user_id": str(user_id),
                "advertiser_id_present": isinstance(advertiser_ids, list) and bool(advertiser_ids),
            },
        )
        return token_data

    @staticmethod
    def accepted(advertiser_count: int) -> TikTokBusinessAdvertiserOAuthCallbackResult:
        return TikTokBusinessAdvertiserOAuthCallbackResult(
            status="ok",
            message="Business advertiser OAuth callback accepted; grant stored",
            advertiser_id_present=advertiser_count > 0,
        )
