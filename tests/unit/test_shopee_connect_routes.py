"""SAPI-C1 A1 / A3 / A14 / SEC: the Shopee connect routes against the real app (SQLite).

``/v1/auth/shopee/start?app=`` -> Shopee's page; ``/callback`` exchanges the code with THAT app's
partner key (the app comes from the signed state) and stores one grant per (shop, app);
``/status`` answers per app; ``/disconnect`` (Juli side) and ``/cancel`` -> Shopee ->
``/deauthorized`` (seller side) revoke the grant. Only HTTP to Shopee is replaced
(``httpx.MockTransport`` behind the real ``ShopeeAuth`` / ``ShopeeClient``), with the recorded
response shapes; no token or partner key appears in any response or log line.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select

from juli_backend.api.routes import auth_shopee
from juli_backend.models.shopee_credentials import ShopeeCredential
from juli_backend.repositories._base import utc_now_naive
from juli_backend.repositories.shopee_credentials import ShopeeCredentialRepo
from tests.support.api import authenticate, build_app, client_for
from tests.support.builders import make_tenant

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures/shopee_api"
KEYS = {"erp": "erp-key-SECRET", "ads": "ads-key-SECRET", "ams": "ams-key-SECRET"}
PIDS = {"erp": 1000001, "ads": 1000002, "ams": 1000003}
SHOPEE_SHOP = 2000002


def _fixture(name):
    body = json.loads((FIXTURES / name).read_text("utf-8"))
    body.pop("_comment", None)
    return body


@pytest.fixture(autouse=True)
def shopee_env(monkeypatch):
    monkeypatch.setenv("TIKTOK_TOKEN_ENCRYPTION_KEY", "unit-test-token-key")
    monkeypatch.setenv("SELLER_APP_BASE_URL", "https://seller.example.test/")
    monkeypatch.delenv("SHOPEE_RETURN_URL", raising=False)
    monkeypatch.setenv("SHOPEE_TEST_API_BASE_URL", "https://sandbox.example.test")
    monkeypatch.setenv("SHOPEE_REDIRECT_URI", "https://api.example.test/v1/auth/shopee/callback")
    monkeypatch.setenv(
        "SHOPEE_DEAUTHORIZED_URI", "https://api.example.test/v1/auth/shopee/deauthorized"
    )
    names = {"erp": "SHOPEE_TEST", "ads": "SHOPEE_TEST_ADS", "ams": "SHOPEE_TEST_AMS"}
    for app, prefix in names.items():
        monkeypatch.setenv(f"{prefix}_PARTNER_ID", str(PIDS[app]))
        monkeypatch.setenv(f"{prefix}_PARTNER_KEY", KEYS[app])


class ShopeeServer:
    """The recorded Shopee answers, per path; records every request."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.ams_terms_pending = True
        self.token_counter = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/api/v2/auth/token/get":
            self.token_counter += 1
            body = _fixture("token_get.json")
            pid = int(parse_qs(urlparse(str(request.url)).query)["partner_id"][0])
            app = next(a for a, p in PIDS.items() if p == pid)
            body["access_token"] = f"ACC-{app}-{self.token_counter}"
            body["refresh_token"] = f"REF-{app}-{self.token_counter}"
            body["shop_id_list"] = [SHOPEE_SHOP]
            return httpx.Response(200, json=body)
        if path == "/api/v2/shop/get_shop_info":
            return httpx.Response(200, json=_fixture("get_shop_info.json"))
        if path == "/api/v2/ams/get_shop_suggested_rate":
            if self.ams_terms_pending:
                return httpx.Response(200, json=_fixture("error_ams_terms.json"))
            return httpx.Response(200, json={"error": "", "request_id": "r", "response": {}})
        return httpx.Response(404, json={"error": "error_not_found", "request_id": "x"})


@pytest.fixture
def shopee(monkeypatch):
    server = ShopeeServer()
    transport = httpx.MockTransport(server)
    monkeypatch.setattr(auth_shopee, "_sync_http", lambda: httpx.Client(transport=transport))
    monkeypatch.setattr(auth_shopee, "_async_http", lambda: httpx.AsyncClient(transport=transport))
    return server


@pytest_asyncio.fixture
async def tenant(session):
    user, shop = await make_tenant(session)
    await session.commit()
    return user, shop


@pytest_asyncio.fixture
async def seller(session, tenant):
    user, shop = tenant
    app = build_app(session)
    authenticate(app, user=user, shop=shop)
    async with client_for(app) as client:
        yield client


