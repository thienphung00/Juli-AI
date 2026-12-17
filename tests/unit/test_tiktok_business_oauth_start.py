"""TikTok for Business start links and the callbacks' real TikTok parameters (2026-12-11).

The authorize URLs TikTok's portal shows carry a placeholder ``state``; a seller can only
authorize through ``.../start``, which signs a state naming the JWT user for one flow.
"""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlparse

import pytest
import pytest_asyncio

from juli_backend.core.security import get_current_user
from juli_backend.core.security.oauth_state import mint_oauth_state, verify_oauth_state
from juli_backend.integrations.tiktok.business_account_holder_auth import (
    TikTokBusinessAccountHolderAuth,
)
from juli_backend.models.models import User
from juli_backend.services.tiktok.business_oauth_start import (
    ACCOUNT_HOLDER_FLOW,
    ADVERTISER_FLOW,
)
from tests.support.api import authenticate, build_app, client_for
from tests.support.builders import make_tenant

APP_ID = "test_business_app_id"
APP_SECRET = "test_business_app_secret"
ADVERTISER_REDIRECT = "https://api.app-juli.com/v1/auth/tiktok/business/callback"
HOLDER_REDIRECT = "https://api.app-juli.com/v1/auth/tiktok/business/account-holder/callback"


@pytest.fixture(autouse=True)
def business_env(monkeypatch):
    monkeypatch.setenv("TIKTOK_BUSINESS_APP_ID", APP_ID)
    monkeypatch.setenv("TIKTOK_BUSINESS_APP_SECRET", APP_SECRET)


@pytest_asyncio.fixture
async def seller(session):
    user = User(id=uuid.uuid4())
    session.add(user)
    await session.flush()
    return user


@pytest_asyncio.fixture
async def seller_shop(session):
    """R0-tiktok-ads: the advertiser start and callback act for one of the seller's shops."""
    return await make_tenant(session)


@pytest.fixture
def app(session):
    application = build_app(session)
    yield application
    application.dependency_overrides.clear()


def _query(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}


class TestStartLinks:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "path", ["/v1/auth/tiktok/business/start", "/v1/auth/tiktok/business/account-holder/start"]
    )
    async def test_start_requires_a_jwt(self, app, path):
        async with client_for(app) as client:
            response = await client.get(path)
        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_advertiser_start_signs_a_state_for_the_jwt_user(self, app, seller_shop):
        seller, shop = seller_shop
        authenticate(app, user=seller, shop=shop)
        async with client_for(app) as client:
            response = await client.get("/v1/auth/tiktok/business/start")
        assert response.status_code == 200
        url = response.json()["authorize_url"]
        assert url.startswith("https://business-api.tiktok.com/portal/auth?")
        query = _query(url)
        assert (query["app_id"], query["redirect_uri"]) == (APP_ID, ADVERTISER_REDIRECT)
        state = verify_oauth_state(query["state"], secret=APP_SECRET, expected_flow=ADVERTISER_FLOW)
        assert (state.user_id, state.business_id) == (seller.id, shop.id)

    @pytest.mark.asyncio
    async def test_account_holder_start_signs_a_state_and_asks_the_app_scopes(self, app, seller):
        app.dependency_overrides[get_current_user] = lambda: seller
        async with client_for(app) as client:
            response = await client.get("/v1/auth/tiktok/business/account-holder/start")
        assert response.status_code == 200
        url = response.json()["authorize_url"]
        assert url.startswith("https://www.tiktok.com/v2/auth/authorize?")
        query = _query(url)
        assert query["client_key"] == APP_ID
        assert query["response_type"] == "code"
        assert query["redirect_uri"] == HOLDER_REDIRECT
        assert {"user.info.basic", "video.list", "biz.spark.auth"} <= set(query["scope"].split(","))
        state = verify_oauth_state(
            query["state"], secret=APP_SECRET, expected_flow=ACCOUNT_HOLDER_FLOW
        )
        assert state.user_id == seller.id

    @pytest.mark.asyncio
    async def test_start_without_app_credentials_is_503_not_a_broken_link(
        self, app, seller_shop, monkeypatch
    ):
        monkeypatch.delenv("TIKTOK_BUSINESS_APP_SECRET")
        seller, shop = seller_shop
        authenticate(app, user=seller, shop=shop)
        async with client_for(app) as client:
            response = await client.get("/v1/auth/tiktok/business/start")
        assert response.status_code == 503


