"""Route tests for TikTok Business Advertiser OAuth callback."""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from juli_backend.core.security.oauth_state import mint_oauth_state
from juli_backend.integrations.tiktok.exceptions import AuthenticationError
from juli_backend.models.models import TikTokCredential
from juli_backend.models.tiktok_business import TikTokBusinessGrant
from tests.support.builders import make_tenant

APP_ID = "test_business_app_id"
APP_SECRET = "test_business_app_secret"
CALLBACK_PATH = "/v1/auth/tiktok/business/callback"

TOKEN_FIXTURE = {
    "access_token": "ROW_secret_access",
    "refresh_token": "ROW_secret_refresh",
    "advertiser_ids": ["7123456789012345"],
    "scope": [1, 2, 3],
    # ADR-081 decision 3: access_token_expires_at() no longer synthesizes a
    # value when this is missing -- it raises. Every fixture that reaches
    # persist_advertiser_oauth_tokens must therefore carry a real value, the
    # same way test_tiktok_oauth.py's _mock_exchange already does.
    "access_token_expire_in": 7200,
}


def _build_state(
    user_id: uuid.UUID,
    shop_id: uuid.UUID | None = None,
    *,
    secret: str = APP_SECRET,
    flow: str = "business_advertiser",
) -> str:
    # R0-tiktok-ads: the state names the shop the grant is for (``business_id`` slot)
    return mint_oauth_state(user_id, secret=secret, flow=flow, business_id=shop_id)


@pytest_asyncio.fixture
async def seller_shop(session):
    """A seller and their shop, committed so the route's own sessions see them."""
    user, shop = await make_tenant(session)
    await session.commit()
    return user, shop


@pytest.fixture(autouse=True)
def business_advertiser_oauth_env(monkeypatch):
    monkeypatch.setenv("TIKTOK_BUSINESS_APP_ID", APP_ID)
    monkeypatch.setenv("TIKTOK_BUSINESS_APP_SECRET", APP_SECRET)
    monkeypatch.setenv(
        "TIKTOK_BUSINESS_REDIRECT_URI",
        "https://api.app-juli.com/v1/auth/tiktok/business/callback",
    )


@pytest.fixture(autouse=True)
def mock_token_exchange(monkeypatch):
    mock = MagicMock(return_value=dict(TOKEN_FIXTURE))
    monkeypatch.setattr(
        "juli_backend.integrations.tiktok.business_advertiser_auth."
        "TikTokBusinessAdvertiserAuth.exchange_code",
        mock,
    )
    return mock


@pytest_asyncio.fixture
async def client(engine, monkeypatch):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from juli_backend.api.app import create_app
    from juli_backend.database import get_session

    factory = async_sessionmaker(engine, expire_on_commit=False)
    application = create_app()

    async def _test_session():
        async with factory() as sess:
            yield sess

    application.dependency_overrides[get_session] = _test_session

    async with AsyncClient(transport=ASGITransport(app=application), base_url="http://test") as c:
        yield c


class TestBusinessAdvertiserOAuthCallbackRoute:
    @pytest.mark.asyncio
    async def test_callback_missing_code_returns_400(self, client):
        resp = await client.get(CALLBACK_PATH)
        assert resp.status_code == 400
        assert "code" in resp.json()["detail"].lower()

    @pytest.mark.asyncio
    async def test_callback_missing_state_returns_400(self, client):
        resp = await client.get(
            CALLBACK_PATH,
            params={"code": "ROW_test_auth_code"},
        )
        assert resp.status_code == 400
        assert "state" in resp.json()["detail"].lower()

    @pytest.mark.asyncio
    async def test_callback_rejects_invalid_state(self, client, mock_token_exchange):
        resp = await client.get(
            CALLBACK_PATH,
            params={"code": "auth_code", "state": "tampered.state"},
        )
        assert resp.status_code == 401
        mock_token_exchange.assert_not_called()

    @pytest.mark.asyncio
    async def test_callback_exchanges_code_and_persists_encrypted_credentials(
        self, client, session, seller_shop, mock_token_exchange
    ):
        # R0-tiktok-ads T1: the grant goes to tiktok_business_grants (sealed, no refresh, no
        # expiry) for the state's shop; nothing is written to tiktok_credentials.
        user, shop = seller_shop
        state = _build_state(user.id, shop.id)
        resp = await client.get(
            CALLBACK_PATH,
            params={"code": "auth_code_123", "state": state},
        )

        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["advertiser_id_present"] is True
        mock_token_exchange.assert_called_once_with("auth_code_123")

        raw = resp.text
        assert TOKEN_FIXTURE["access_token"] not in raw
        assert TOKEN_FIXTURE["refresh_token"] not in raw

        grant = (await session.execute(select(TikTokBusinessGrant))).scalar_one()
        assert (grant.shop_id, grant.kind) == (shop.id, "advertiser")
        assert grant.access_token != TOKEN_FIXTURE["access_token"]
        assert grant.refresh_token is None and grant.token_expires_at is None
        stored = await session.execute(select(TikTokCredential.id))
        assert stored.all() == []

    @pytest.mark.asyncio
    async def test_callback_token_exchange_failure_returns_502(
        self, client, seller_shop, mock_token_exchange
    ):
        mock_token_exchange.side_effect = AuthenticationError(
            code=40002, message="Invalid auth code"
        )
        user, shop = seller_shop
        state = _build_state(user.id, shop.id)
        resp = await client.get(
            CALLBACK_PATH,
            params={"code": "bad_code", "state": state},
        )
        assert resp.status_code == 502
        assert resp.json()["detail"] == "TikTok token exchange failed"
        assert TOKEN_FIXTURE["access_token"] not in resp.text

    @pytest.mark.asyncio
    async def test_callback_missing_app_id_returns_400_not_configured(self, client, monkeypatch):
        monkeypatch.delenv("TIKTOK_BUSINESS_APP_ID", raising=False)
        resp = await client.get(
            CALLBACK_PATH,
            params={"code": "auth_code", "state": "ignored"},
        )
        assert resp.status_code == 400
        assert resp.json()["detail"].startswith("TikTok Business OAuth is not configured yet")

    @pytest.mark.asyncio
    async def test_unconfigured_callback_without_params_is_400_not_5xx(self, client, monkeypatch):
        # Reviewers open the bare redirect URI before TikTok issues App ID / secret.
        monkeypatch.delenv("TIKTOK_BUSINESS_APP_ID", raising=False)
        monkeypatch.delenv("TIKTOK_BUSINESS_APP_SECRET", raising=False)
        resp = await client.get(CALLBACK_PATH)
        assert resp.status_code == 400
        assert resp.json()["detail"] == "Missing required query parameter: code"

    @pytest.mark.asyncio
    async def test_callback_missing_app_secret_returns_400_not_configured(
        self, client, monkeypatch
    ):
        monkeypatch.delenv("TIKTOK_BUSINESS_APP_SECRET", raising=False)
        resp = await client.get(
            CALLBACK_PATH,
            params={"code": "auth_code", "state": "ignored"},
        )
        assert resp.status_code == 400
        assert resp.json()["detail"].startswith("TikTok Business OAuth is not configured yet")

    @pytest.mark.asyncio
    async def test_callback_does_not_require_jwt(self, client):
        resp = await client.get(CALLBACK_PATH)
        assert (
            resp.status_code != 401 or "authorization" not in resp.json().get("detail", "").lower()
        )

    @pytest.mark.asyncio
    async def test_callback_route_is_listed_in_openapi(self, client):
        openapi = await client.get("/openapi.json")
        assert openapi.status_code == 200
        assert CALLBACK_PATH in openapi.json()["paths"]
