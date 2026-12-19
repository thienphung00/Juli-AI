"""SAPI-C1 S2 / A14 / SEC: the one Shopee API client (spec v3 §6.1 row 3, §6.6 "AMS terms").

Every test drives the REAL ``ShopeeClient`` over ``httpx.MockTransport``; the grant double
implements the ``GrantHandle`` protocol with the exact method signatures (no ``**kwargs``
doubles), so a contract change breaks here.

- ``error_auth`` / ``invalid_acceess_token`` -> one reactive refresh, one retry, then a typed error;
- ``error_system_busy`` / ``error_inner`` (and transport 5xx) -> backoff, bounded attempts;
- AMS "Please agree to the AMS T&C" ``error_business`` -> ``terms_pending = True`` on the grant,
  a typed error, no refresh (status stays active: the grant is not touched otherwise);
- ``request_id`` captured on every response, success or error;
- the client refuses a module its app does not own, before any HTTP;
- no token or partner key in captured logs or in an error's text.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from juli_backend.integrations.shopee.apps import ShopeeAppCredentials
from juli_backend.integrations.shopee.client import ShopeeClient, ShopeeResponse
from juli_backend.integrations.shopee.errors import (
    ShopeeApiError,
    ShopeeAuthError,
    ShopeeBusyError,
    ShopeeModuleNotOwnedError,
    ShopeeTermsPendingError,
)
from juli_backend.integrations.shopee.signing import sign_shop

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures/shopee_api"
KEY = "test-partner-key-SECRET"
PARTNER_ID = 1000001
SHOP = 2000002
TOKEN_A = "ACCESS_TOKEN_SECRET_A"
TOKEN_B = "ACCESS_TOKEN_SECRET_B"
NOW = 1700000000


def _fixture(name: str) -> dict:
    body = json.loads((FIXTURES / name).read_text("utf-8"))
    body.pop("_comment", None)
    return body


class FakeGrant:
    """A ``GrantHandle``: the client's only view of a stored grant."""

    def __init__(self, app: str, *, refreshed_token: str | None = TOKEN_B) -> None:
        self.app = app
        self.shopee_shop_id = SHOP
        self._token = TOKEN_A
        self._refreshed_token = refreshed_token
        self.force_refresh_calls = 0
        self.terms_pending_writes: list[bool] = []

    async def access_token(self) -> str:
        return self._token

    async def force_refresh(self) -> str | None:
        self.force_refresh_calls += 1
        if self._refreshed_token is not None:
            self._token = self._refreshed_token
        return self._refreshed_token

    async def set_terms_pending(self, pending: bool) -> None:
        self.terms_pending_writes.append(pending)


class Recorder:
    def __init__(self, *bodies: tuple[int, dict]) -> None:
        self._bodies = list(bodies)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        status, body = self._bodies.pop(0)
        return httpx.Response(status, json=body)


def _client(app: str, grant: FakeGrant, recorder: Recorder, sleeps: list[float]) -> ShopeeClient:
    async def _sleep(seconds: float) -> None:
        sleeps.append(seconds)

    return ShopeeClient(
        app=app,
        credentials=ShopeeAppCredentials(partner_id=PARTNER_ID, partner_key=KEY),
        base_url="https://sandbox.example.test",
        grant=grant,
        http=httpx.AsyncClient(transport=httpx.MockTransport(recorder)),
        sleep=_sleep,
        clock=lambda: NOW,
    )


OK = (200, {"error": "", "message": "", "request_id": "rid-ok", "response": {"x": 1}})


