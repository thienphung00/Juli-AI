"""batch-1201 PR 1 (owner decisions #177, #180, #181): the reviewer does what a seller does.

On Juli's writable sandbox pin and on the sample pin a reviewer reaches every seller route
except two named lists in ``api/reviewer.py``: ``CLOSED_ROUTES`` (#180) and ``HELD_ROUTES``
(refused until the owner decides, each with why). A seller route is a route that
authenticates a signed-in user (``get_current_user``); Juli Ops has its own authentication
and is refused whole. A new seller route fails here until it is on a list.

The masked pin keeps behaving as before (reads, the simulation, nothing else).
"""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from kombu import Producer
from sqlalchemy import select

from juli_backend.api import reviewer as reviewer_gate
from juli_backend.core.security import get_current_user
from juli_backend.integrations.tiktok import TikTokCapability
from juli_backend.integrations.tiktok.reviewer_scope import (
    reviewer_session,
    reviewer_session_active,
)
from juli_backend.models.models import ActionCard, ActionCardApproval, Product, WorkflowRun
from juli_backend.models.ops import OpsAuditLog
from juli_backend.repositories import TikTokCredentialRepo
from juli_backend.services.action_cards.refresh_cooldown import (
    InMemoryRefreshCooldownGate,
    set_refresh_cooldown_gate,
)
from juli_backend.services.execution.dispatch import set_task_dispatcher
from juli_backend.services.reviewer import sandbox as reviewer_sandbox
from juli_backend.services.reviewer.config import shop_alias_id
from juli_backend.workers.celery_app import celery_app
from juli_backend.workers.dispatch_binding import CeleryTaskDispatcher
from tests.support import reviewer as rv
from tests.support.api import build_app, client_for
from tests.support.builders import utc_now_naive
from tests.support.shopee_reco import seed_reco_shop
from tests.unit.test_reviewer_no_write import Tripwire, _endpoint, _routes, _snapshot, _uses
from tests.unit.test_reviewer_sample_shopee import _foreign_changes, _rows

# GAP-reviewer-routes-flake: these tests walk every served route in one test (12-24 s of calls plus
# 6 s of fixture setup on an idle machine). pytest.ini's 30 s covers setup and call together, so a
# loaded machine (a second pytest run, a long multi-file run) timed the two sample-pin walks out:
# a time budget failure, not shared state. The same file alone fails the same way under load.
pytestmark = pytest.mark.timeout(180)

_R = "juli_backend.api.routes."
MARK_HEADER = "juli_reviewer_session"


def _keys(*entries: str) -> set[tuple[str, str]]:
    """``"POST module:function"`` strings as gate keys."""
    out = set()
    for entry in entries:
        method, endpoint = entry.split(" ")
        out.add((method, _R + endpoint))
    return out


#: #180, the owner's closed list, route by route.
CLOSED = _keys(
    # connecting a TikTok or Shopee shop
    "GET auth_tiktok:tiktok_oauth_start",
    "GET auth_tiktok_business_account_holder:tiktok_business_account_holder_start",
    "GET auth_tiktok_business_advertiser:tiktok_business_advertiser_oauth_start",
    "POST shops:create_shopee_shop",
    # SAPI-C1: connecting / cancelling / disconnecting a Shopee Open Platform app
    "GET auth_shopee:shopee_oauth_start",
    "GET auth_shopee:shopee_cancel_start",
    "POST auth_shopee:shopee_disconnect",
    # account deletion, privacy and consent changes
    "PATCH me:patch_privacy",
    "POST me:post_consent",
    "POST me:request_deletion",
    "DELETE me:cancel_deletion",
    # business invites and members, accepting a shop invite
    "POST shop_invites:preview_shop_invite",
    "POST shop_invites:accept_shop_invite",
    "POST businesses:create_business_invite",
    "DELETE businesses:remove_business_member",
    # Connector pairing codes and tokens
    "POST ingest:create_pairing_code",
    "GET ingest:list_ingest_tokens",
    "POST ingest:revoke_inactive_ingest_tokens",
    "DELETE ingest:revoke_ingest_token",
    # owner #55 (batch-1201 s4): "Hoàn tác: điền lại", the Connector fill is off for reviewers
    "POST demo_shopee_recommendations:recommendation_revert_fill",
)
#: Refused until the owner decides (or until the owning module opens it). batch-1201 s4 (owner
#: #49 / #50): the data export and the board routes opened; the Connector re-check stays.
HELD = _keys(
    "GET me:get_privacy",
    "GET businesses:list_businesses",
    "GET debug_tiktok:verify_tiktok_connection",
    "GET ingest:get_shop_ingest_status",
    "POST demo_shopee_reco_execution:post_reconcile",
)
#: A6: disconnect, delete, member removal, token revoke.
DISCONNECT_AND_DELETE = _keys(
    "POST me:request_deletion",
    "DELETE businesses:remove_business_member",
    "DELETE ingest:revoke_ingest_token",
    "POST ingest:revoke_inactive_ingest_tokens",
)


@dataclass(frozen=True)
class Served:
    method: str
    path: str
    endpoint: str
    seller: bool

    @property
    def key(self) -> tuple[str, str]:
        return (self.method, self.endpoint)


