"""R0-tiktok-ads T1 / T2: the advertiser grant is stored for the shop the signed state names.

- ``.../start`` needs the JWT user AND a writable ``X-Shop-Id`` shop; the state carries both;
- the callback verifies the state, re-checks the user may write that shop, and only then spends
  the auth code; a tampered state, a pre-R0 state with no shop, or another seller's shop is 401
  with no exchange;
- the long-term token (no refresh, no expiry) lands in ``tiktok_business_grants`` sealed, one
  ``tiktok_ads_links`` row per advertiser id; nothing in ``tiktok_credentials``, no user or shop
  created; the refresh beat never sees it;
- an answer with no access token is 502; the token never reaches the response or the logs.

Fixtures are synthetic (no live TikTok call): the exchange is a MagicMock.
"""

from __future__ import annotations

import logging
import time
import uuid
from pathlib import Path
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import func, select

from juli_backend.core.security.oauth_state import mint_oauth_state, verify_oauth_state
from juli_backend.models.models import Shop, TikTokCredential, User
from juli_backend.models.tiktok_business import TikTokAdsLink, TikTokBusinessGrant
from juli_backend.services.tiktok.business_oauth_start import ADVERTISER_FLOW
from tests.support.api import authenticate, client_for
from tests.support.builders import make_tenant

APP_ID = "test_business_app_id"
APP_SECRET = "test_business_app_secret"
START = "/v1/auth/tiktok/business/start"
CALLBACK = "/v1/auth/tiktok/business/callback"
SECRET_TOKEN = "SYNTH_long_term_access_token"
TOKEN = {"access_token": SECRET_TOKEN, "advertiser_ids": ["9000000000001", "9000000000002"]}
SRC = Path(__file__).resolve().parents[2] / "backend/src/juli_backend"


@pytest.fixture(autouse=True)
def business_env(monkeypatch):
    monkeypatch.setenv("TIKTOK_BUSINESS_APP_ID", APP_ID)
    monkeypatch.setenv("TIKTOK_BUSINESS_APP_SECRET", APP_SECRET)


@pytest.fixture
def exchange(monkeypatch):
    mock = MagicMock(return_value={**TOKEN, "scope": [4, 7]})
    monkeypatch.setattr(
        "juli_backend.integrations.tiktok.business_advertiser_auth."
        "TikTokBusinessAdvertiserAuth.exchange_code",
        mock,
    )
    return mock


@pytest.fixture
def no_backfill(monkeypatch):
    """The callback queues a backfill after commit; here it is recorded, never sent."""
    queued: list[tuple[str, list[str]]] = []

    def _record(shop_id, advertiser_ids):
        queued.append((str(shop_id), list(advertiser_ids)))

    monkeypatch.setattr(
        "juli_backend.api.routes.auth_tiktok_business_advertiser._start_backfill", _record
    )
    return queued


def _state(user_id: uuid.UUID, shop_id: uuid.UUID | None) -> str:
    return mint_oauth_state(user_id, secret=APP_SECRET, flow=ADVERTISER_FLOW, business_id=shop_id)


async def _count(session, model) -> int:
    return (await session.execute(select(func.count()).select_from(model))).scalar_one()


async def test_state_binds_shop(app, tenant):
    user, shop = tenant
    authenticate(app, user=user, shop=shop)
    async with client_for(app) as client:
        response = await client.get(START)
    assert response.status_code == 200
    state = parse_qs(urlparse(response.json()["authorize_url"]).query)["state"][0]
    verified = verify_oauth_state(state, secret=APP_SECRET, expected_flow=ADVERTISER_FLOW)
    assert (verified.user_id, verified.business_id) == (user.id, shop.id)


async def test_advertiser_callback_stores_grant_without_refresh_token(
    app, session, tenant, exchange, no_backfill
):
    user, shop = tenant
    async with client_for(app) as client:
        response = await client.get(
            CALLBACK, params={"auth_code": "ac-1", "state": _state(user.id, shop.id)}
        )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "ok"
    exchange.assert_called_once_with("ac-1")
    grant = (await session.execute(select(TikTokBusinessGrant))).scalar_one()
    assert (grant.shop_id, grant.kind, grant.authorized_by_user_id) == (
        shop.id,
        "advertiser",
        user.id,
    )
    assert grant.refresh_token is None and grant.token_expires_at is None
    assert grant.access_token != SECRET_TOKEN  # sealed by the repository
    links = await session.execute(select(TikTokAdsLink).order_by(TikTokAdsLink.advertiser_id))
    assert [(link.shop_id, link.advertiser_id, link.grant_id) for link in links.scalars()] == [
        (shop.id, "9000000000001", grant.id),
        (shop.id, "9000000000002", grant.id),
    ]
    assert no_backfill == [(str(shop.id), ["9000000000001", "9000000000002"])]