@pytest_asyncio.fixture
async def anonymous(session):
    async with client_for(build_app(session)) as client:
        yield client


SETTINGS = "https://seller.example.test/settings"


def _to_settings(resp) -> None:
    """Rework 1: every callback / deauthorized outcome is a 302 to Cài đặt, with no query
    (no token, no code, no error detail); the UI refetches the status on load."""
    assert resp.status_code == 302, resp.text
    assert resp.headers["location"] == SETTINGS
    assert resp.text == "" or "ACC-" not in resp.text


async def _start(seller, app: str) -> str:
    resp = await seller.get("/v1/auth/shopee/start", params={"app": app})
    assert resp.status_code == 200, resp.text
    url = resp.json()["authorize_url"]
    return parse_qs(urlparse(url).query)["state"][0]


async def _connect(seller, anonymous, app: str):
    state = await _start(seller, app)
    return await anonymous.get(
        "/v1/auth/shopee/callback",
        params={"code": "CODE", "shop_id": SHOPEE_SHOP, "state": state},
    )


@pytest.mark.asyncio
async def test_start_answers_shopees_page_for_the_app(seller, shopee):
    resp = await seller.get("/v1/auth/shopee/start", params={"app": "ads"})
    url = urlparse(resp.json()["authorize_url"])
    q = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert url.netloc == "open.sandbox.test-stable.shopee.com" and url.path == "/auth"
    assert q["partner_id"] == str(PIDS["ads"]) and q["auth_type"] == "seller"
    assert q["redirect_uri"] == "https://api.example.test/v1/auth/shopee/callback"
    assert KEYS["ads"] not in resp.text


@pytest.mark.asyncio
async def test_start_refuses_an_unknown_app(seller, shopee):
    resp = await seller.get("/v1/auth/shopee/start", params={"app": "tiktok"})
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_start_without_partner_env_is_503(seller, shopee, monkeypatch):
    monkeypatch.delenv("SHOPEE_TEST_AMS_PARTNER_KEY")
    resp = await seller.get("/v1/auth/shopee/start", params={"app": "ams"})
    assert resp.status_code == 503


@pytest.mark.asyncio
async def test_a1_callback_stores_an_active_erp_grant_with_the_sellers_expiry(
    session, tenant, seller, anonymous, shopee
):
    _, shop = tenant
    resp = await _connect(seller, anonymous, "erp")
    _to_settings(resp)
    for secret in ("ACC-erp", "REF-erp", KEYS["erp"]):
        assert secret not in resp.text
    token_req = next(r for r in shopee.requests if r.url.path == "/api/v2/auth/token/get")
    assert parse_qs(urlparse(str(token_req.url)).query)["partner_id"] == [str(PIDS["erp"])]
    grant = await ShopeeCredentialRepo(session).active(shop.id, "erp", "sandbox")
    assert grant is not None and grant.shopee_shop_id == SHOPEE_SHOP
    assert grant.access_token.startswith("ACC-erp")
    # the grant's end comes from shop.get_shop_info's expire_time (the seller's choice)
    expected = datetime.fromtimestamp(1893456000, tz=UTC).replace(tzinfo=None)
    assert grant.grant_expires_at == expected


@pytest.mark.asyncio
async def test_a14_each_app_gets_its_own_grant_and_ams_terms_pending(
    session, tenant, seller, anonymous, shopee
):
    _, shop = tenant
    for app in ("erp", "ads", "ams"):
        resp = await _connect(seller, anonymous, app)
        _to_settings(resp)
    rows = (
        (await session.execute(select(ShopeeCredential).where(ShopeeCredential.shop_id == shop.id)))
        .scalars()
        .all()
    )
    assert sorted(r.app for r in rows) == ["ads", "ams", "erp"]
    by_app = {r.app: r for r in rows}
    assert by_app["ams"].terms_pending is True and by_app["ams"].status == "active"
    assert by_app["ads"].terms_pending is False
    # ads/ams never call a shop.* endpoint (the client refuses a module the app does not own)
    shop_calls = [r for r in shopee.requests if r.url.path == "/api/v2/shop/get_shop_info"]
    assert {parse_qs(urlparse(str(r.url)).query)["partner_id"][0] for r in shop_calls} == {
        str(PIDS["erp"])
    }