def _served() -> list[Served]:
    from juli_backend.api.app import create_app

    out = []
    for route in _routes(create_app()):
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            out.append(
                Served(
                    method,
                    route.path,
                    _endpoint(route),
                    _uses(route.dependant, get_current_user),
                )
            )
    return out


def _is_ops(route: Served) -> bool:
    return route.endpoint.startswith(_R + "ops") or route.path.startswith("/v1/ops")


def _admitted() -> frozenset[tuple[str, str]]:
    return reviewer_gate.ALLOWED_ENDPOINTS | reviewer_gate.LIVE_PIN_ENDPOINTS


@pytest.fixture(autouse=True)
def no_network(monkeypatch) -> list[str]:
    """No request of any test here leaves the process (the attempt is recorded)."""
    import httpx
    import requests

    attempts: list[str] = []

    def _refuse(*args: Any, **kwargs: Any) -> Any:
        attempts.append("network")
        raise ConnectionError("no network in tests")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _refuse)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _refuse)
    monkeypatch.setattr(requests.Session, "send", _refuse)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", _refuse)
    return attempts


@pytest.fixture(autouse=True)
def uuid_params_on_sqlite():
    """The dashboard pages bind a UUID into raw SQL, which Postgres takes and SQLite does not."""
    sqlite3.register_adapter(uuid.UUID, lambda value: value.hex)
    yield
    sqlite3.adapters.pop((uuid.UUID, sqlite3.PrepareProtocol), None)


@pytest.fixture(autouse=True)
def postgres_only_pages(monkeypatch):
    rv.stub_postgres_only_pages(monkeypatch)


@pytest.fixture(autouse=True)
def reviewer_env(monkeypatch):
    monkeypatch.setenv("SUPABASE_JWT_SECRET", rv.JWT_SECRET)
    monkeypatch.setenv("REVIEWER_ACCOUNT_CACHE_SECONDS", "0")
    monkeypatch.setenv("TIKTOK_APP_KEY", "app-key")
    monkeypatch.setenv("TIKTOK_APP_SECRET", "app-secret")
    monkeypatch.setenv("CONNECTOR_FILL_LISTING", "1")
    monkeypatch.setenv("ENABLE_TIKTOK_DEBUG", "1")  # the debug route answers, so it is gated
    monkeypatch.delenv("REDIS_URL", raising=False)
    for name in ("REVIEWER_SHOP_ID", "REVIEWER_SHOP_IDS", "REVIEWER_SAMPLE_SHOP_IDS"):
        monkeypatch.delenv(name, raising=False)
    rv.reset_caches()
    reviewer_sandbox.forget_sync_slots()
    yield
    rv.reset_caches()
    reviewer_sandbox.forget_sync_slots()


@dataclass(frozen=True)
class World:
    masked_id: uuid.UUID
    sample_id: uuid.UUID
    sandbox_id: uuid.UUID
    sandbox_owner_id: uuid.UUID
    reviewer_id: uuid.UUID
    sample_card_id: uuid.UUID

    def shop_id(self, pin: str) -> uuid.UUID:
        return {
            "masked": self.masked_id,
            "sample": self.sample_id,
            "sandbox": self.sandbox_id,
        }[pin]

    def headers(self, pin: str) -> dict[str, str]:
        shop_id = self.shop_id(pin)
        shown = shop_alias_id(shop_id) if pin == "masked" else shop_id
        return {
            "Authorization": f"Bearer {rv.token(self.reviewer_id)}",
            "X-Shop-Id": str(shown),
        }


@pytest.fixture
async def world(session, monkeypatch) -> World:
    """A masked seller shop (first), the synthetic Shopee sample shop, the TikTok sandbox."""
    return await build_world(session, monkeypatch)


async def build_world(session, monkeypatch) -> World:
    """The ``world`` fixture's body: also used to build a second, independent world."""
    masked = await rv.seed_reference_shop(session)
    sample = await seed_reco_shop(session)
    sample.shop.shop_name = "Dữ liệu mẫu"
    sample.shop.kind = "sample"
    sample.shop.tiktok_shop_id = None
    sample.shop.tiktok_numeric_shop_id = None
    sample_product = Product(
        id=uuid.uuid4(),
        shop_id=sample.shop_id,
        tiktok_product_id="1740000000000000001",
        title="Sản phẩm mẫu",
        name="Sản phẩm mẫu",
        status="ACTIVATE",
        update_time=rv.naive_now(),
        revenue=1,
        units_sold=1,
    )
    session.add(sample_product)
    sample_card = ActionCard(
        id=uuid.uuid4(),
        shop_id=sample.shop_id,
        workflow_key="optimize_product_2",
        subject_type="product",
        subject_id=str(sample_product.id),
        priority=1,
        severity="medium",
        title="Thẻ mẫu",
        description="Thẻ mẫu",
        recommendation_payload=rv.card_payload(),
        status="active",
        surfaced_at=rv.naive_now(),
        computed_at=rv.naive_now(),
        revision=1,
    )
    session.add(sample_card)
    sandbox = await rv.seed_reference_shop(
        session,
        name="Juli Sandbox VN",
        tiktok_shop_id="7600000000000000001",
        title="Sandbox áo thun",
        product_id="1730000000000000001",
        seller_sku="SBX-01",
    )
    for shop, capability, merchant in (
        (sandbox.shop, TikTokCapability.SANDBOX_WRITE, "sandbox-merchant"),
        (masked.shop, TikTokCapability.PRODUCTION_READ, "prod-merchant"),
    ):
        await TikTokCredentialRepo(session).create(
            shop.id,
            f"{merchant}-token",
            f"{merchant}-refresh",
            utc_now_naive() + timedelta(days=30),
            merchant_authorization_id=merchant,
            capability=capability.value,
            shop_cipher=f"cipher-{merchant}",
            scopes="seller.product.basic",
        )
    ids = (masked.shop.id, sample.shop_id, sandbox.shop.id, sandbox.owner.id)
    card_id = sample_card.id
    await session.commit()
    monkeypatch.setenv("REVIEWER_SHOP_IDS", ",".join(str(i) for i in ids[:3]))
    monkeypatch.setenv("REVIEWER_SAMPLE_SHOP_IDS", str(ids[1]))
    rv.reset_caches()
    reviewer_id = await rv.make_reviewer(session)
    return World(*ids, reviewer_id, card_id)


