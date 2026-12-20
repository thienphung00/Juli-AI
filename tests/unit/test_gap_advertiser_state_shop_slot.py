"""GAP-oauth-state-slot-name: the advertiser state names its shop as ``shop_id``.

The signed payload key stays ``business_id`` (core/security/oauth_state.py is shared with the
account-holder flow, where the slot really holds a business id), so a state minted before this
change, or by an old worker during a deploy, still verifies (G-NOBLOCK).
"""

from __future__ import annotations

import time
import uuid
from urllib.parse import parse_qs, urlparse

import pytest

from juli_backend.core.security.exceptions import Unauthorized
from juli_backend.core.security.oauth_state import mint_oauth_state
from juli_backend.integrations.tiktok import TikTokBusinessAdvertiserAuth
from juli_backend.services.tiktok.business_advertiser_oauth import (
    AdvertiserOAuthState,
    TikTokBusinessAdvertiserOAuthService,
)
from juli_backend.services.tiktok.business_oauth_start import (
    ADVERTISER_FLOW,
    advertiser_authorize_url,
)

SECRET = "unit-test-secret"


def _service() -> TikTokBusinessAdvertiserOAuthService:
    return TikTokBusinessAdvertiserOAuthService(
        app_secret=SECRET, business_auth=TikTokBusinessAdvertiserAuth("test-app", SECRET)
    )


def test_old_layout_state_still_verifies_and_names_the_shop() -> None:
    user, shop = uuid.uuid4(), uuid.uuid4()
    # exactly what the pre-rename code minted: the shop id in the business_id slot
    old = mint_oauth_state(
        user, secret=SECRET, flow=ADVERTISER_FLOW, now=int(time.time()), business_id=shop
    )
    verified = _service().verify_state(old)
    assert isinstance(verified, AdvertiserOAuthState)
    assert verified.shop_id == shop
    assert verified.user_id == user
    assert tuple(verified) == (user, shop)  # old callers that unpack still work


def test_new_url_state_round_trips_under_the_shop_name() -> None:
    user, shop = uuid.uuid4(), uuid.uuid4()
    url = advertiser_authorize_url(user, shop_id=shop, app_id="app", app_secret=SECRET)
    state = parse_qs(urlparse(url).query)["state"][0]
    assert _service().verify_state(state).shop_id == shop


def test_state_with_no_shop_is_refused() -> None:
    old_no_shop = mint_oauth_state(
        uuid.uuid4(), secret=SECRET, flow=ADVERTISER_FLOW, now=int(time.time())
    )
    with pytest.raises(Unauthorized) as excinfo:
        _service().verify_state(old_no_shop)
    assert excinfo.type is Unauthorized
