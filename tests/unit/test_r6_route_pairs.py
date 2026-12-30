"""ETL-R6 route pairs (D458, D819): one handler per seller / Ops pair, mounted at both URLs.

The harness every merged pair goes through:

1. **one handler** -- each Ops URL of a pair runs the seller route's own function
   (``shop_scope.bind_ops`` wraps it; ``__wrapped__`` is the seller endpoint);
2. **parity** -- on the synthetic sample shop, the seller response and every Ops response are
   the same bytes (reads), or the same row as each caller wrote it (writes);
3. **each scope keeps its own check** -- a seller without the shop, a non-staff user, and a
   staff member under the route's Ops role are refused 403;
4. **no URL moved** -- the app's OpenAPI path + method list equals the tip's
   (``tests/fixtures/r6_routes/openapi_paths_tip.json``, taken from c03fbe886 before the change).

A later track adds its own ``test_r6_pairs_<track>.py`` with its rows, using the helpers in
``tests/support/route_pairs.py``. Synthetic data only.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from fastapi import APIRouter, Depends

from juli_backend.api.routes.ops import get_ops_user
from juli_backend.api.shop_scope import ShopScope, mount_ops, seller_or_ops
from juli_backend.models.models import User
from tests.support.api import authenticate, build_app, client_for
from tests.support.builders import make_tenant, make_user, make_workflow_run
from tests.support.route_pairs import (
    OPENAPI_TIP,
    as_seller,
    as_staff,
    endpoints,
    fill,
    openapi_paths,
    sample_shop,
    shared_app,
    staff_user,
)

#: (seller path, Ops paths) of every merged GET pair; ``{run_id}`` is filled per test.
READ_PAIRS: list[tuple[str, tuple[str, ...]]] = [
    ("/v1/demo/rules", ("/v1/ops/shops/{shop_id}/rules", "/v1/ops/shops/{shop_id}/view/rules")),
    ("/v1/demo/runs", ("/v1/ops/shops/{shop_id}/view/runs",)),
    ("/v1/demo/runs/{run_id}", ("/v1/ops/shops/{shop_id}/view/runs/{run_id}",)),
]
#: (method, seller path, Ops path) of every merged write pair.
WRITE_PAIRS: list[tuple[str, str, str]] = [
    ("PUT", "/v1/demo/rules/{rule_key}", "/v1/ops/shops/{shop_id}/rules/{rule_key}"),
    ("DELETE", "/v1/demo/rules/{rule_key}", "/v1/ops/shops/{shop_id}/rules/{rule_key}"),
]


@pytest.fixture(autouse=True)
def bypass_access(monkeypatch):
    monkeypatch.setenv("OPS_CF_ACCESS_BYPASS", "1")
    monkeypatch.setenv("ENVIRONMENT", "development")


# -- 1. one handler ---------------------------------------------------------------------------


def test_every_ops_url_of_a_pair_runs_the_seller_handler():
    routes = endpoints(shared_app())
    pairs = [("GET", s, o) for s, ops in READ_PAIRS for o in ops] + WRITE_PAIRS
    for method, seller, ops in pairs:
        seller_endpoint = routes[(method, seller)]
        ops_endpoint = routes[(method, ops)]
        assert ops_endpoint.__wrapped__ is seller_endpoint, (method, ops)
        # The Ops URL keeps its own route key (reviewer gate, operation id).
        assert ops_endpoint.__module__ == "juli_backend.api.routes.ops"


# -- 2. parity on the sample shop -------------------------------------------------------------


async def test_reads_are_byte_identical_for_the_seller_and_ops(engine, session):
    owner, shop = await sample_shop(engine, session)
    run_id = (await make_workflow_run(session, shop, status="completed")).id
    await session.commit()
    staff = await staff_user(session, "viewer")
    for seller_path, ops_paths in READ_PAIRS:
        async with as_seller(session, owner, shop) as client:
            seller = await client.get(fill(seller_path, run_id=run_id))
        assert seller.status_code == 200, (seller_path, seller.text)
        assert seller.json()["data"], seller_path  # a real payload, not an empty one
        for ops_path in ops_paths:
            async with as_staff(session, staff) as client:
                ops = await client.get(fill(ops_path, shop_id=shop.id, run_id=run_id))
            assert ops.status_code == 200, (ops_path, ops.text)
            assert ops.content == seller.content, ops_path


async def test_writes_store_the_same_row_and_only_staff_writes_are_audited(engine, session):
    from sqlalchemy import func, select

    from juli_backend.models.ops import OpsAuditLog

    owner, shop = await sample_shop(engine, session)
    staff = await staff_user(session, "operator")
    body = {"scope_ref": None, "value": 9, "set_by": "team"}

    async def audits() -> int:
        stmt = select(func.count()).select_from(OpsAuditLog)
        return int((await session.execute(stmt)).scalar_one())

    put = {m: (s, o) for m, s, o in WRITE_PAIRS}["PUT"]
    delete = {m: (s, o) for m, s, o in WRITE_PAIRS}["DELETE"]
    async with as_seller(session, owner, shop) as client:
        seller = await client.put(fill(put[0], rule_key="max_open_cards"), json=body)
    assert seller.status_code == 200, seller.text
    assert await audits() == 0
    async with as_staff(session, staff) as client:
        ops = await client.put(fill(put[1], shop_id=shop.id, rule_key="max_open_cards"), json=body)
    assert ops.status_code == 200, ops.text
    assert await audits() == 1

    def row(response, user: User) -> dict[str, Any]:
        data = dict(response.json()["data"])
        assert data.pop("set_by_user_id") == str(user.id)  # each caller is the writer
        data.pop("set_at")
        return data

    assert row(seller, owner) == row(ops, staff)
    assert seller.json().keys() == ops.json().keys()

    async with as_staff(session, staff) as client:
        ops = await client.delete(fill(delete[1], shop_id=shop.id, rule_key="max_open_cards"))
        assert ops.status_code == 204
        ops_missing = await client.delete(
            fill(delete[1], shop_id=shop.id, rule_key="max_open_cards")
        )
    assert await audits() == 2
    # The Ops 404 rolled the shared test session back: reload what the seller client uses.
    await session.refresh(shop)
    await session.refresh(owner)
    async with as_seller(session, owner, shop) as client:
        seller_missing = await client.delete(fill(delete[0], rule_key="max_open_cards"))
    assert (seller_missing.status_code, seller_missing.content) == (
        ops_missing.status_code,
        ops_missing.content,
    )
    assert seller_missing.status_code == 404


# -- 3. each scope keeps its own check --------------------------------------------------------


async def test_a_seller_without_the_shop_is_refused_on_every_pair(session):
    _, shop = await make_tenant(session)
    stranger, _ = await make_tenant(session)
    await session.commit()
    calls = [("GET", fill(s, run_id=uuid.uuid4())) for s, _ in READ_PAIRS] + [
        (m, fill(s, rule_key="max_open_cards")) for m, s, _ in WRITE_PAIRS
    ]
    async with as_seller(session, stranger) as client:
        for method, path in calls:
            body = {"value": 1, "set_by": "seller"} if method == "PUT" else None
            response = await client.request(
                method, path, json=body, headers={"X-Shop-Id": str(shop.id)}
            )
            assert response.status_code == 403, (method, path, response.text)


async def test_ops_refuses_non_staff_and_a_viewer_on_writes(session):
    _, shop = await make_tenant(session)
    outsider = await make_user(session, email="seller@example.com")
    viewer = await staff_user(session, "viewer")
    reads = [fill(o, shop_id=shop.id, run_id=uuid.uuid4()) for _, ops in READ_PAIRS for o in ops]
    writes = [(m, fill(o, shop_id=shop.id, rule_key="max_open_cards")) for m, _, o in WRITE_PAIRS]
    async with as_staff(session, outsider) as client:
        for path in reads:
            assert (await client.get(path)).status_code == 403, path
    async with as_staff(session, viewer) as client:
        for method, path in writes:
            body = {"value": 1, "set_by": "team"} if method == "PUT" else None
            response = await client.request(method, path, json=body)
            assert response.status_code == 403, (method, path, response.text)
            assert response.json()["detail"] == "Role too low"


async def test_a_capability_gate_refuses_each_scope_on_its_own_capability(session):
    """The gated form later families use: seller ``check_open``, Ops ``require_ops_capability``."""
    owner, shop = await make_tenant(session, platform="tiktok")
    staff = await staff_user(session, "viewer")
    spec = seller_or_ops("read_shop_totals", "read_orders", requires_data_on=("shopee",))
    seller_router, ops_router = APIRouter(prefix="/v1/demo"), APIRouter(prefix="/v1/ops")

    @seller_router.get("/probe")
    async def probe(scope: ShopScope = Depends(spec.seller)) -> dict[str, str]:
        shop_id, actor = scope
        return {"shop_id": str(shop_id), "kind": actor.kind}

    mount_ops(
        ops_router,
        "/shops/{shop_id}/probe",
        probe,
        methods=["GET"],
        name="ops_probe",
        module=__name__,
    )
    app = build_app(session)
    app.include_router(seller_router)
    app.include_router(ops_router)
    authenticate(app, user=owner, shop=shop)
    app.dependency_overrides[get_ops_user] = lambda: staff
    async with client_for(app) as client:
        seller = await client.get("/v1/demo/probe")
        ops = await client.get(f"/v1/ops/shops/{shop.id}/probe")
    assert seller.status_code == ops.status_code == 409
    assert seller.json() == ops.json()


# -- 4. no URL moved --------------------------------------------------------------------------


def test_the_openapi_path_and_method_list_is_the_tips():
    tip = json.loads(OPENAPI_TIP.read_text())
    assert len(tip) > 300
    assert openapi_paths(shared_app()) == tip