@pytest.fixture
def published(monkeypatch) -> list[dict[str, Any]]:
    """Every Celery message actually published: its task name and headers. Nothing is sent."""
    sent: list[dict[str, Any]] = []

    def _publish(self: Any, body: Any, *args: Any, **kwargs: Any) -> None:
        sent.append(dict(kwargs.get("headers") or {}))

    monkeypatch.setattr(Producer, "publish", _publish)
    set_task_dispatcher(CeleryTaskDispatcher())
    set_refresh_cooldown_gate(InMemoryRefreshCooldownGate(cooldown_seconds=60))
    yield sent
    set_task_dispatcher(None)
    set_refresh_cooldown_gate(None)


@pytest.fixture
def tripwire(monkeypatch) -> Tripwire:
    """TikTok clients, the real network and a live model client."""
    import httpx
    import requests

    from juli_backend.api.routes import shopee_builder_common
    from juli_backend.integrations.tiktok import client as tiktok_client
    from juli_backend.integrations.tiktok import factories as tiktok_factories

    wire = Tripwire()
    monkeypatch.setattr(tiktok_client.TikTokClient, "__init__", wire.trip("TikTokClient()"))
    for name in ("ProductionReadClientFactory", "SandboxWriteClientFactory"):
        monkeypatch.setattr(getattr(tiktok_factories, name), "__init__", wire.trip(f"{name}()"))
    monkeypatch.setattr(
        httpx.AsyncHTTPTransport, "handle_async_request", wire.trip("httpx network request")
    )
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", wire.trip("httpx network request"))
    monkeypatch.setattr(requests.Session, "send", wire.trip("requests network request"))
    monkeypatch.setattr(shopee_builder_common, "get_client", wire.trip("LLM get_client()"))
    return wire


def _app(session) -> Any:
    from juli_backend.api.routes.agent_runs import get_run_events_session_factory

    app = build_app(session)
    app.dependency_overrides[get_run_events_session_factory] = lambda: None
    return app


def _fill(path: str, values: dict[str, str] | None = None) -> str:
    import re

    values = values or {}

    def _value(match: Any) -> str:
        name = match.group(1)
        if name in values:
            return values[name]
        return {
            "item_id": "1001",
            "tool_call_id": "call_1",
            "rule_key": "tone_of_voice",
            "number": "1",
            "workflow_key": "optimize_product_2",
            "code": "KH-0000-0000",
            "sku_key": "1001:11",
        }.get(name, str(uuid.uuid4()))

    return re.sub(r"\{([a-z_]+)(?::path)?\}", _value, path)


async def _audits(session, action: str) -> list[OpsAuditLog]:
    rows = await session.execute(select(OpsAuditLog).where(OpsAuditLog.action == action))
    return list(rows.scalars().all())


# -- A1 / A3: every seller route is classified ---------------------------------------------------


def test_every_seller_route_is_admitted_or_on_a_named_list():
    served = _served()
    seller = {r.key for r in served if r.seller and not _is_ops(r)}
    closed = set(reviewer_gate.CLOSED_ROUTES)
    held = set(reviewer_gate.HELD_ROUTES)
    admitted = set(_admitted())
    unclassified = seller - admitted - closed - held
    assert not unclassified, f"classify these routes in api/reviewer.py: {sorted(unclassified)}"
    # the three are disjoint, and name only real seller routes
    assert not admitted & closed and not admitted & held and not closed & held
    assert (admitted | closed | held) - seller == set()


def test_the_closed_and_held_lists_are_exactly_the_decided_ones():
    assert set(reviewer_gate.CLOSED_ROUTES) == CLOSED
    assert set(reviewer_gate.HELD_ROUTES) == HELD
    assert all(reviewer_gate.CLOSED_ROUTES.values()) and all(reviewer_gate.HELD_ROUTES.values())


def test_juli_ops_routes_never_take_a_reviewer_list():
    served = _served()
    ops = {r.key for r in served if _is_ops(r)}
    assert len(ops) > 100
    listed = _admitted() | set(reviewer_gate.CLOSED_ROUTES) | set(reviewer_gate.HELD_ROUTES)
    assert not ops & listed