async def test_advertiser_callback_keeps_the_token_scope_list(
    app, session, tenant, exchange, no_backfill
):
    user, shop = tenant
    async with client_for(app) as client:
        response = await client.get(
            CALLBACK, params={"auth_code": "ac-1", "state": _state(user.id, shop.id)}
        )
    assert response.status_code == 200, response.text
    grant = (await session.execute(select(TikTokBusinessGrant))).scalar_one()
    assert grant.scopes == "4,7"


async def test_reconnect_adds_a_newer_grant_and_no_duplicate_link(
    app, session, tenant, exchange, no_backfill
):
    user, shop = tenant
    async with client_for(app) as client:
        for code in ("ac-1", "ac-2"):
            response = await client.get(
                CALLBACK, params={"auth_code": code, "state": _state(user.id, shop.id)}
            )
            assert response.status_code == 200
    assert await _count(session, TikTokBusinessGrant) == 2
    assert await _count(session, TikTokAdsLink) == 2
    # the second connect links nothing new, so it starts no second backfill
    assert no_backfill == [(str(shop.id), ["9000000000001", "9000000000002"])]


async def test_no_tiktok_credentials_row_written(app, session, tenant, exchange, no_backfill):
    user, shop = tenant
    users_before, shops_before = await _count(session, User), await _count(session, Shop)
    async with client_for(app) as client:
        response = await client.get(
            CALLBACK, params={"auth_code": "ac-1", "state": _state(user.id, shop.id)}
        )
    assert response.status_code == 200
    assert await _count(session, TikTokCredential) == 0
    assert (await _count(session, User), await _count(session, Shop)) == (
        users_before,
        shops_before,
    )


async def test_callback_without_access_token_is_502(app, session, tenant, exchange, no_backfill):
    user, shop = tenant
    exchange.return_value = {"advertiser_ids": ["9000000000001"]}
    async with client_for(app) as client:
        response = await client.get(
            CALLBACK, params={"auth_code": "ac-1", "state": _state(user.id, shop.id)}
        )
    assert response.status_code == 502
    assert response.json()["detail"] == "TikTok Business token received but could not be stored"
    assert await _count(session, TikTokBusinessGrant) == 0 and no_backfill == []


async def test_callback_without_advertiser_ids_is_502(app, session, tenant, exchange, no_backfill):
    user, shop = tenant
    exchange.return_value = {"access_token": SECRET_TOKEN, "advertiser_ids": []}
    async with client_for(app) as client:
        response = await client.get(
            CALLBACK, params={"auth_code": "ac-1", "state": _state(user.id, shop.id)}
        )
    assert response.status_code == 502
    assert SECRET_TOKEN not in response.text
    assert await _count(session, TikTokBusinessGrant) == 0


async def test_an_expired_state_is_refused_before_the_exchange(
    app, session, tenant, exchange, no_backfill
):
    """A state older than its 600 s life is refused with 401 at the route, before the code
    exchange; nothing is stored."""
    user, shop = tenant
    issued = int(time.time()) - 601
    stale = mint_oauth_state(
        user.id, secret=APP_SECRET, flow=ADVERTISER_FLOW, business_id=shop.id, now=issued
    )
    async with client_for(app) as client:
        response = await client.get(CALLBACK, params={"auth_code": "ac-1", "state": stale})
    assert response.status_code == 401
    exchange.assert_not_called()
    assert await _count(session, TikTokBusinessGrant) == 0
    assert await _count(session, TikTokAdsLink) == 0


@pytest.mark.parametrize("state", ["tampered.state", "your_custom_params"])
async def test_tampered_state_401(app, session, exchange, no_backfill, state):
    async with client_for(app) as client:
        response = await client.get(CALLBACK, params={"auth_code": "ac-1", "state": state})
    assert response.status_code == 401
    exchange.assert_not_called()
    assert await _count(session, TikTokBusinessGrant) == 0


async def test_a_state_with_no_shop_is_401(app, tenant, exchange, no_backfill):
    user, _ = tenant
    async with client_for(app) as client:
        response = await client.get(
            CALLBACK, params={"auth_code": "ac-1", "state": _state(user.id, None)}
        )
    assert response.status_code == 401
    exchange.assert_not_called()


async def test_other_shop_state_refused(app, session, tenant, exchange, no_backfill):
    user, _ = tenant
    _, other_shop = await make_tenant(session)
    async with client_for(app) as client:
        response = await client.get(
            CALLBACK, params={"auth_code": "ac-1", "state": _state(user.id, other_shop.id)}
        )
    assert response.status_code == 401
    exchange.assert_not_called()
    assert await _count(session, TikTokBusinessGrant) == 0


