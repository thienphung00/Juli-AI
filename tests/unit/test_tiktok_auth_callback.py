"""Route tests for TikTok OAuth callback infrastructure (GET /v1/auth/tiktok/callback)."""

import uuid
from unittest.mock import MagicMock

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from juli_backend.core.security.oauth_state import (
    SELLER_CONNECT_FLOW,
    mint_oauth_state,
)
from juli_backend.integrations.tiktok.exceptions import (
    AuthenticationError,
)
from juli_backend.models.models import TikTokCredential

APP_KEY = "test_app_key"
APP_SECRET = "test_app_secret"
CALLBACK_PATH = "/v1/auth/tiktok/callback"
# P4-isv-callback-return: a browser gets a 303 to the web app; JSON only on request.
JSON_ACCEPT = {"Accept": "application/json"}

TOKEN_FIXTURE = {
    "access_token": "ROW_secret_access",
    "refresh_token": "ROW_secret_refresh",
    "access_token_expire_in": 604800,
    "open_id": "seller_123",
    "seller_name": "Test Shop",
}


def _build_state(user_id: uuid.UUID, *, secret: str = APP_SECRET) -> str:
    """Mint the state with the PRODUCTION minter, not a local copy of its format.

    This used to hand-roll the base64+HMAC bytes. That is the shape #1970's
    review calls out: a local reimplementation of a collaborator's format proves
    the route accepts *this file's* idea of a state, not the one the application
    actually issues. When #1970 added `flow` and `iat` claims and made the
    verifier require them, the hand-rolled state silently stopped being valid
    and these tests turned red on a 401 -- the right answer arriving through the
    wrong channel. Calling the real minter means the next change to the format
    is either compatible or caught at its source.
    """
    return mint_oauth_state(user_id, secret=secret, flow=SELLER_CONNECT_FLOW)


@pytest.fixture(autouse=True)
def tiktok_oauth_env(monkeypatch):
    monkeypatch.setenv("TIKTOK_APP_SECRET", APP_SECRET)
    monkeypatch.setenv("TIKTOK_APP_KEY", APP_KEY)