def test_every_live_pin_route_enters_the_shop_so_the_pin_is_checked_twice():
    from juli_backend.api.app import create_app
    from juli_backend.api.dependencies import get_active_shop

    entering = set()
    for route in _routes(create_app()):
        if _uses(route.dependant, get_active_shop):
            entering |= {(m, _endpoint(route)) for m in route.methods}
    assert reviewer_gate.LIVE_PIN_ENDPOINTS - entering == set()
    assert not reviewer_gate.LIVE_PIN_ENDPOINTS & reviewer_gate.ALLOWED_ENDPOINTS


# -- A3 / A6: refused on all three pins ----------------------------------------------------------


@pytest.mark.parametrize("pin", ["masked", "sample", "sandbox"])
async def test_closed_and_held_routes_are_refused_on_every_pin(
    session, world, published, tripwire, pin
):
    refused = [r for r in _served() if r.key in CLOSED | HELD]
    assert {r.key for r in refused} == CLOSED | HELD
    before = await _snapshot(session, reviewer_id=world.reviewer_id)
    async with client_for(_app(session)) as client:
        for route in refused:
            response = await client.request(
                route.method,
                _fill(route.path),
                headers=world.headers(pin),
                json=None if route.method == "GET" else {},
            )
            assert response.status_code == 403, (pin, route.path, response.text)
            assert response.headers["x-juli-reviewer-denied"] == "read_only", (pin, route.path)
    assert await _snapshot(session, reviewer_id=world.reviewer_id) == before
    assert published == [] and not tripwire.hits
    audited = await _audits(session, "reviewer_write_refused") + await _audits(
        session, "reviewer_read_refused"
    )
    assert len(audited) == len(refused)


def test_disconnect_delete_member_removal_and_token_revoke_are_on_the_closed_list():
    assert DISCONNECT_AND_DELETE <= set(reviewer_gate.CLOSED_ROUTES)


@pytest.mark.parametrize("pin", ["masked", "sample", "sandbox"])
async def test_every_ops_route_is_refused_on_every_pin(session, world, published, tripwire, pin):
    ops = [r for r in _served() if _is_ops(r)]
    before = await _snapshot(session, reviewer_id=world.reviewer_id)
    async with client_for(_app(session)) as client:
        for route in ops:
            response = await client.request(
                route.method,
                _fill(route.path),
                headers=world.headers(pin),
                json=None if route.method == "GET" else {},
            )
            assert response.status_code in (401, 403), (pin, route.path, response.status_code)
    assert await _snapshot(session, reviewer_id=world.reviewer_id) == before
    assert published == [] and not tripwire.hits


# -- A8 (unchanged): the masked pin gets none of the live-pin routes ------------------------------


async def test_the_masked_pin_refuses_every_live_pin_route(session, world, published, tripwire):
    live = [r for r in _served() if r.key in reviewer_gate.LIVE_PIN_ENDPOINTS]
    assert len(live) == len(reviewer_gate.LIVE_PIN_ENDPOINTS)
    before = await _snapshot(session, reviewer_id=world.reviewer_id)
    async with client_for(_app(session)) as client:
        for route in live:
            response = await client.request(
                route.method,
                _fill(route.path),
                headers=world.headers("masked"),
                json=None if route.method == "GET" else {},
            )
            assert response.status_code == 403, (route.path, response.text)
            assert response.headers["x-juli-reviewer-denied"] == "read_only", route.path
    assert await _snapshot(session, reviewer_id=world.reviewer_id) == before
    assert published == [] and not tripwire.hits


# -- A1: the sandbox pin behaves as its seller ----------------------------------------------------

#: Admitted routes that are the reviewer's own, not a seller's.
_REVIEWER_OWN = (_R + "reviewer:",)


async def test_the_sandbox_pin_answers_every_seller_route_like_its_seller(
    session, world, published, monkeypatch
):
    """Same request, the shop's owner and the sandbox reviewer: the same status. Unknown ids
    and empty bodies, so neither changes what the other reads; a Shopee-only route is 409."""
    routes = [
        r
        for r in _served()
        if r.key in _admitted() and r.seller and not r.endpoint.startswith(_REVIEWER_OWN)
    ]
    assert len(routes) > 120
    owner = {
        "Authorization": f"Bearer {rv.token(world.sandbox_owner_id, platform=None)}",
        "X-Shop-Id": str(world.sandbox_id),
    }
    reviewer = world.headers("sandbox")
    differences: list[str] = []
    shopee_only = 0
    async with client_for(_app(session)) as client:
        for route in routes:
            path = _fill(route.path)
            kwargs: dict[str, Any] = {} if route.method == "GET" else {"json": {}}
            answers = []
            for headers in (owner, reviewer):
                set_refresh_cooldown_gate(InMemoryRefreshCooldownGate(cooldown_seconds=60))
                response = await client.request(route.method, path, headers=headers, **kwargs)
                answers.append(response)
            seller, mine = answers
            assert "x-juli-reviewer-denied" not in mine.headers, (route.path, mine.text)
            if seller.status_code != mine.status_code:
                differences.append(
                    f"{route.method} {route.path}: seller {seller.status_code} {seller.text[:120]}"
                    f" / reviewer {mine.status_code} {mine.text[:120]}"
                )
            if "not_a_shopee_shop" in mine.text:
                assert mine.status_code == 409, route.path
                shopee_only += 1
    assert not differences, "\n".join(differences)
    assert shopee_only >= 30