@pytest.mark.asyncio
async def test_a_shop_call_is_signed_with_the_apps_key_and_captures_request_id():
    grant = FakeGrant("erp")
    rec = Recorder(OK)
    resp = await _client("erp", grant, rec, []).call("/api/v2/shop/get_shop_info")
    assert isinstance(resp, ShopeeResponse)
    assert resp.request_id == "rid-ok" and resp.body["response"] == {"x": 1}
    (req,) = rec.requests
    assert req.method == "GET"
    q = {k: v[0] for k, v in parse_qs(urlparse(str(req.url)).query).items()}
    assert q["partner_id"] == str(PARTNER_ID) and q["shop_id"] == str(SHOP)
    assert q["timestamp"] == str(NOW)
    assert q["sign"] == sign_shop(PARTNER_ID, KEY, "/api/v2/shop/get_shop_info", NOW, TOKEN_A, SHOP)


@pytest.mark.asyncio
async def test_a_body_makes_it_a_post_with_json():
    rec = Recorder(OK)
    await _client("erp", FakeGrant("erp"), rec, []).call(
        "/api/v2/product/update_price", body={"item_id": 1}
    )
    (req,) = rec.requests
    assert req.method == "POST" and json.loads(req.content) == {"item_id": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["error_auth", "invalid_acceess_token"])
async def test_an_auth_error_refreshes_once_and_retries_once(code):
    grant = FakeGrant("erp")
    rec = Recorder((403, {"error": code, "message": "m", "request_id": "rid-1"}), OK)
    resp = await _client("erp", grant, rec, []).call("/api/v2/shop/get_shop_info")
    assert resp.request_id == "rid-ok"
    assert grant.force_refresh_calls == 1
    second = {k: v[0] for k, v in parse_qs(urlparse(str(rec.requests[1].url)).query).items()}
    assert second["access_token"] == TOKEN_B


@pytest.mark.asyncio
async def test_a_second_auth_error_after_the_retry_raises_and_does_not_loop():
    grant = FakeGrant("erp")
    bad = (403, {"error": "error_auth", "message": "m", "request_id": "rid-2"})
    rec = Recorder(bad, bad)
    with pytest.raises(ShopeeAuthError) as exc:
        await _client("erp", grant, rec, []).call("/api/v2/shop/get_shop_info")
    assert exc.value.request_id == "rid-2"
    assert grant.force_refresh_calls == 1 and len(rec.requests) == 2


@pytest.mark.asyncio
async def test_a_refresh_that_ends_in_needs_reauth_raises_without_a_retry():
    grant = FakeGrant("erp", refreshed_token=None)
    rec = Recorder((403, {"error": "invalid_acceess_token", "message": "m", "request_id": "r"}))
    with pytest.raises(ShopeeAuthError):
        await _client("erp", grant, rec, []).call("/api/v2/shop/get_shop_info")
    assert len(rec.requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["error_system_busy", "error_inner"])
async def test_busy_backs_off_then_succeeds(code):
    sleeps: list[float] = []
    rec = Recorder((200, {"error": code, "message": "m", "request_id": "rb"}), OK)
    resp = await _client("erp", FakeGrant("erp"), rec, sleeps).call("/api/v2/shop/get_shop_info")
    assert resp.request_id == "rid-ok" and sleeps == [1.0]


@pytest.mark.asyncio
async def test_busy_gives_up_after_the_bounded_attempts_with_growing_backoff():
    sleeps: list[float] = []
    busy = (200, {"error": "error_system_busy", "message": "m", "request_id": "rb"})
    rec = Recorder(busy, busy, busy)
    with pytest.raises(ShopeeBusyError) as exc:
        await _client("erp", FakeGrant("erp"), rec, sleeps).call("/api/v2/shop/get_shop_info")
    assert exc.value.transient and exc.value.request_id == "rb"
    assert sleeps == [1.0, 2.0] and len(rec.requests) == 3


@pytest.mark.asyncio
async def test_a_transport_5xx_backs_off_like_busy():
    sleeps: list[float] = []
    rec = Recorder((502, {"error": "", "message": "bad gateway"}), OK)
    resp = await _client("erp", FakeGrant("erp"), rec, sleeps).call("/api/v2/shop/get_shop_info")
    assert resp.request_id == "rid-ok" and sleeps == [1.0]