@pytest.mark.asyncio
async def test_a_state_is_bound_to_its_app_and_cannot_be_tampered(
    session, tenant, seller, anonymous, shopee
):
    state = await _start(seller, "ads")
    payload, _, signature = state.partition(".")
    forged = payload + "." + "0" * len(signature)
    resp = await anonymous.get(
        "/v1/auth/shopee/callback",
        params={"code": "C", "shop_id": SHOPEE_SHOP, "state": forged},
    )
    _to_settings(resp)
    assert not any(r.url.path == "/api/v2/auth/token/get" for r in shopee.requests)
    assert await ShopeeCredentialRepo(session).list_for_shop(tenant[1].id) == []


@pytest.mark.asyncio
async def test_callback_without_code_state_or_shop_goes_back_to_settings(anonymous, shopee):
    _to_settings(await anonymous.get("/v1/auth/shopee/callback"))
    _to_settings(
        await anonymous.get("/v1/auth/shopee/callback", params={"code": "C", "state": "s"})
    )
    assert shopee.requests == []


@pytest.mark.asyncio
async def test_a_failed_token_exchange_goes_back_to_settings_with_nothing_stored(
    session, tenant, seller, anonymous, shopee, monkeypatch
):
    state = await _start(seller, "erp")
    refused = {"error": "error_auth", "message": "code used", "request_id": "rq-x"}
    original = ShopeeServer.__call__  # MockTransport calls the instance: patch the class

    def _refuse(self, request):
        if request.url.path == "/api/v2/auth/token/get":
            self.requests.append(request)
            return httpx.Response(403, json=refused)
        return original(self, request)

    monkeypatch.setattr(ShopeeServer, "__call__", _refuse)
    resp = await anonymous.get(
        "/v1/auth/shopee/callback",
        params={"code": "CODE", "shop_id": SHOPEE_SHOP, "state": state},
    )
    _to_settings(resp)
    assert "rq-x" not in resp.headers["location"] and "code" not in resp.headers["location"]
    assert await ShopeeCredentialRepo(session).list_for_shop(tenant[1].id) == []


@pytest.mark.asyncio
async def test_shopee_return_url_overrides_the_settings_page(
    seller, anonymous, shopee, monkeypatch
):
    monkeypatch.setenv("SHOPEE_RETURN_URL", "https://other.example.test/settings/shopee")
    resp = await _connect(seller, anonymous, "erp")
    assert resp.status_code == 302
    assert resp.headers["location"] == "https://other.example.test/settings/shopee"


@pytest.mark.asyncio
async def test_status_answers_per_app_with_no_token(session, tenant, seller, anonymous, shopee):
    resp = await seller.get("/v1/auth/shopee/status")
    body = resp.json()
    assert body["environment"] == "sandbox"
    assert [a["app"] for a in body["apps"]] == ["erp", "ads", "ams"]
    assert all(a["state"] == "not_connected" for a in body["apps"])

    await _connect(seller, anonymous, "erp")
    await _connect(seller, anonymous, "ams")
    body = (await seller.get("/v1/auth/shopee/status")).json()
    apps = {a["app"]: a for a in body["apps"]}
    assert apps["erp"]["state"] == "connected" and apps["erp"]["required"] is True
    assert apps["erp"]["grant_expires_at"] is not None and apps["erp"]["expires_soon"] is False
    assert apps["ams"]["state"] == "connected" and apps["ams"]["terms_pending"] is True
    assert apps["ads"]["state"] == "not_connected" and apps["ads"]["grant_expires_at"] is None
    text = json.dumps(body)
    assert "ACC-" not in text and "REF-" not in text and "SECRET" not in text


@pytest.mark.asyncio
async def test_status_flags_a_grant_ending_within_7_days(
    session, tenant, seller, anonymous, shopee
):
    _, shop = tenant
    await _connect(seller, anonymous, "erp")
    repo = ShopeeCredentialRepo(session)
    grant = await repo.active(shop.id, "erp", "sandbox")
    await repo.set_grant_expires_at(grant.id, utc_now_naive() + timedelta(days=3))
    await session.commit()
    apps = {a["app"]: a for a in (await seller.get("/v1/auth/shopee/status")).json()["apps"]}
    assert apps["erp"]["expires_soon"] is True and apps["erp"]["expired"] is False