# -- A2: the sample pin writes Juli rows only -----------------------------------------------------


async def test_the_sample_pin_admits_every_seller_route_and_nothing_leaves_juli(
    session, world, published, tripwire
):
    """No gate refusal, no TikTok / network / model client, no Connector work, every worker
    message carries the reviewer mark, and only the sample shop's rows move."""
    from juli_backend.models.shopee_fill import ShopeeFillJob

    routes = [
        r
        for r in _served()
        if r.key in _admitted() and r.seller and not r.endpoint.startswith(_REVIEWER_OWN)
    ]
    sid = world.sample_id
    values = {"action_card_id": str(world.sample_card_id)}
    bodies: dict[str, Any] = {
        _R + "executions:enqueue_execution": {
            "approval_id": "approval-sample-1",
            "tool_name": "listing.optimize_product",
            "payload": {"product_id": "1730000000000000001"},
        },
        _R + "demo_stock_alert:set_tracking": {"tracked": False},
    }
    before = await _rows(session, reviewer_id=world.reviewer_id)
    answered: dict[str, int] = {}
    async with client_for(_app(session)) as client:
        for route in routes:
            kwargs: dict[str, Any] = {}
            if route.method != "GET":
                kwargs["json"] = bodies.get(route.endpoint, {})
            response = await client.request(
                route.method, _fill(route.path, values), headers=world.headers("sample"), **kwargs
            )
            if route.endpoint == _R + "demo_execution:approve_demo_decision":
                # owner #58 (batch-1201 s4): Duyệt on a sample agent card is refused by name
                assert response.headers["x-juli-reviewer-denied"] == "sample_agent_card"
                answered[route.endpoint.removeprefix(_R)] = response.status_code
                continue
            assert "x-juli-reviewer-denied" not in response.headers, (route.path, response.text)
            assert response.status_code != 500, (route.path, response.text)
            answered[route.endpoint.removeprefix(_R)] = response.status_code
    after = await _rows(session, reviewer_id=world.reviewer_id)
    # an approval row has no shop column: it belongs to the shop of its card
    approvals = (await session.execute(select(ActionCardApproval.action_card_id))).scalars().all()
    assert approvals == []  # owner #58: the sample agent card is never approved
    del before["action_card_approvals"], after["action_card_approvals"]
    assert _foreign_changes(before, after, sid) == []
    assert not tripwire.hits, tripwire.hits
    assert (await session.execute(select(ShopeeFillJob))).scalars().all() == []
    for table in ("shopee_connector_commands", "shopee_fill_jobs"):
        if table in after:
            assert set(after[table]) == set(before[table]), table
    # no route below the gate refuses the reviewer either (membership, sample-only blocks)
    assert [name for name, code in answered.items() if code == 403] == [
        "demo_execution:approve_demo_decision"
    ]
    for name in (
        "demo_shopee_analytics:shopee_kols_compare",
        "demo_shop_inputs:get_shop_inputs",
        "demo_planned_changes:get_overview",
        "demo_shopee_reco_plan:get_plan",
        "demo_stock_alert:stock_list",
    ):
        assert answered[name] == 200, (name, answered[name])
    # the queued work really was published, and every message says it is a reviewer's
    assert answered["executions:enqueue_execution"] == 202
    assert answered["action_cards:refresh_action_cards"] == 202
    assert answered["demo_stock_alert:set_tracking"] == 200
    assert len(published) >= 2
    assert [h for h in published if h.get(MARK_HEADER) is not True] == []
    assert await _audits(session, "reviewer_sandbox_approve") == []
    audited = {r.after["endpoint"].removeprefix(_R) for r in await _audits(
        session, "reviewer_sample_write"
    )}  # fmt: skip
    assert {
        "executions:enqueue_execution",
        "action_cards:refresh_action_cards",
        "demo_stock_alert:set_tracking",
    } <= audited
    assert "demo_execution:approve_demo_decision" not in audited


async def test_a_read_on_the_sample_pin_listed_as_a_read_writes_nothing(
    session, world, published, tripwire
):
    """Every GET not audited as a write leaves the database unchanged."""
    writes = reviewer_gate.LIVE_PIN_WRITE_ENDPOINTS
    reads = [
        r
        for r in _served()
        if r.key in reviewer_gate.LIVE_PIN_ENDPOINTS and r.method == "GET" and r.key not in writes
    ]
    before = await _snapshot(session, reviewer_id=world.reviewer_id)
    async with client_for(_app(session)) as client:
        for route in reads:
            await client.get(_fill(route.path), headers=world.headers("sample"))
            assert await _snapshot(session, reviewer_id=world.reviewer_id) == before, route.path
    assert published == [] and not tripwire.hits