async def test_a_read_only_shop_is_refused_before_the_exchange(
    app, tenant, exchange, no_backfill, monkeypatch
):
    user, shop = tenant

    async def _read_only(_session, _shop_id):
        return True

    monkeypatch.setattr("juli_backend.services.subscriptions.is_read_only", _read_only)
    async with client_for(app) as client:
        response = await client.get(
            CALLBACK, params={"auth_code": "ac-1", "state": _state(user.id, shop.id)}
        )
    assert response.status_code == 401
    exchange.assert_not_called()


async def test_token_not_in_logs(app, tenant, exchange, no_backfill, caplog):
    user, shop = tenant
    caplog.set_level(logging.DEBUG)
    async with client_for(app) as client:
        response = await client.get(
            CALLBACK,
            params={"auth_code": "SYNTH_auth_code_value", "state": _state(user.id, shop.id)},
        )
    assert response.status_code == 200
    assert SECRET_TOKEN not in response.text
    # Juli's own loggers (the test client's httpx line prints the URL it sent, not Juli)
    for record in (r for r in caplog.records if r.name.startswith("juli_backend")):
        rendered = f"{record.getMessage()} {record.__dict__}"
        assert SECRET_TOKEN not in rendered
        assert "SYNTH_auth_code_value" not in rendered


class FakeStoreClient:
    """Answers ``/gmv_max/store/list/`` (exclusive stores) per advertiser; synthetic ids."""

    def __init__(self, stores: dict[str, list[str]], fail: Exception | None = None) -> None:
        self.stores = stores
        self.fail = fail
        self.tokens: list[str] = []

    def gmv_max_store_ids(self, advertiser_id: str) -> list[str]:
        if self.fail is not None:
            raise self.fail
        return list(self.stores.get(advertiser_id, []))


@pytest.fixture
def store_client(monkeypatch):
    """The callback's Business API client, recorded; never a live call."""
    fake = FakeStoreClient(
        {"9000000000001": ["8000000000002", "8000000000001"], "9000000000002": ["8000000000009"]}
    )

    def _build(token: str) -> FakeStoreClient:
        fake.tokens.append(token)
        return fake

    monkeypatch.setattr(
        "juli_backend.api.routes.auth_tiktok_business_advertiser._ads_client", _build
    )
    return fake


async def test_the_link_records_the_store_that_maps_to_the_shop(
    app, session, tenant, exchange, no_backfill, store_client
):
    """Owner Q155: at link creation the store list is read and the store whose id is the
    shop's numeric TikTok shop id is kept on the link; an advertiser with none keeps NULL."""
    user, shop = tenant
    shop.tiktok_numeric_shop_id = "8000000000001"
    await session.commit()
    async with client_for(app) as client:
        response = await client.get(
            CALLBACK, params={"auth_code": "ac-1", "state": _state(user.id, shop.id)}
        )
    assert response.status_code == 200, response.text
    links = await session.execute(select(TikTokAdsLink).order_by(TikTokAdsLink.advertiser_id))
    assert [(link.advertiser_id, link.store_id) for link in links.scalars()] == [
        ("9000000000001", "8000000000001"),
        ("9000000000002", None),
    ]
    assert store_client.tokens == [SECRET_TOKEN]
    assert "8000000000002" not in response.text


async def test_a_shop_without_a_numeric_id_reads_no_store_list(
    app, session, tenant, exchange, no_backfill, store_client
):
    user, shop = tenant
    async with client_for(app) as client:
        response = await client.get(
            CALLBACK, params={"auth_code": "ac-1", "state": _state(user.id, shop.id)}
        )
    assert response.status_code == 200, response.text
    assert store_client.tokens == []
    links = (await session.execute(select(TikTokAdsLink))).scalars().all()
    assert [link.store_id for link in links] == [None, None]


async def test_a_store_list_failure_still_stores_the_grant(
    app, session, tenant, exchange, no_backfill, store_client
):
    user, shop = tenant
    shop.tiktok_numeric_shop_id = "8000000000001"
    await session.commit()
    store_client.fail = RuntimeError("network down")
    async with client_for(app) as client:
        response = await client.get(
            CALLBACK, params={"auth_code": "ac-1", "state": _state(user.id, shop.id)}
        )
    assert response.status_code == 200, response.text
    links = (await session.execute(select(TikTokAdsLink))).scalars().all()
    assert len(links) == 2 and all(link.store_id is None for link in links)


def test_refresh_beat_ignores_grants():
    """credential_refresh_beat refreshes ``tiktok_credentials`` through the Shop app endpoint;
    the advertiser grant (no refresh token) must never reach it, and the grant save path must
    never write that table."""
    beat = (SRC / "workers/tasks/credential_refresh_beat.py").read_text("utf-8")
    assert "tiktok_business_grants" not in beat and "TikTokBusinessGrant" not in beat
    store = (SRC / "services/tiktok/advertiser_oauth_store.py").read_text("utf-8")
    assert "TikTokCredential" not in store and "get_or_create" not in store