@pytest.fixture(autouse=True)
def mock_token_exchange(monkeypatch):
    mock = MagicMock(return_value=dict(TOKEN_FIXTURE))
    monkeypatch.setattr(
        "juli_backend.integrations.tiktok.auth.TikTokAuth.exchange_code",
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


class TestOAuthCallbackRoute:
    @pytest.mark.asyncio
    async def test_callback_missing_params_returns_400(self, client):
        resp = await client.get(CALLBACK_PATH, headers=JSON_ACCEPT)
        assert resp.status_code == 400
        assert "code" in resp.json()["detail"].lower()

    @pytest.mark.asyncio
    async def test_callback_accepts_code_without_state(self, client, mock_token_exchange):
        """Partner Center redirects with code but no state (App Review flow)."""
        resp = await client.get(
            CALLBACK_PATH,
            headers=JSON_ACCEPT,
            params={
                "app_key": "6kdu4f07vvlv9",
                "code": "ROW_test_auth_code",
                "locale": "vi-VN",
                "shop_region": "VN",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert "accepted" in body["message"].lower()
        assert body["open_id_present"] is True
        mock_token_exchange.assert_called_once_with("ROW_test_auth_code")

    @pytest.mark.asyncio
    async def test_callback_rejects_invalid_state(self, client, mock_token_exchange):
        resp = await client.get(
            CALLBACK_PATH,
            headers=JSON_ACCEPT,
            params={"code": "auth_code", "state": "tampered.state"},
        )
        assert resp.status_code == 401
        mock_token_exchange.assert_not_called()

    @pytest.mark.asyncio
    async def test_callback_exchanges_code_and_returns_sanitized_response(
        self, client, session, user_id, mock_token_exchange
    ):
        state = _build_state(user_id)
        resp = await client.get(
            CALLBACK_PATH,
            headers=JSON_ACCEPT,
            params={"code": "auth_code_123", "state": state},
        )

        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert "accepted" in body["message"].lower()
        assert body["open_id_present"] is True
        assert body["access_token_expires_in"] == 604800
        mock_token_exchange.assert_called_once_with("auth_code_123")

        raw = resp.text
        assert TOKEN_FIXTURE["access_token"] not in raw
        assert TOKEN_FIXTURE["refresh_token"] not in raw

        stored = await session.execute(
            select(TikTokCredential.access_token, TikTokCredential.refresh_token)
        )
        stored_access_token, stored_refresh_token = stored.one()
        assert stored_access_token != TOKEN_FIXTURE["access_token"]
        assert stored_refresh_token != TOKEN_FIXTURE["refresh_token"]

    @pytest.mark.asyncio
    async def test_callback_token_exchange_failure_returns_502(self, client, mock_token_exchange):
        mock_token_exchange.side_effect = AuthenticationError(
            code=100002, message="Invalid auth code"
        )
        resp = await client.get(
            CALLBACK_PATH,
            headers=JSON_ACCEPT,
            params={"code": "bad_code"},
        )
        assert resp.status_code == 502
        assert resp.json()["detail"] == "TikTok token exchange failed"
        assert TOKEN_FIXTURE["access_token"] not in resp.text

    @pytest.mark.asyncio
    async def test_callback_missing_app_key_returns_503(self, client, monkeypatch):
        monkeypatch.delenv("TIKTOK_APP_KEY", raising=False)
        resp = await client.get(CALLBACK_PATH, headers=JSON_ACCEPT, params={"code": "auth_code"})
        assert resp.status_code == 503
        assert resp.json()["detail"] == "TikTok OAuth is not configured"

    @pytest.mark.asyncio
    async def test_callback_missing_app_secret_returns_503(self, client, monkeypatch):
        monkeypatch.delenv("TIKTOK_APP_SECRET", raising=False)
        resp = await client.get(CALLBACK_PATH, headers=JSON_ACCEPT, params={"code": "auth_code"})
        assert resp.status_code == 503
        assert resp.json()["detail"] == "TikTok OAuth is not configured"

    @pytest.mark.asyncio
    async def test_callback_does_not_require_jwt(self, client):
        """Public OAuth redirect must not require Supabase JWT."""
        resp = await client.get(CALLBACK_PATH, headers=JSON_ACCEPT)
        assert (
            resp.status_code != 401 or "authorization" not in resp.json().get("detail", "").lower()
        )

    @pytest.mark.asyncio
    async def test_callback_route_is_listed_in_openapi(self, client):
        openapi = await client.get("/openapi.json")
        assert openapi.status_code == 200
        assert CALLBACK_PATH in openapi.json()["paths"]


# -- P4-isv-callback-return: the browser is sent back to the seller web app ------------------

WEB_BASE = "https://web.example.test"
ROUTE_MODULE = "juli_backend.api.routes.auth_tiktok"


@pytest.fixture
def web_base(monkeypatch):
    # A trailing slash in the setting must not double the path separator.
    monkeypatch.setenv("SELLER_APP_BASE_URL", f"{WEB_BASE}/")
    return WEB_BASE


def _location(resp) -> str:
    assert resp.status_code == 303, resp.text
    return resp.headers["location"]


class TestOAuthCallbackRedirect:
    @pytest.mark.asyncio
    async def test_success_redirects_to_connect_page_with_the_new_shop(
        self, client, session, user_id, web_base
    ):
        from juli_backend.models.models import Shop

        resp = await client.get(
            CALLBACK_PATH, params={"code": "auth_code", "state": _build_state(user_id)}
        )

        shop_id = (
            await session.execute(select(Shop.id).where(Shop.user_id == user_id))
        ).scalar_one()
        assert _location(resp) == f"{web_base}/auth/connect-shop?connected={shop_id}"
        assert TOKEN_FIXTURE["access_token"] not in resp.text

    @pytest.mark.asyncio
    async def test_browser_accept_header_gets_the_redirect(self, client, user_id, web_base):
        resp = await client.get(
            CALLBACK_PATH,
            params={"code": "auth_code", "state": _build_state(user_id)},
            headers={"Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8"},
        )
        assert _location(resp).startswith(f"{web_base}/auth/connect-shop?connected=")

    @pytest.mark.asyncio
    async def test_default_base_is_the_production_web_app(self, client, user_id, monkeypatch):
        monkeypatch.delenv("SELLER_APP_BASE_URL", raising=False)
        resp = await client.get(CALLBACK_PATH)
        assert _location(resp) == "https://demo.app-juli.com/auth/connect-shop?error=missing_code"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "params",
        [
            {},
            {"state": "anything"},
            {"error": "access_denied", "error_description": "<script>x</script>"},
        ],
    )
    async def test_no_code_redirects_missing_code_and_never_echoes_error_text(
        self, client, web_base, mock_token_exchange, params
    ):
        resp = await client.get(CALLBACK_PATH, params=params)
        assert _location(resp) == f"{web_base}/auth/connect-shop?error=missing_code"
        mock_token_exchange.assert_not_called()

    @pytest.mark.asyncio
    async def test_bad_state_redirects_state_invalid(self, client, web_base, mock_token_exchange):
        resp = await client.get(CALLBACK_PATH, params={"code": "c", "state": "tampered.state"})
        assert _location(resp) == f"{web_base}/auth/connect-shop?error=state_invalid"
        mock_token_exchange.assert_not_called()

    @pytest.mark.asyncio
    async def test_expired_state_redirects_state_invalid(
        self, client, user_id, web_base, monkeypatch
    ):
        import time

        state = mint_oauth_state(
            user_id,
            secret=APP_SECRET,
            flow=SELLER_CONNECT_FLOW,
            now=int(time.time()) - 7 * 24 * 3600,
        )
        resp = await client.get(CALLBACK_PATH, params={"code": "c", "state": state})
        assert _location(resp) == f"{web_base}/auth/connect-shop?error=state_invalid"

    @pytest.mark.asyncio
    async def test_missing_state_in_production_redirects_state_invalid(
        self, client, web_base, monkeypatch, mock_token_exchange
    ):
        from juli_backend.services.tiktok import oauth

        monkeypatch.setattr(oauth, "is_production", lambda: True)
        resp = await client.get(CALLBACK_PATH, params={"code": "c"})
        assert _location(resp) == f"{web_base}/auth/connect-shop?error=state_invalid"
        mock_token_exchange.assert_not_called()

    @pytest.mark.asyncio
    async def test_token_exchange_failure_redirects_exchange_failed(
        self, client, user_id, web_base, mock_token_exchange
    ):
        mock_token_exchange.side_effect = AuthenticationError(
            code=100002, message="Invalid auth code"
        )
        resp = await client.get(
            CALLBACK_PATH, params={"code": "bad", "state": _build_state(user_id)}
        )
        assert _location(resp) == f"{web_base}/auth/connect-shop?error=exchange_failed"

    @pytest.mark.asyncio
    async def test_shop_claimed_by_another_account_redirects_shop_claimed(
        self, client, user_id, web_base, monkeypatch
    ):
        from unittest.mock import AsyncMock

        from juli_backend.core.security import ShopClaimedByAnotherAccount

        monkeypatch.setattr(
            f"{ROUTE_MODULE}.complete_tiktok_oauth_callback",
            AsyncMock(side_effect=ShopClaimedByAnotherAccount("already connected")),
        )
        resp = await client.get(CALLBACK_PATH, params={"code": "c", "state": _build_state(user_id)})
        assert _location(resp) == f"{web_base}/auth/connect-shop?error=shop_claimed"

    @pytest.mark.asyncio
    async def test_shop_claimed_json_path_keeps_401(self, client, user_id, monkeypatch):
        from unittest.mock import AsyncMock

        from juli_backend.core.security import ShopClaimedByAnotherAccount

        monkeypatch.setattr(
            f"{ROUTE_MODULE}.complete_tiktok_oauth_callback",
            AsyncMock(side_effect=ShopClaimedByAnotherAccount("already connected")),
        )
        resp = await client.get(
            CALLBACK_PATH, headers=JSON_ACCEPT, params={"code": "c", "state": _build_state(user_id)}
        )
        assert resp.status_code == 401

    @pytest.mark.asyncio
    @pytest.mark.parametrize("missing", ["TIKTOK_APP_KEY", "TIKTOK_APP_SECRET"])
    async def test_not_configured_redirects_unavailable(
        self, client, web_base, monkeypatch, missing
    ):
        monkeypatch.delenv(missing, raising=False)
        resp = await client.get(CALLBACK_PATH, params={"code": "auth_code"})
        assert _location(resp) == f"{web_base}/auth/connect-shop?error=unavailable"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "crafted",
        [
            {"redirect_uri": "https://evil.example"},
            {"next": "https://evil.example"},
            {"return_to": "//evil.example"},
            {
                "locale": "https://evil.example",
                "shop_region": "@evil.example",
                "app_key": "x/../evil",
            },
        ],
    )
    async def test_crafted_params_cannot_change_the_location(
        self, client, user_id, web_base, crafted
    ):
        ok = await client.get(
            CALLBACK_PATH, params={"code": "auth_code", "state": _build_state(user_id), **crafted}
        )
        bad = await client.get(CALLBACK_PATH, params={"code": "c", "state": "x.y", **crafted})
        for resp in (ok, bad):
            location = _location(resp)
            assert location.startswith(f"{web_base}/auth/connect-shop?")
            assert "evil" not in location