async def test_the_sample_pin_reads_tiktok_ads_status_as_not_tiktok(
    session, world, published, tripwire
):
    """Owner Q154: the reviewer reads the TikTok ads status (a read, like
    ``/v1/shops/me/permissions``); the sample shop is a Shopee shop, so it answers not_tiktok
    (D399: nothing TikTok on a Shopee shop), with no token or advertiser id. The advertiser
    connect start stays closed."""
    before = await _snapshot(session, reviewer_id=world.reviewer_id)
    async with client_for(_app(session)) as client:
        response = await client.get("/v1/tiktok-ads/status", headers=world.headers("sample"))
        start = await client.get("/v1/auth/tiktok/business/start", headers=world.headers("sample"))
    assert response.status_code == 200, response.text
    assert "x-juli-reviewer-denied" not in response.headers
    assert response.json() == {
        "status": "not_tiktok",
        "advertiser_count": 0,
        "last_sync_day": None,
        "connected_at": None,
    }
    assert "token" not in response.text and "advertiser_id" not in response.text
    assert "x-juli-reviewer-denied" in start.headers
    assert await _snapshot(session, reviewer_id=world.reviewer_id) == before
    assert published == [] and not tripwire.hits


# -- A5: the worker path -------------------------------------------------------------------------


@pytest.mark.parametrize("marked", [True, False])
async def test_a_published_task_carries_the_reviewer_mark_only_for_a_reviewer(published, marked):
    if marked:
        with reviewer_session():
            celery_app.send_task("juli_backend.refresh_action_cards", args=["x"])
    else:
        celery_app.send_task("juli_backend.refresh_action_cards", args=["x"])
    [headers] = published
    assert (headers.get(MARK_HEADER) is True) is marked


@pytest.fixture
def probe_task():
    """A task that records whether it runs under the mark, and publishes a follow-up."""
    seen: list[bool] = []

    @celery_app.task(name="tests.reviewer_mark_probe")
    def probe() -> None:
        seen.append(reviewer_session_active())
        celery_app.send_task("juli_backend.refresh_action_cards", args=["x"])

    yield probe, seen
    celery_app.tasks.unregister("tests.reviewer_mark_probe")


def test_a_worker_runs_a_marked_task_under_the_mark_and_passes_it_on(probe_task, published):
    probe, seen = probe_task
    # a worker's request holds the message headers as its own fields
    probe.apply(headers={MARK_HEADER: True}, throw=True)
    assert seen == [True]
    assert [h.get(MARK_HEADER) for h in published] == [True]
    assert reviewer_session_active() is False  # the mark ends with the task
    probe.apply(throw=True)
    assert seen == [True, False]
    assert published[-1].get(MARK_HEADER) is None


def test_the_mark_is_read_from_a_workers_request_fields(published):
    """``task.request`` on a real worker: custom headers are top-level keys."""
    from celery.app.task import Context

    from juli_backend.services.reviewer import worker_mark

    worker_mark.enter_task_scope("task-1", Context({MARK_HEADER: True}))
    try:
        assert reviewer_session_active() is True
    finally:
        worker_mark.leave_task_scope("task-1")
    assert reviewer_session_active() is False


@pytest.mark.parametrize(
    ("pin", "allowed"), [("sandbox", True), ("sample", False), ("masked", False)]
)
async def test_a_reviewers_queued_execution_writes_only_to_the_sandbox_shop(
    session, world, monkeypatch, pin, allowed
):
    from juli_backend.integrations.tiktok import SandboxWriteClientFactory
    from juli_backend.models.models import ToolExecution
    from juli_backend.services.execution import listing_handlers
    from juli_backend.services.execution.outcome_port import set_workflow_outcome_recorder
    from juli_backend.services.execution.worker import run_approved_tool

    built: list[str] = []
    monkeypatch.setattr(
        SandboxWriteClientFactory,
        "create_resources",
        lambda self, config: built.append(config.merchant_auth_id) or object(),
    )
    monkeypatch.setattr(
        listing_handlers, "run_optimize_product_chain", lambda resources, payload: {"ok": True}
    )

    class _Recorder:
        async def record_workflow_outcome(self, *args: Any, **kwargs: Any) -> None:
            return None

    set_workflow_outcome_recorder(_Recorder())
    record = ToolExecution(
        id=uuid.uuid4(),
        shop_id=world.shop_id(pin),
        approval_id=f"approval-{pin}",
        tool_name="listing.optimize_product",
        payload_json="{}",
        status="queued",
    )
    session.add(record)
    await session.commit()
    record_id = record.id
    try:
        with reviewer_session():
            if allowed:
                await run_approved_tool(session, record_id)
            else:
                with pytest.raises(Exception, match="reviewer_session"):
                    await run_approved_tool(session, record_id)
    finally:
        set_workflow_outcome_recorder(None)
    session.expire_all()
    stored = await session.get(ToolExecution, record_id)
    if allowed:
        assert stored.status == "succeeded" and built == ["sandbox-merchant"]
    else:
        assert stored.status == "failed" and built == []
        assert "reviewer_session" in stored.error_message


