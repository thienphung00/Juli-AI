"""SAPI-C1 A1 (unit half) / SEC: Shopee token exchange, refresh and the two seller links.

The real ``ShopeeAuth`` over ``httpx.MockTransport``, against the recorded response shapes in
``tests/fixtures/shopee_api/`` (fields only, fake values):

- ``POST /api/v2/auth/token/get`` and ``/auth/access_token/get`` are public-signed with the
  app's partner key; the body carries code / refresh token, partner_id and shop_id;
- the authorization link has spec v3 §6.7's params on the sandbox auth host;
- the cancel-authorization link is signed and redirects to Juli's ``/deauthorized`` landing;
- a Shopee error raises a typed error carrying ``request_id``; transport -> transient.
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from juli_backend.integrations.shopee.apps import ShopeeAppCredentials
from juli_backend.integrations.shopee.auth import ShopeeAuth
from juli_backend.integrations.shopee.errors import ShopeeAuthError, ShopeeTransportError
from juli_backend.integrations.shopee.signing import sign_public

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures/shopee_api"
KEY = "partner-key-SECRET"
PID = 1000001
NOW = 1700000000


def _fixture(name):
    body = json.loads((FIXTURES / name).read_text("utf-8"))
    body.pop("_comment", None)
    return body


def _auth(handler) -> tuple[ShopeeAuth, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def _h(request):
        seen.append(request)
        return handler(request)

    auth = ShopeeAuth(
        app="erp",
        credentials=ShopeeAppCredentials(partner_id=PID, partner_key=KEY),
        environment="sandbox",
        base_url="https://sandbox.example.test",
        http=httpx.Client(transport=httpx.MockTransport(_h)),
        clock=lambda: NOW,
    )
    return auth, seen


def _q(request):
    return {k: v[0] for k, v in parse_qs(urlparse(str(request.url)).query).items()}


def test_exchange_code_signs_publicly_and_posts_code_and_shop():
    auth, seen = _auth(lambda r: httpx.Response(200, json=_fixture("token_get.json")))
    data = auth.exchange_code("CODE-1", shop_id=2000002)
    assert data["access_token"] == "FAKE_ACCESS_TOKEN_0001" and data["expire_in"] == 14400
    (req,) = seen
    assert req.method == "POST" and req.url.path == "/api/v2/auth/token/get"
    q = _q(req)
    assert q["partner_id"] == str(PID) and q["timestamp"] == str(NOW)
    assert q["sign"] == sign_public(PID, KEY, "/api/v2/auth/token/get", NOW)
    assert json.loads(req.content) == {"code": "CODE-1", "partner_id": PID, "shop_id": 2000002}


def test_exchange_code_with_a_main_account():
    auth, seen = _auth(lambda r: httpx.Response(200, json=_fixture("token_get.json")))
    auth.exchange_code("CODE-2", main_account_id=3000003)
    assert json.loads(seen[0].content) == {
        "code": "CODE-2",
        "partner_id": PID,
        "main_account_id": 3000003,
    }


def test_exchange_code_needs_exactly_one_of_shop_or_main_account():
    auth, _ = _auth(lambda r: httpx.Response(200, json={}))
    expected = "exchange_code needs exactly one of shop_id or main_account_id"
    with pytest.raises(ValueError) as neither:
        auth.exchange_code("C")
    with pytest.raises(ValueError) as both:
        auth.exchange_code("C", shop_id=1, main_account_id=2)
    assert str(neither.value) == str(both.value) == expected


def test_refresh_posts_the_refresh_token_for_the_shop():
    auth, seen = _auth(lambda r: httpx.Response(200, json=_fixture("access_token_get.json")))
    data = auth.refresh_access_token("OLD-REF", 2000002)
    assert data["refresh_token"] == "FAKE_REFRESH_TOKEN_0002"
    (req,) = seen
    assert req.url.path == "/api/v2/auth/access_token/get"
    assert _q(req)["sign"] == sign_public(PID, KEY, "/api/v2/auth/access_token/get", NOW)
    assert json.loads(req.content) == {
        "refresh_token": "OLD-REF",
        "partner_id": PID,
        "shop_id": 2000002,
    }


def test_a_refused_refresh_raises_a_non_transient_error_with_request_id():
    body = {"error": "error_param", "message": "Invalid refresh_token", "request_id": "rq"}
    auth, _ = _auth(lambda r: httpx.Response(400, json=body))
    with pytest.raises(ShopeeAuthError) as exc:
        auth.refresh_access_token("OLD-REF", 2000002)
    assert not exc.value.transient and exc.value.request_id == "rq"
    assert exc.value.needs_reauth  # an invalid refresh token ends the grant (rework 2)
    assert "OLD-REF" not in str(exc.value)


def test_a_transport_failure_is_transient():
    def _boom(request):
        raise httpx.ConnectTimeout("timed out", request=request)

    auth, _ = _auth(_boom)
    with pytest.raises(ShopeeTransportError) as exc:
        auth.refresh_access_token("OLD-REF", 2000002)
    assert exc.value.transient is True
    assert (exc.value.error, exc.value.message) == ("transport_error", "ConnectTimeout")


def test_authorize_url_has_the_spec_params_on_the_sandbox_host():
    auth, _ = _auth(lambda r: httpx.Response(200, json={}))
    url = auth.authorize_url("https://api.example.test/v1/auth/shopee/callback", "STATE")
    parsed = urlparse(url)
    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == (
        "https://open.sandbox.test-stable.shopee.com/auth"
    )
    assert _q(httpx.Request("GET", url)) == {
        "partner_id": str(PID),
        "auth_type": "seller",
        "redirect_uri": "https://api.example.test/v1/auth/shopee/callback",
        "response_type": "code",
        "state": "STATE",
    }
    assert KEY not in url


def test_cancel_url_is_signed_and_redirects_to_juli():
    auth, _ = _auth(lambda r: httpx.Response(200, json={}))
    url = auth.cancel_authorization_url("https://api.example.test/v1/auth/shopee/deauthorized?s=1")
    req = httpx.Request("GET", url)
    assert req.url.host == "sandbox.example.test"
    assert req.url.path == "/api/v2/shop/cancel_auth_partner"
    q = _q(req)
    assert q["sign"] == sign_public(PID, KEY, "/api/v2/shop/cancel_auth_partner", NOW)
    assert q["redirect"] == "https://api.example.test/v1/auth/shopee/deauthorized?s=1"
    assert KEY not in url