@pytest.mark.asyncio
async def test_ams_terms_error_sets_terms_pending_and_does_not_refresh():
    grant = FakeGrant("ams")
    rec = Recorder((200, _fixture("error_ams_terms.json")))
    with pytest.raises(ShopeeTermsPendingError) as exc:
        await _client("ams", grant, rec, []).call("/api/v2/ams/get_shop_suggested_rate")
    assert grant.terms_pending_writes == [True]
    assert grant.force_refresh_calls == 0
    assert exc.value.request_id == "fake0000000000000000000000000004"


@pytest.mark.asyncio
async def test_another_business_error_is_a_plain_api_error():
    grant = FakeGrant("erp")
    rec = Recorder((200, {"error": "error_param", "message": "bad", "request_id": "rp"}))
    with pytest.raises(ShopeeApiError) as exc:
        await _client("erp", grant, rec, []).call("/api/v2/product/get_item_list")
    assert exc.value.error == "error_param" and not exc.value.transient
    assert grant.terms_pending_writes == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "app, path",
    [
        ("erp", "/api/v2/ads/get_total_balance"),
        ("erp", "/api/v2/ams/get_shop_suggested_rate"),
        ("ads", "/api/v2/shop/get_shop_info"),
        ("ads", "/api/v2/ams/get_shop_performance"),
        ("ams", "/api/v2/ads/get_total_balance"),
        ("ams", "/api/v2/product/get_item_list"),
    ],
)
async def test_the_client_refuses_a_module_its_app_does_not_own(app, path):
    rec = Recorder()
    with pytest.raises(ShopeeModuleNotOwnedError):
        await _client(app, FakeGrant(app), rec, []).call(path)
    assert rec.requests == []


@pytest.mark.asyncio
async def test_no_token_or_key_reaches_logs_or_error_text(caplog):
    caplog.set_level(logging.DEBUG)
    grant = FakeGrant("erp")
    bad = (403, {"error": "error_auth", "message": "m", "request_id": "r"})
    rec = Recorder(OK, bad, bad)
    client = _client("erp", grant, rec, [])
    await client.call("/api/v2/shop/get_shop_info")
    with pytest.raises(ShopeeAuthError) as exc:
        await client.call("/api/v2/shop/get_shop_info")
    text = caplog.text + str(exc.value) + repr(exc.value)
    for record in caplog.records:
        text += json.dumps(record.__dict__, default=str)
    for secret in (TOKEN_A, TOKEN_B, KEY):
        assert secret not in text
    assert "shopee_api_call" in caplog.text


def test_httpx_request_log_masks_the_token_and_the_sign(caplog):
    """Rework 3: httpx logs each request URL at INFO, and Shopee carries the access token and
    the sign in the query. A real httpx request, through the filter the client installs on
    the ``httpx`` logger, comes out masked; the rest of the URL stays readable."""
    from juli_backend.integrations.shopee import client as client_module

    client_module.install_httpx_redaction()  # idempotent: the import already installed it
    httpx_logger = logging.getLogger("httpx")
    assert sum(isinstance(f, client_module._RedactShopeeQuery) for f in httpx_logger.filters) == 1
    caplog.set_level(logging.INFO, logger="httpx")
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200))) as http:
        http.get(
            "https://sandbox.example.test/api/v2/shop/get_shop_info",
            params={
                "partner_id": 1000001,
                "timestamp": 1700000000,
                "access_token": "ACC-LEAK-1",
                "shop_id": 2000002,
                "sign": "deadbeefSIGN",
            },
        )
    records = [r for r in caplog.records if r.name == "httpx"]
    assert records, "httpx logged no request: the test proves nothing"
    line = records[-1].getMessage()
    assert "ACC-LEAK-1" not in line and "deadbeefSIGN" not in line
    assert "access_token=***" in line and "sign=***" in line
    assert "partner_id=1000001" in line and "shop_id=2000002" in line
    assert "ACC-LEAK-1" not in caplog.text and "deadbeefSIGN" not in caplog.text