@pytest.mark.parametrize(
    ("pin", "allowed"), [("sandbox", True), ("sample", False), ("masked", False)]
)
async def test_a_reviewers_agent_run_leg_is_built_only_for_the_sandbox_shop(
    session, world, monkeypatch, tripwire, pin, allowed
):
    """``run_agent_workflow`` / resume / "Đã áp dụng" / content resume all build their runner
    here: a reviewer's leg for any other shop stops before a client or a model exists."""
    from types import SimpleNamespace

    from juli_backend.services.execution.production_write_resolver import PreconditionFailure
    from juli_backend.workers.tasks import agent_workflow

    class _PastTheGuard(Exception):
        pass

    def _stop() -> None:
        raise _PastTheGuard

    monkeypatch.setattr(agent_workflow, "_default_tool_registry", _stop)
    run = SimpleNamespace(id=uuid.uuid4(), shop_id=world.shop_id(pin), state={})
    expected = _PastTheGuard if allowed else PreconditionFailure
    with reviewer_session(), pytest.raises(expected):
        await agent_workflow._construct_runner(session, None, run, None)
    # a seller's leg is not touched by the guard
    with pytest.raises(_PastTheGuard):
        await agent_workflow._construct_runner(session, None, run, None)
    assert not tripwire.hits


@pytest.mark.parametrize(("pin", "allowed"), [("sample", True), ("masked", False)])
async def test_the_approver_check_takes_the_sample_reviewer_and_never_the_masked_one(
    session, world, pin, allowed
):
    from juli_backend.services.agent import write_approval

    kwargs = {"shop_id": world.shop_id(pin), "user_id": world.reviewer_id}
    with reviewer_session():
        if allowed:
            assert await write_approval.approver_kind(session, **kwargs)
        else:
            with pytest.raises(write_approval.ApproverNotShopMember):
                await write_approval.approver_kind(session, **kwargs)
    with pytest.raises(write_approval.ApproverNotShopMember):
        await write_approval.approver_kind(session, **kwargs)  # not a reviewer request


# -- A4: one live AI draft per product per type (#181) --------------------------------------------

DEMO = "/v1/demo/shopee"
CONTENT = "/v1/demo/content-analysis"


class _Model:
    """A stand-in for the gated client: counts the paid calls."""

    model = "stub-model"

    def __init__(self) -> None:
        self.calls = 0


@pytest.fixture
def drafts(monkeypatch) -> _Model:
    """The cover / description drafters call the stub; ``fail`` makes the next call yield
    nothing."""
    from juli_backend.api.routes import shopee_builder_common as common
    from juli_backend.services.shopee_builder import drafts as drafting

    model = _Model()
    model.fail = False

    async def _client(_session: Any, _shop_id: Any) -> _Model:
        return model

    async def _draft(client: _Model, facts: Any, **_: Any) -> dict[str, Any]:
        client.calls += 1
        if model.fail:
            raise drafting.NoValidDraft([])
        return {"drafts": [{"text": "bản nháp"}]}

    monkeypatch.setattr(common, "get_client", _client)
    monkeypatch.setattr(drafting, "draft_overlays", _draft)
    monkeypatch.setattr(drafting, "draft_descriptions", _draft)
    return model


@pytest.mark.parametrize("kind", ["cover", "description"])
async def test_the_sample_shop_makes_one_live_draft_per_product_per_type(
    session, world, drafts, kind
):
    url = f"{DEMO}/builder/drafts/{kind}"
    headers = world.headers("sample")
    async with client_for(_app(session)) as client:
        first = await client.post(url, json={"item_id": "1001"}, headers=headers)
        again = await client.post(url, json={"item_id": "1001"}, headers=headers)
        assert drafts.calls == 1
        other_product = await client.post(url, json={"item_id": "1002"}, headers=headers)
        other_kind = "description" if kind == "cover" else "cover"
        other_type = await client.post(
            f"{DEMO}/builder/drafts/{other_kind}", json={"item_id": "1001"}, headers=headers
        )
    assert first.status_code == 200, first.text
    assert again.status_code == 403, again.text
    assert again.headers["x-juli-reviewer-denied"] == "sample_llm_quota"
    assert other_product.status_code == 200 and other_type.status_code == 200
    assert drafts.calls == 3
    refused = await _audits(session, "reviewer_write_refused")
    assert [r.after["reason"] for r in refused] == ["sample_llm_quota"]


async def test_a_draft_that_yields_nothing_is_not_counted(session, world, drafts):
    url = f"{DEMO}/builder/drafts/cover"
    headers = world.headers("sample")
    async with client_for(_app(session)) as client:
        drafts.fail = True
        failed = await client.post(url, json={"item_id": "1001"}, headers=headers)
        unknown = await client.post(url, json={"item_id": "9999"}, headers=headers)
        drafts.fail = False
        done = await client.post(url, json={"item_id": "1001"}, headers=headers)
        again = await client.post(url, json={"item_id": "1001"}, headers=headers)
    assert failed.status_code == 422, failed.text
    assert unknown.status_code == 404, unknown.text
    assert done.status_code == 200, done.text
    assert again.status_code == 403
    assert drafts.calls == 2


async def test_the_masked_pin_keeps_refusing_the_drafts(session, world, drafts):
    async with client_for(_app(session)) as client:
        for kind in ("title", "cover", "description"):
            refused = await client.post(
                f"{DEMO}/builder/drafts/{kind}",
                json={"item_id": "1001"},
                headers=world.headers("masked"),
            )
            assert refused.status_code == 403, refused.text
            assert refused.headers["x-juli-reviewer-denied"] == "read_only"
    assert drafts.calls == 0