@pytest.mark.asyncio
async def test_status_past_end_is_expired_not_soon_and_null_end_is_neither(
    session, tenant, seller, anonymous, shopee
):
    _, shop = tenant
    await _connect(seller, anonymous, "erp")
    repo = ShopeeCredentialRepo(session)
    grant = await repo.active(shop.id, "erp", "sandbox")
    await repo.set_grant_expires_at(grant.id, utc_now_naive() - timedelta(days=1))
    await session.commit()
    apps = {a["app"]: a for a in (await seller.get("/v1/auth/shopee/status")).json()["apps"]}
    assert apps["erp"]["expires_soon"] is False and apps["erp"]["expired"] is True

    await repo.set_grant_expires_at(grant.id, None)
    await session.commit()
    apps = {a["app"]: a for a in (await seller.get("/v1/auth/shopee/status")).json()["apps"]}
    assert apps["erp"]["expires_soon"] is False and apps["erp"]["expired"] is False
    assert apps["ads"]["expires_soon"] is False and apps["ads"]["expired"] is False


@pytest.mark.asyncio
async def test_a3_juli_side_disconnect_revokes_only_that_app(
    session, tenant, seller, anonymous, shopee
):
    _, shop = tenant
    await _connect(seller, anonymous, "erp")
    await _connect(seller, anonymous, "ads")
    resp = await seller.post("/v1/auth/shopee/disconnect", params={"app": "ads"})
    assert resp.status_code == 200 and resp.json()["state"] == "revoked"
    apps = {a["app"]: a for a in (await seller.get("/v1/auth/shopee/status")).json()["apps"]}
    assert apps["ads"]["state"] == "revoked" and apps["erp"]["state"] == "connected"


@pytest.mark.asyncio
async def test_a3_seller_cancel_at_shopee_lands_and_revokes(
    session, tenant, seller, anonymous, shopee
):
    _, shop = tenant
    await _connect(seller, anonymous, "erp")
    resp = await seller.get("/v1/auth/shopee/cancel", params={"app": "erp"})
    cancel = urlparse(resp.json()["cancel_url"])
    assert cancel.path == "/api/v2/shop/cancel_auth_partner"
    redirect = parse_qs(cancel.query)["redirect"][0]
    landing = urlparse(redirect)
    assert landing.path == "/v1/auth/shopee/deauthorized"
    state = parse_qs(landing.query)["state"][0]
    # Shopee sends the browser back (it may append its own params)
    back = await anonymous.get(
        "/v1/auth/shopee/deauthorized", params={"state": state, "shop_id": SHOPEE_SHOP}
    )
    _to_settings(back)
    (row,) = await ShopeeCredentialRepo(session).list_for_shop(shop.id)
    assert row.status == "revoked"


@pytest.mark.asyncio
async def test_a_connect_state_cannot_revoke(session, tenant, seller, anonymous, shopee):
    await _connect(seller, anonymous, "erp")
    connect_state = await _start(seller, "erp")
    resp = await anonymous.get("/v1/auth/shopee/deauthorized", params={"state": connect_state})
    _to_settings(resp)
    (row,) = await ShopeeCredentialRepo(session).list_for_shop(tenant[1].id)
    assert row.status == "active"
    _to_settings(await anonymous.get("/v1/auth/shopee/deauthorized"))


@pytest.mark.asyncio
async def test_reconnect_after_revoke_is_active_again(session, tenant, seller, anonymous, shopee):
    _, shop = tenant
    await _connect(seller, anonymous, "erp")
    await seller.post("/v1/auth/shopee/disconnect", params={"app": "erp"})
    await _connect(seller, anonymous, "erp")
    (row,) = await ShopeeCredentialRepo(session).list_for_shop(shop.id)
    assert row.status == "active"


@pytest.mark.asyncio
async def test_sec_no_token_or_key_in_logs(seller, anonymous, shopee, caplog):
    caplog.set_level(logging.DEBUG)
    for app in ("erp", "ams"):
        await _connect(seller, anonymous, app)
    text = caplog.text + "".join(json.dumps(r.__dict__, default=str) for r in caplog.records)
    for secret in ("ACC-erp", "REF-erp", "ACC-ams", "REF-ams", *KEYS.values(), "CODE"):
        assert secret not in text, secret


def test_g_noblock_no_grant_means_no_client():
    import asyncio

    from juli_backend.integrations.shopee.grants import open_client

    queries: list[object] = []

    class NoSession:
        async def execute(self, *args, **_k):
            queries.append(args)
            raise AssertionError("an unknown app must not query")

    # the route-free guard: an unknown app never opens a client (no HTTP, no query)
    no_session = cast(Any, NoSession())
    assert asyncio.run(open_client(no_session, uuid.uuid4(), "tiktok")) is None
    assert queries == []
