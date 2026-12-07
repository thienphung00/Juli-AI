"""B5 (O1, O2): staff "Xem như shop" on a TikTok shop.

O1: the Ops analytics reads answer a TikTok shop with exactly the seller's payload for the same
shop and window (same service call), never the Shopee-only 409. What the seller is refused (the two
Excel exports) is refused the same way. A shop with no rows answers the seller's 409.
O2: no Ops write route accepts a TikTok shop through view-as.

Synthetic shop (the ``tiktok`` fixture of the W3 golden tests). No shop ids, no client figures.
"""

# ruff: noqa: F811  (the imported ``tiktok`` fixture is used as a test argument)
from __future__ import annotations

import json
import re
import uuid

import pytest

from juli_backend.api.app import create_app
from tests.support.api import authenticate, build_app, client_for
from tests.support.builders import make_shop, make_user
from tests.unit import test_w3_t2_routes_golden as golden
from tests.unit.test_ops_shopee_dashboards import _ops_client

#: pytest collects the golden module's TikTok shop fixture under this name
tiktok = golden.tiktok
ROUTES = golden.ROUTES

DEMO = "/v1/demo/shopee"
PARAMS = {"period": "7d"}


def _ops_path(shop_id: uuid.UUID, route: str) -> str:
    return f"/v1/ops/shops/{shop_id}/shopee/analytics/{route}"


async def _seller_body(session, tiktok, route: str) -> tuple[int, object]:
    app = build_app(session)
    authenticate(app, user=tiktok.user, shop=tiktok.shop)
    async with client_for(app) as client:
        response = await client.get(f"{DEMO}/{route}", params=PARAMS)
    app.dependency_overrides.clear()
    return response.status_code, response.json()


@pytest.mark.parametrize("route", ROUTES)
async def test_ops_view_as_answers_a_tiktok_shop_with_the_sellers_payload(
    session,
    monkeypatch,
    tiktok,
    route,
):
    seller_status, seller_body = await _seller_body(session, tiktok, route)
    assert seller_status == 200
    app = await _ops_client(session, monkeypatch, "viewer")
    async with client_for(app) as client:
        response = await client.get(_ops_path(tiktok.shop_id, route), params=PARAMS)
    app.dependency_overrides.clear()
    assert response.status_code == 200, (route, response.text[:300])
    assert response.json() == seller_body


async def test_ops_view_as_keeps_profit_margins_and_ads_unknown_like_the_seller(
    session,
    monkeypatch,
    tiktok,
):
    app = await _ops_client(session, monkeypatch, "viewer")
    async with client_for(app) as client:
        body = (await client.get(_ops_path(tiktok.shop_id, "overview"), params=PARAMS)).json()
    app.dependency_overrides.clear()
    assert body["platform"] == "tiktok"
    _, seller = await _seller_body(session, tiktok, "overview")
    assert body["profit"] == seller["profit"]
    assert json.dumps(body, sort_keys=True) == json.dumps(seller, sort_keys=True)


@pytest.mark.parametrize("name", ["tong-quan.xlsx", "ke-hoach.xlsx"])
async def test_the_exports_are_refused_for_a_tiktok_shop_like_the_seller_route(
    session,
    monkeypatch,
    tiktok,
    name,
):
    seller = build_app(session)
    authenticate(seller, user=tiktok.user, shop=tiktok.shop)
    async with client_for(seller) as client:
        mine = await client.get(f"{DEMO}/exports/{name}")
    seller.dependency_overrides.clear()
    app = await _ops_client(session, monkeypatch, "viewer")
    async with client_for(app) as client:
        ops = await client.get(f"/v1/ops/shops/{tiktok.shop_id}/shopee/exports/{name}")
    app.dependency_overrides.clear()
    assert mine.status_code == 409
    assert (ops.status_code, ops.json()) == (mine.status_code, mine.json())


async def test_a_tiktok_shop_without_rows_gets_the_sellers_409_in_ops(session, monkeypatch):
    shop = await make_shop(session, await make_user(session), platform="tiktok")
    await session.commit()
    app = await _ops_client(session, monkeypatch, "viewer")
    async with client_for(app) as client:
        response = await client.get(_ops_path(shop.id, "overview"))
    app.dependency_overrides.clear()
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "no_tiktok_data"


# -- O2: staff view-as never writes -------------------------------------------------------------
# View-as reaches the Ops routes under ``/view/`` and ``/shopee/`` (its fetch re-points seller GETs
# there and refuses every non-GET client-side). The Ops shop-management writes (settings, stock
# alert, simulation, ingest tokens, view-session) are staff tools, role-gated and audited, not part
# of view-as; they are outside this sweep.


def _ops_write_routes() -> list[tuple[str, str]]:
    found = []
    for path, item in create_app().openapi()["paths"].items():
        if "/ops/shops/{shop_id}" not in path or not ("/view/" in path or "/shopee/" in path):
            continue
        for method in item:
            if method.upper() in {"POST", "PUT", "PATCH", "DELETE"}:
                found.append((method.upper(), path))
    return found


def test_the_write_sweep_sees_the_ops_write_routes() -> None:
    assert len(_ops_write_routes()) > 15


# Write routes that legitimately answer something other than the Shopee-only gate's 409, each with
# its reason. Anything not listed must be exactly 409 ``not_a_shopee_shop``.
_WRITE_EXCEPTIONS: dict[tuple[str, str], int] = {}


async def test_no_ops_write_route_accepts_a_tiktok_shop(session, monkeypatch):
    shop = await make_shop(session, await make_user(session), platform="tiktok")
    shop_id = shop.id
    await session.commit()
    app = await _ops_client(session, monkeypatch, "admin")
    wrong: list[tuple[str, str, int, object]] = []
    checked = 0
    async with client_for(app) as client:
        for method, template in _ops_write_routes():
            path = template.replace("{shop_id}", str(shop_id))
            path = re.sub(r"\{[^}]+\}", lambda _m: str(uuid.uuid4()), path)
            response = await client.request(method, path, json={})
            checked += 1
            expected = _WRITE_EXCEPTIONS.get((method, template), 409)
            try:
                detail = response.json().get("detail")
            except ValueError:
                detail = None
            code = detail.get("code") if isinstance(detail, dict) else None
            if response.status_code != expected or (
                expected == 409 and code != "not_a_shopee_shop"
            ):
                wrong.append((method, template, response.status_code, detail))
    app.dependency_overrides.clear()
    assert checked > 15
    assert wrong == []


async def test_a_caller_without_a_staff_role_is_refused_on_the_tiktok_analytics_reads(
    session,
    monkeypatch,
    tiktok,
):
    from juli_backend.api.routes.ops import get_ops_user
    from juli_backend.core.security import get_current_user

    monkeypatch.setenv("OPS_CF_ACCESS_BYPASS", "1")
    monkeypatch.setenv("ENVIRONMENT", "development")
    stranger = await make_user(session, email=f"stranger-{uuid.uuid4().hex[:6]}@example.com")
    shop_id = tiktok.shop_id
    app = build_app(session)

    async def current():
        return stranger

    # Signed in (token gate passed) but with no staff row: the role gate is what refuses.
    app.dependency_overrides[get_current_user] = current
    app.dependency_overrides[get_ops_user] = current
    statuses = {}
    async with client_for(app) as client:
        for route in ROUTES:
            response = await client.get(_ops_path(shop_id, route), params=PARAMS)
            statuses[route] = response.status_code
    app.dependency_overrides.clear()
    assert statuses == dict.fromkeys(ROUTES, 403)
