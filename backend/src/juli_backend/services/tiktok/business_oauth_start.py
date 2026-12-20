"""Start links for the two TikTok for Business authorizations (advertiser, account holder).

A seller who is signed in to Juli asks ``GET .../start``; the answer is the TikTok authorize
URL with a signed ``state`` naming that seller (``core.security.oauth_state``). The callback
accepts only a state minted here for its own flow, so the authorize URL TikTok's portal shows
(``state=your_custom_params``) can never bind a token to a Juli user.
"""

from __future__ import annotations

import os
import uuid
from urllib.parse import urlencode

from pydantic import BaseModel

from juli_backend.core.security.oauth_state import mint_oauth_state

#: the advertiser handshake (``/v1/auth/tiktok/business/start`` -> ``.../callback``)
ADVERTISER_FLOW = "business_advertiser"
#: the TikTok account holder handshake (``.../account-holder/start`` -> ``.../callback``)
ACCOUNT_HOLDER_FLOW = "business_account_holder"

ADVERTISER_AUTHORIZE_URL = "https://business-api.tiktok.com/portal/auth"
ACCOUNT_HOLDER_AUTHORIZE_URL = "https://www.tiktok.com/v2/auth/authorize"

DEFAULT_ADVERTISER_REDIRECT_URI = "https://api.app-juli.com/v1/auth/tiktok/business/callback"
DEFAULT_ACCOUNT_HOLDER_REDIRECT_URI = (
    "https://api.app-juli.com/v1/auth/tiktok/business/account-holder/callback"
)
#: the scopes the approved app's account holder authorization URL asks for (portal, 2026-12-11)
DEFAULT_ACCOUNT_HOLDER_SCOPES = (
    "user.info.basic,user.info.username,user.info.stats,user.info.profile,user.account.type,"
    "user.insights,video.list,video.insights,comment.list,comment.list.manage,video.publish,"
    "video.upload,biz.spark.auth,discovery.search.words"
)


class BusinessOAuthStartResult(BaseModel):
    """The TikTok authorize URL, already carrying the signed state; the browser navigates to it."""

    authorize_url: str


def _env(name: str, default: str) -> str:
    return os.environ.get(name, "").strip() or default


def advertiser_redirect_uri() -> str:
    return _env("TIKTOK_BUSINESS_REDIRECT_URI", DEFAULT_ADVERTISER_REDIRECT_URI)


def account_holder_redirect_uri() -> str:
    return _env("TIKTOK_BUSINESS_ACCOUNT_HOLDER_REDIRECT_URI", DEFAULT_ACCOUNT_HOLDER_REDIRECT_URI)


def advertiser_authorize_url(
    user_id: uuid.UUID,
    *,
    shop_id: uuid.UUID,
    app_id: str,
    app_secret: str,
    now: int | None = None,
) -> str:
    """The advertiser authorization URL for ``user_id`` (taken from the verified JWT only) and the
    shop it connects ads for (R0: the shop id rides in the state's ``business_id`` payload key,
    DESIGN §3; ``verify_state`` hands it back as ``shop_id``;
    the callback stores the grant on that shop only)."""
    state = mint_oauth_state(
        user_id, secret=app_secret, flow=ADVERTISER_FLOW, now=now, business_id=shop_id
    )
    query = urlencode({"app_id": app_id, "state": state, "redirect_uri": advertiser_redirect_uri()})
    return f"{ADVERTISER_AUTHORIZE_URL}?{query}"


def account_holder_authorize_url(
    user_id: uuid.UUID, *, app_id: str, app_secret: str, now: int | None = None
) -> str:
    """The TikTok account holder authorization URL for ``user_id``."""
    state = mint_oauth_state(user_id, secret=app_secret, flow=ACCOUNT_HOLDER_FLOW, now=now)
    query = urlencode(
        {
            "client_key": app_id,
            "scope": _env("TIKTOK_BUSINESS_ACCOUNT_HOLDER_SCOPES", DEFAULT_ACCOUNT_HOLDER_SCOPES),
            "response_type": "code",
            "redirect_uri": account_holder_redirect_uri(),
            "state": state,
        }
    )
    return f"{ACCOUNT_HOLDER_AUTHORIZE_URL}?{query}"