class TestAdvertiserCallbackParameters:
    @pytest.fixture
    def exchange(self, monkeypatch):
        mock = MagicMock(
            return_value={
                "access_token": "ROW_secret_access",
                "refresh_token": "ROW_secret_refresh",
                "advertiser_ids": ["7123456789012345"],
                "access_token_expire_in": 7200,
            }
        )
        monkeypatch.setattr(
            "juli_backend.integrations.tiktok.business_advertiser_auth."
            "TikTokBusinessAdvertiserAuth.exchange_code",
            mock,
        )
        return mock

    @pytest.mark.asyncio
    async def test_the_auth_code_parameter_tiktok_appends_is_accepted(
        self, app, seller_shop, exchange
    ):
        seller, shop = seller_shop
        state = mint_oauth_state(
            seller.id, secret=APP_SECRET, flow=ADVERTISER_FLOW, business_id=shop.id
        )
        async with client_for(app) as client:
            response = await client.get(
                "/v1/auth/tiktok/business/callback", params={"auth_code": "ac1", "state": state}
            )
        assert response.status_code == 200
        exchange.assert_called_once_with("ac1")

    @pytest.mark.asyncio
    async def test_the_portal_placeholder_state_is_refused(self, app, exchange):
        async with client_for(app) as client:
            response = await client.get(
                "/v1/auth/tiktok/business/callback",
                params={"auth_code": "ac1", "state": "your_custom_params"},
            )
        assert response.status_code == 401
        exchange.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_account_holder_state_is_refused_here(self, app, seller, exchange):
        state = mint_oauth_state(seller.id, secret=APP_SECRET, flow=ACCOUNT_HOLDER_FLOW)
        async with client_for(app) as client:
            response = await client.get(
                "/v1/auth/tiktok/business/callback", params={"auth_code": "ac1", "state": state}
            )
        assert response.status_code == 401
        exchange.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_token_juli_cannot_store_is_reported_not_ok(self, app, seller_shop, exchange):
        """R0-tiktok-ads: the long-term advertiser token (no refresh, no expiry) is stored now;
        an answer naming no ad account is what Juli cannot store, and the callback says so."""
        exchange.return_value = {"access_token": "ROW_secret_access", "advertiser_ids": []}
        seller, shop = seller_shop
        state = mint_oauth_state(
            seller.id, secret=APP_SECRET, flow=ADVERTISER_FLOW, business_id=shop.id
        )
        async with client_for(app) as client:
            response = await client.get(
                "/v1/auth/tiktok/business/callback", params={"auth_code": "ac1", "state": state}
            )
        assert response.status_code == 502
        assert response.json()["detail"] == "TikTok Business token received but could not be stored"
        assert "ROW_secret_access" not in response.text


class TestAccountHolderExchange:
    def test_the_code_goes_to_the_tt_user_token_endpoint(self, monkeypatch):
        response = MagicMock()
        response.json.return_value = {"code": 0, "data": {"access_token": "a", "open_id": "o"}}
        post = MagicMock(return_value=response)
        monkeypatch.setattr(
            "juli_backend.integrations.tiktok.business_account_holder_auth.requests.post", post
        )
        auth = TikTokBusinessAccountHolderAuth(app_id=APP_ID, app_secret=APP_SECRET)
        assert auth.exchange_auth_code("c1", redirect_uri=HOLDER_REDIRECT)["open_id"] == "o"
        url = post.call_args.args[0]
        body = post.call_args.kwargs["json"]
        assert url == "https://business-api.tiktok.com/open_api/v1.3/tt_user/oauth2/token/"
        assert body == {
            "client_id": APP_ID,
            "client_secret": APP_SECRET,
            "grant_type": "authorization_code",
            "auth_code": "c1",
            "redirect_uri": HOLDER_REDIRECT,
        }

    @pytest.mark.asyncio
    async def test_the_code_parameter_of_the_tiktok_redirect_is_accepted(
        self, app, seller, monkeypatch
    ):
        exchange = MagicMock(
            return_value={
                "access_token": "ROW_a",
                "refresh_token": "ROW_r",
                "open_id": "open-1",
                "expires_in": 86400,
            }
        )
        monkeypatch.setattr(
            "juli_backend.integrations.tiktok.business_account_holder_auth."
            "TikTokBusinessAccountHolderAuth.exchange_auth_code",
            exchange,
        )
        state = mint_oauth_state(seller.id, secret=APP_SECRET, flow=ACCOUNT_HOLDER_FLOW)
        async with client_for(app) as client:
            response = await client.get(
                "/v1/auth/tiktok/business/account-holder/callback",
                params={"code": "c1", "state": state},
            )
        assert response.status_code == 200
        exchange.assert_called_once_with("c1", redirect_uri=HOLDER_REDIRECT)