@pytest.fixture
def analyses(monkeypatch, tmp_path) -> list[uuid.UUID]:
    """Content uploads are stored in a temporary directory; the paid analysis is only noted."""
    from juli_backend.api.routes import demo_content_analysis

    queued: list[uuid.UUID] = []
    monkeypatch.setenv("CONTENT_ANALYSIS_UPLOAD_DIR", str(tmp_path))
    monkeypatch.setenv("CONTENT_ANALYSIS_MAX_IN_FLIGHT", "20")
    monkeypatch.setattr(
        demo_content_analysis,
        "_enqueue",
        lambda analysis_id, shop_id: queued.append(analysis_id) or "task",
    )
    return queued


VIDEO = b"\x00\x00\x00\x18ftypmp42" + b"0" * 52


def _upload_body(product_id: str | None) -> dict[str, Any]:
    return {
        "kind": "video",
        "tiktok_product_id": product_id,
        "file_name": "video.mp4",
        "content_type": "video/mp4",
        "size_bytes": len(VIDEO),
    }


async def _open(client: Any, headers: dict[str, str], product_id: str | None) -> Any:
    return await client.post(CONTENT, json=_upload_body(product_id), headers=headers)


async def _send(client: Any, headers: dict[str, str], opened: Any) -> Any:
    upload = opened.json()["data"]["upload"]
    return await client.put(
        f"{upload['url']}?offset=0",
        content=VIDEO,
        headers={**headers, "X-Upload-Token": upload["token"]},
    )


SANDBOX_PRODUCT = "1730000000000000001"


async def test_the_sandbox_pin_analyses_one_upload_per_product(session, world, analyses):
    headers = world.headers("sandbox")
    async with client_for(_app(session)) as client:
        first = await _open(client, headers, SANDBOX_PRODUCT)
        assert first.status_code == 201, first.text
        second = await _open(client, headers, SANDBOX_PRODUCT)  # opened before the first ends
        assert second.status_code == 201, second.text
        assert (await _send(client, headers, first)).status_code == 200
        assert len(analyses) == 1
        late = await _send(client, headers, second)
        third = await _open(client, headers, SANDBOX_PRODUCT)
        for response in (late, third):
            assert response.status_code == 403, response.text
            assert response.headers["x-juli-reviewer-denied"] == "sandbox_llm_quota"
        assert len(analyses) == 1
        # ids that name no product of the shop share one analysis: inventing them buys nothing
        unlisted = await _open(client, headers, "invented-1")
        assert (await _send(client, headers, unlisted)).status_code == 200
        invented = await _open(client, headers, "invented-2")
        nameless = await _open(client, headers, None)
        assert invented.status_code == 403 and nameless.status_code == 403
    assert len(analyses) == 2


async def test_a_sellers_uploads_are_not_capped(session, world, analyses):
    headers = {
        "Authorization": f"Bearer {rv.token(world.sandbox_owner_id, platform=None)}",
        "X-Shop-Id": str(world.sandbox_id),
    }
    async with client_for(_app(session)) as client:
        for _ in range(2):
            opened = await _open(client, headers, SANDBOX_PRODUCT)
            assert opened.status_code == 201, opened.text
            assert (await _send(client, headers, opened)).status_code == 200
    assert len(analyses) == 2


@pytest.fixture
def resumed(monkeypatch) -> list[uuid.UUID]:
    """A content run waiting for the seller's choice; the worker leg is only noted."""
    from juli_backend.api.routes import demo_run_flows
    from juli_backend.services.content_cards import actions

    queued: list[uuid.UUID] = []
    monkeypatch.setattr(
        demo_run_flows,
        "_enqueue_resume_lever_flow",
        lambda run_id: queued.append(run_id) or "task",
    )
    monkeypatch.setattr(actions, "redraft", lambda run: 2)
    return queued


async def test_the_sandbox_pin_redrafts_once_per_product(session, world, resumed):
    product_id = (
        await session.execute(select(Product.id).where(Product.shop_id == world.sandbox_id))
    ).scalar_one()
    runs = [
        WorkflowRun(
            id=uuid.uuid4(),
            shop_id=world.sandbox_id,
            product_id=product_id,
            state={},
            status="waiting_approval",
            workflow_key=key,
            prompt_version="v1",
            prompt_sha256="0" * 64,
        )
        for key in ("content_video_1", "content_live_2")
    ]
    session.add_all(runs)
    await session.commit()
    run_ids = [run.id for run in runs]
    headers = world.headers("sandbox")
    async with client_for(_app(session)) as client:
        first = await client.post(f"/v1/demo/runs/{run_ids[0]}/content/redraft", headers=headers)
        again = await client.post(f"/v1/demo/runs/{run_ids[1]}/content/redraft", headers=headers)
    assert first.status_code == 202, first.text
    assert again.status_code == 403, again.text
    assert again.headers["x-juli-reviewer-denied"] == "sandbox_llm_quota"
    assert resumed == [run_ids[0]]
