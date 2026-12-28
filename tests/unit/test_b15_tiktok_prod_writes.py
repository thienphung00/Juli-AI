"""ETL-B15 (ADR-085 amendment 2026-12-24, D626): TikTok promotion, coupon, price and
variation production writes, behind the same gates as the listing edit.

What these prove, on the SQLite unit substrate:

- transport: every request family of amendment §1 is on the sandbox allowlist and on the
  production allowlist at its exact version; production stays a strict subset; the
  202607 republish, other versions, affiliate and the other coupon reads stay refused;
- per kind: refused by name without each ADR-085 precondition (authorization, RLS boot
  check, attestation) and with the kill switch on; the flag off is the sandbox; allowed with
  every gate; an audit row on both the allowed and the refused attempt;
- default-on per-shop enable (D626): a shop with no ``production_write_shops`` row is enabled
  for these kinds but, without an authorization row, nothing is written; an explicit off row
  sends the call to the sandbox; the listing edit keeps its opt-in row;
- every opening write has its closing write, each under its own authorization row, and a
  price revert restores the price recorded before the write;
- shop-level rows (coupon, shipping discount) carry no product and a target; a product-level
  kind with an empty product is refused, by the handler and by the table's CHECK;
- the coupon display types and activity types the amendment does not open are refused, and
  the strategies that stay recommend-only have no write kind.

Kind names are string literals here on purpose: the red-on-base run must fail on behaviour
(unknown tool, refused request), not only on an import.
No test reaches TikTok: the HTTP session behind the REAL guarded client is a fake.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.integrations.tiktok import (
    ClientFactoryConfig,
    ProductionReadClientFactory,
    ProductionWriteClientFactory,
    SandboxWriteClientFactory,
    TikTokCapability,
)
from juli_backend.integrations.tiktok.capabilities import (
    PRODUCTION_WRITE_ALLOWED_REQUESTS,
    SANDBOX_ALLOWED_REQUESTS,
    is_production_write_allowed,
    is_sandbox_write_allowed,
)
from juli_backend.models.models import (
    Product,
    ProductionWriteAudit,
    ProductionWriteAuthorization,
    ProductionWriteShop,
    Shop,
    TikTokCredential,
    ToolExecution,
    User,
    WorkflowRun,
)
from juli_backend.models.run_changes import RunWriteValue
from juli_backend.repositories.production_write import ProductionWriteAuthorizationsRepo
from juli_backend.services.execution import production_write as production_write_module
from juli_backend.services.execution import write_kinds as write_kinds_module
from juli_backend.services.execution.production_write_resolver import (
    PreconditionFailure,
    PreconditionName,
    record_rls_boot_check_passed,
)
from juli_backend.services.execution.runner import run_tool_async
from juli_backend.services.execution.worker import _tool_payload
from tests.support.fakes import FakeTikTokResponse, FakeTikTokTransport

PRODUCT = "3003"
SKU = "4004"
ACTIVITY_ID = "9001"
COUPON_ID = "8001"
SANDBOX = object()
SANDBOX_TOKEN = "sandbox-token"

CREATE_ACTIVITY = "promotion.create_activity"
UPDATE_ACTIVITY = "promotion.update_activity"
DELETE_ACTIVITY = "promotion.delete_activity"
CREATE_SHIPPING = "promotion.create_shipping_discount"
UPDATE_SHIPPING = "promotion.update_shipping_discount"
DEACTIVATE_SHIPPING = "promotion.deactivate_shipping_discount"
CREATE_COUPON = "promotion.create_coupon"
UPDATE_COUPON = "promotion.update_coupon"
DEACTIVATE_COUPON = "promotion.deactivate_coupon"
UPDATE_PRICE = "product.update_price"
SET_VARIATIONS = "product.set_variations"

SHOP_LEVEL = {
    CREATE_SHIPPING,
    UPDATE_SHIPPING,
    DEACTIVATE_SHIPPING,
    CREATE_COUPON,
    UPDATE_COUPON,
    DEACTIVATE_COUPON,
}
ALL_KINDS = [
    CREATE_ACTIVITY,
    UPDATE_ACTIVITY,
    DELETE_ACTIVITY,
    CREATE_SHIPPING,
    UPDATE_SHIPPING,
    DEACTIVATE_SHIPPING,
    CREATE_COUPON,
    UPDATE_COUPON,
    DEACTIVATE_COUPON,
    UPDATE_PRICE,
    SET_VARIATIONS,
]
#: The kinds that read the product before the resolver (F3); the others make no read.
READS_FIRST = {UPDATE_PRICE, SET_VARIATIONS}
PARTIAL_EDIT = f"/product/202509/products/{PRODUCT}/partial_edit"


def teardown_function():
    from juli_backend.services.execution import production_write_resolver

    production_write_resolver._RLS_BOOT_CHECK_PASSED = False


# --- transport ----------------------------------------------------------------------------

AMENDMENT_REQUESTS = [
    ("POST", "/promotion/202309/activities"),
    ("PUT", f"/promotion/202309/activities/{ACTIVITY_ID}"),
    ("PUT", f"/promotion/202309/activities/{ACTIVITY_ID}/products"),
    ("POST", f"/promotion/202309/activities/{ACTIVITY_ID}/deactivate"),
    ("POST", "/promotion/202611/coupons"),
    ("PUT", f"/promotion/202611/coupons/{COUPON_ID}"),
    ("POST", f"/promotion/202611/coupons/{COUPON_ID}/deactivate"),
    ("POST", f"/product/202309/products/{PRODUCT}/prices/update"),
    ("PUT", f"/product/202309/products/{PRODUCT}"),
]


@pytest.mark.parametrize(("method", "path"), AMENDMENT_REQUESTS)
def test_each_amendment_request_is_on_sandbox_and_production(method, path):
    assert is_sandbox_write_allowed(method, path) is True
    assert is_production_write_allowed(method, path) is True


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/promotion/202607/activities/1/republish"),
        ("POST", "/promotion/202607/activities"),  # only the 202309 activity version
        ("POST", "/promotion/202406/coupons"),  # only the 202611 coupon writes
        ("PUT", "/promotion/202406/coupons/1"),
        ("POST", "/promotion/202611/coupons/abc/deactivate"),
        ("POST", "/product/202405/products/1/prices/update"),
        ("POST", "/promotion/202309/activities/search"),  # a read, not a production write
        ("GET", "/promotion/202309/activities/1"),
        ("POST", "/affiliate_seller/202406/open_collaborations"),  # D513
        ("POST", "/product/202309/products"),  # product create stays closed
        ("POST", "/product/202309/products/1/inventory/update"),
        ("DELETE", "/promotion/202309/activities/1"),
    ],
)
def test_what_the_amendment_does_not_open_stays_refused_in_production(method, path):
    assert is_production_write_allowed(method, path) is False


def test_production_stays_a_strict_subset_and_its_size_is_pinned():
    production = {(m, p.pattern) for m, p in PRODUCTION_WRITE_ALLOWED_REQUESTS}
    sandbox = {(m, p.pattern) for m, p in SANDBOX_ALLOWED_REQUESTS}
    assert production < sandbox
    # 6 listing entries (P61-B, P101 W2a) + 8 from the amendment §1 table.
    assert len(PRODUCTION_WRITE_ALLOWED_REQUESTS) == 14
    assert len(production) == 14


# --- fixtures -------------------------------------------------------------------------------


class PromoTransport(FakeTikTokTransport):
    """The listing fake plus the promotion and price answers the B15 chains read."""

    def post(self, url, params=None, data=None, files=None, headers=None, timeout=None):
        path = self._record("POST", url, headers, data)
        body = json.loads(data or "{}")
        if path.endswith("/activities"):
            return FakeTikTokResponse({"activity_id": ACTIVITY_ID})
        if path.endswith("/coupons"):
            return FakeTikTokResponse({"coupon_id": COUPON_ID})
        if path.endswith("/prices/update"):
            product_id = path.split("/products/", 1)[1].split("/", 1)[0]
            listing = self.listings.setdefault(product_id, {"id": product_id, "skus": []})
            sent = {str(s["id"]): s["price"] for s in body.get("skus") or []}
            for sku in listing.get("skus") or []:
                if str(sku["id"]) in sent:
                    price = sent[str(sku["id"])]
                    sku["price"] = {"sale_price": price["amount"], "currency": price["currency"]}
            return FakeTikTokResponse({})
        return FakeTikTokResponse({})


@pytest_asyncio.fixture
async def shop(session: AsyncSession):
    user = User(id=uuid.uuid4(), phone=f"+8491{uuid.uuid4().int % 10**7:07d}")
    shop = Shop(id=uuid.uuid4(), user_id=user.id, shop_name="B15 test shop")
    session.add_all([user, shop])
    await session.flush()
    session.add(
        TikTokCredential(
            shop_id=shop.id,
            merchant_authorization_id="merchant-b15",
            capability=TikTokCapability.SELLER_CONNECT.value,
            shop_cipher="cipher-b15",
            access_token="token-b15",
            refresh_token="refresh-b15",
            token_expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(days=30),
        )
    )
    product = Product(
        id=uuid.uuid4(),
        shop_id=shop.id,
        tiktok_product_id=PRODUCT,
        name="B15 product",
        status="ACTIVE",
        update_time=datetime.now(UTC).replace(tzinfo=None),
    )
    session.add(product)
    await session.flush()
    return shop


async def _run(session, shop) -> WorkflowRun:
    product_id = (
        await session.execute(select(Product.id).where(Product.shop_id == shop.id))
    ).scalar_one()
    run = WorkflowRun(
        shop_id=shop.id,
        product_id=product_id,
        status="running",
        prompt_version="b15.v1",
        prompt_sha256="0" * 64,
        state={},
    )
    session.add(run)
    await session.flush()
    return run


def _target(kind: str, *, closing_target: str = ACTIVITY_ID) -> str | None:
    if kind in (CREATE_ACTIVITY, CREATE_SHIPPING, CREATE_COUPON):
        return "new"
    if kind in (UPDATE_COUPON, DEACTIVATE_COUPON):
        return COUPON_ID
    if kind in (UPDATE_ACTIVITY, DELETE_ACTIVITY, UPDATE_SHIPPING, DEACTIVATE_SHIPPING):
        return closing_target
    return None


async def _authorize(session, shop, kind, *, product: str | None = PRODUCT, target=...):
    row = ProductionWriteAuthorization(
        id=uuid.uuid4(),
        shop_id=shop.id,
        tiktok_product_id=None if kind in SHOP_LEVEL else product,
        platform_product_id=None if kind in SHOP_LEVEL else product,
        target_id=_target(kind) if target is ... else target,
        mutation_kind=kind,
        authorized_by="owner",
        expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=1),
    )
    session.add(row)
    await session.flush()
    return row


def _arm(
    monkeypatch, tmp_path, *, attest: bool = True, rls: bool = True, release_all: bool = True
) -> None:
    """Every gate on. ``release_all`` opens the not-yet-released kinds (product.set_variations)
    so the live mechanics stay tested; ``test_a_kind_not_released_*`` pins the shipped gate."""
    if release_all:
        monkeypatch.setattr(
            write_kinds_module, "KINDS_NOT_RELEASED_FOR_PRODUCTION", frozenset(), raising=False
        )
    monkeypatch.setenv("PRODUCTION_WRITE_ENABLED", "true")
    monkeypatch.setenv("PRODUCTION_WRITE_KILL_SWITCH", "false")
    sha = "b" * 40
    monkeypatch.setenv("RELEASE_SHA", sha)
    attestations = tmp_path / "attestations"
    attestations.mkdir(exist_ok=True)
    if attest:
        (attestations / f"{sha}.json").write_text(
            json.dumps({"release_sha": sha, "outcome": "pass", "performed_by": "test"})
        )
    monkeypatch.setenv("PRODUCTION_WRITE_ATTESTATION_DIR", str(attestations))
    if rls:
        record_rls_boot_check_passed()


@pytest.fixture
def sandbox(monkeypatch):
    monkeypatch.setenv("TIKTOK_APP_KEY", "app-key")
    monkeypatch.setenv("TIKTOK_APP_SECRET", "app-secret")
    loader = AsyncMock(return_value=SANDBOX)
    monkeypatch.setattr(
        "juli_backend.services.execution.sandbox_guard.load_sandbox_write_resources", loader
    )
    return loader


@pytest.fixture
def transport(monkeypatch):
    fake = PromoTransport(
        {
            PRODUCT: {
                "id": PRODUCT,
                "title": "Current title",
                "description": "Current description",
                "category_chains": [{"id": "77", "is_leaf": True}],
                "main_images": [{"uri": "img-1", "urls": ["https://x"]}],
                "skus": [
                    {
                        "id": SKU,
                        "price": {"sale_price": "120000", "currency": "VND"},
                        "sales_attributes": [{"name": "Combo", "value_name": "1"}],
                        "inventory": [{"warehouse_id": "w1", "quantity": 5}],
                    }
                ],
            }
        }
    )

    class _Factory(ProductionWriteClientFactory):
        def create(self, config):
            client = super().create(config)
            client._session = fake
            return client

    class _ReadFactory(ProductionReadClientFactory):
        def create(self, config):
            client = super().create(config)
            client._session = fake
            return client

    monkeypatch.setattr(production_write_module, "ProductionWriteClientFactory", _Factory)
    monkeypatch.setattr(
        production_write_module, "ProductionReadClientFactory", _ReadFactory, raising=False
    )
    monkeypatch.setenv("TIKTOK_APP_KEY", "app-key")
    monkeypatch.setenv("TIKTOK_APP_SECRET", "app-secret")
    return fake


def _payload(shop, kind, *, run=None, **extra) -> dict:
    payload: dict = {"_execution_shop_id": str(shop.id), "_execution_id": str(uuid.uuid4())}
    if run is not None:
        payload["_execution_workflow_run_id"] = str(run.id)
    if kind not in SHOP_LEVEL:
        payload["tiktok_product_id"] = PRODUCT
    product_line = [{"id": PRODUCT, "discount": "10", "skus": []}]
    body = {
        CREATE_ACTIVITY: {
            "activity": {"title": "Giảm giá", "activity_type": "DIRECT_DISCOUNT"},
            "products": product_line,
        },
        UPDATE_ACTIVITY: {"activity_id": ACTIVITY_ID, "products": product_line},
        DELETE_ACTIVITY: {"activity_id": ACTIVITY_ID},
        CREATE_SHIPPING: {"activity": {"title": "Freeship", "activity_type": "SHIPPING_DISCOUNT"}},
        UPDATE_SHIPPING: {"activity_id": ACTIVITY_ID, "activity": {"title": "Freeship 2"}},
        DEACTIVATE_SHIPPING: {"activity_id": ACTIVITY_ID},
        CREATE_COUPON: {
            "coupon": {
                "title": "Voucher",
                "display_type": "REGULAR",
                "threshold": {"type": "MIN_SPEND", "min_spend": {"amount": "100000"}},
            }
        },
        UPDATE_COUPON: {"coupon_id": COUPON_ID, "coupon": {"title": "Voucher nhỏ hơn"}},
        DEACTIVATE_COUPON: {"coupon_id": COUPON_ID},
        UPDATE_PRICE: {
            "price_update": {"skus": [{"id": SKU, "price": {"amount": "99000", "currency": "VND"}}]}
        },
        SET_VARIATIONS: {
            "product_edit": {
                "skus": [
                    {"id": SKU, "sales_attributes": [{"name": "Combo", "value_name": "1"}]},
                ],
            }
        },
    }[kind]
    return {**payload, **body, **extra}


async def _audits(session) -> list[ProductionWriteAudit]:
    return list((await session.execute(select(ProductionWriteAudit))).scalars().all())


async def _consumed(session, authorization) -> bool:
    await session.refresh(authorization)
    return authorization.consumed_at is not None


# --- the gates, per kind --------------------------------------------------------------------


@pytest.mark.parametrize("kind", ALL_KINDS)
async def test_flag_off_is_the_sandbox_and_spends_nothing(
    session, shop, sandbox, transport, monkeypatch, tmp_path, kind
):
    _arm(monkeypatch, tmp_path)
    monkeypatch.setenv("PRODUCTION_WRITE_ENABLED", "false")
    authorization = await _authorize(session, shop, kind)
    run = await _run(session, shop)
    with pytest.raises(AttributeError):  # the sandbox stand-in has no resources
        await run_tool_async(session, kind, _payload(shop, kind, run=run))
    sandbox.assert_awaited()
    assert not await _consumed(session, authorization)
    assert transport.calls == []
    assert await _audits(session) == []


@pytest.mark.parametrize("kind", ALL_KINDS)
@pytest.mark.parametrize(
    ("gate", "expected"),
    [
        ("authorization", PreconditionName.NO_MATCHING_AUTHORIZATION),
        ("rls", PreconditionName.RLS_BOOT_CHECK_FAILED),
        ("attestation", PreconditionName.NO_ATTESTATION_FOR_RELEASE_SHA),
        ("kill_switch", PreconditionName.PRODUCTION_WRITE_KILL_SWITCH_ACTIVE),
    ],
)
async def test_each_gate_refuses_by_name_and_is_audited(
    session, shop, sandbox, transport, monkeypatch, tmp_path, kind, gate, expected
):
    _arm(monkeypatch, tmp_path, attest=gate != "attestation", rls=gate != "rls")
    if gate == "kill_switch":
        monkeypatch.setenv("PRODUCTION_WRITE_KILL_SWITCH", "true")
    authorization = None if gate == "authorization" else await _authorize(session, shop, kind)
    run = await _run(session, shop)

    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, kind, _payload(shop, kind, run=run))

    assert refused.value.precondition is expected
    if authorization is not None:
        assert not await _consumed(session, authorization)
    (audit,) = await _audits(session)
    assert (audit.mutation_kind, audit.precondition_name) == (kind, expected.value)
    assert audit.authorization_id is None
    assert audit.tiktok_product_id == (None if kind in SHOP_LEVEL else PRODUCT)
    assert audit.target_id == _target(kind)
    # F10: only the price write reads before the resolver (and F8: not under the kill switch).
    reads_first = kind in READS_FIRST and gate != "kill_switch"
    assert (transport.writes() if reads_first else transport.calls) == []
    sandbox.assert_not_awaited()


@pytest.mark.parametrize("kind", ALL_KINDS)
async def test_default_on_without_an_authorization_writes_nothing(
    session, shop, sandbox, transport, monkeypatch, tmp_path, kind
):
    """D626: no production_write_shops row = enabled, and "on" alone writes nothing."""
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)
    assert (await session.execute(select(ProductionWriteShop))).scalars().all() == []

    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, kind, _payload(shop, kind, run=run))

    assert refused.value.precondition is PreconditionName.NO_MATCHING_AUTHORIZATION
    assert (transport.writes() if kind in READS_FIRST else transport.calls) == []  # F10
    sandbox.assert_not_awaited()
    (audit,) = await _audits(session)
    assert audit.precondition_name == PreconditionName.NO_MATCHING_AUTHORIZATION.value


@pytest.mark.parametrize("kind", ALL_KINDS)
async def test_an_explicit_off_row_sends_the_write_to_the_sandbox(
    session, shop, sandbox, transport, monkeypatch, tmp_path, kind
):
    _arm(monkeypatch, tmp_path)
    session.add(ProductionWriteShop(shop_id=shop.id, enabled_by="owner", enabled=False))
    await session.flush()
    authorization = await _authorize(session, shop, kind)
    run = await _run(session, shop)
    with pytest.raises(AttributeError):  # the sandbox stand-in has no resources
        await run_tool_async(session, kind, _payload(shop, kind, run=run))
    sandbox.assert_awaited()
    assert not await _consumed(session, authorization)
    assert transport.calls == []


async def test_the_listing_edit_keeps_its_opt_in_row(session, shop, sandbox, monkeypatch, tmp_path):
    """Default-on is for the B15 kinds: the listing edit (D71.2) still needs the shop's row."""
    from juli_backend.services.execution.production_write import (
        is_shop_production_write_enabled,
    )

    assert not await is_shop_production_write_enabled(session, shop.id)
    assert await is_shop_production_write_enabled(session, shop.id, mutation_kind=CREATE_COUPON)
    session.add(ProductionWriteShop(shop_id=shop.id, enabled_by="owner", enabled=False))
    await session.flush()
    assert not await is_shop_production_write_enabled(session, shop.id, mutation_kind=CREATE_COUPON)


@pytest.mark.parametrize("kind", ALL_KINDS)
async def test_every_gate_on_writes_live_once_and_audits_the_allowed_attempt(
    session, shop, sandbox, transport, monkeypatch, tmp_path, kind
):
    _arm(monkeypatch, tmp_path)
    authorization = await _authorize(session, shop, kind)
    run = await _run(session, shop)

    outcome = await run_tool_async(session, kind, _payload(shop, kind, run=run))

    assert outcome["write_mode"] == "live"
    assert outcome["authorization_id"] == str(authorization.id)
    assert await _consumed(session, authorization)
    assert transport.writes(), "a live write reached the (fake) shop"
    assert {call["access_token"] for call in transport.calls} == {"token-b15"}
    (audit,) = await _audits(session)
    assert (audit.authorization_id, audit.precondition_name) == (authorization.id, None)
    assert audit.target_id == _target(kind)
    sandbox.assert_not_awaited()

    # Single-use: the same call again has no authorization left.
    with pytest.raises(PreconditionFailure) as again:
        await run_tool_async(session, kind, _payload(shop, kind, run=run))
    assert again.value.precondition is PreconditionName.NO_MATCHING_AUTHORIZATION


async def test_a_target_authorization_does_not_open_another_target(
    session, shop, sandbox, transport, monkeypatch, tmp_path
):
    _arm(monkeypatch, tmp_path)
    other = await _authorize(session, shop, DEACTIVATE_COUPON, target="7777")
    run = await _run(session, shop)
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, DEACTIVATE_COUPON, _payload(shop, DEACTIVATE_COUPON, run=run))
    assert refused.value.precondition is PreconditionName.NO_MATCHING_AUTHORIZATION
    assert not await _consumed(session, other)


async def test_the_payload_cannot_choose_the_mutation_kind(
    session, shop, sandbox, transport, monkeypatch, tmp_path
):
    _arm(monkeypatch, tmp_path)
    other = await _authorize(session, shop, DEACTIVATE_COUPON)
    run = await _run(session, shop)
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(
            session,
            CREATE_COUPON,
            _payload(shop, CREATE_COUPON, run=run, mutation_kind=DEACTIVATE_COUPON),
        )
    assert refused.value.precondition is PreconditionName.NO_MATCHING_AUTHORIZATION
    assert not await _consumed(session, other)


# --- opening and closing writes -------------------------------------------------------------

OPEN_CLOSE = [
    (CREATE_ACTIVITY, DELETE_ACTIVITY, f"/promotion/202309/activities/{ACTIVITY_ID}/deactivate"),
    (
        CREATE_SHIPPING,
        DEACTIVATE_SHIPPING,
        f"/promotion/202309/activities/{ACTIVITY_ID}/deactivate",
    ),
    (CREATE_COUPON, DEACTIVATE_COUPON, f"/promotion/202611/coupons/{COUPON_ID}/deactivate"),
]


@pytest.mark.parametrize(("opening", "closing", "closing_path"), OPEN_CLOSE)
async def test_every_opening_write_has_its_closing_write_under_its_own_row(
    session, shop, sandbox, transport, monkeypatch, tmp_path, opening, closing, closing_path
):
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)
    await _authorize(session, shop, opening)
    opened = await run_tool_async(session, opening, _payload(shop, opening, run=run))
    assert opened["closing"]["tool_name"] == closing
    target = opened["closing"]["target_id"]
    assert target in (ACTIVITY_ID, COUPON_ID)

    # The opening row does not close it: the deactivate needs its own row.
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, closing, _payload(shop, closing, run=run))
    assert refused.value.precondition is PreconditionName.NO_MATCHING_AUTHORIZATION

    closing_row = await _authorize(session, shop, closing, target=target)
    closed = await run_tool_async(session, closing, _payload(shop, closing, run=run))
    assert closed["write_mode"] == "live"
    assert closed["authorization_id"] == str(closing_row.id)
    assert transport.writes()[-1]["path"] == closing_path


async def test_a_price_write_records_the_replaced_price_and_the_revert_restores_it(
    session, shop, sandbox, transport, monkeypatch, tmp_path
):
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)
    await _authorize(session, shop, UPDATE_PRICE)
    outcome = await run_tool_async(session, UPDATE_PRICE, _payload(shop, UPDATE_PRICE, run=run))
    assert outcome["write_mode"] == "live"
    (recorded,) = (await session.execute(select(RunWriteValue))).scalars().all()
    assert recorded.field == f"price:{SKU}"
    assert recorded.before_value == {"amount": "120000", "currency": "VND"}
    assert recorded.after_value == {"amount": "99000", "currency": "VND"}
    assert recorded.production_write_audit_id is not None
    sku = transport.listings[PRODUCT]["skus"][0]
    assert sku["price"]["sale_price"] == "99000"

    # The revert needs a new authorization row, and restores the RECORDED price.
    revert = _payload(shop, UPDATE_PRICE, run=run, revert_of_run_id=str(run.id))
    revert.pop("price_update")
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, UPDATE_PRICE, revert)
    assert refused.value.precondition is PreconditionName.NO_MATCHING_AUTHORIZATION
    await _authorize(session, shop, UPDATE_PRICE)
    reverted = await run_tool_async(session, UPDATE_PRICE, revert)
    assert reverted["write_mode"] == "live"
    assert transport.listings[PRODUCT]["skus"][0]["price"]["sale_price"] == "120000"
    (last,) = [c for c in transport.writes() if c["path"].endswith("/prices/update")][-1:]
    assert json.loads(last["body"])["skus"] == [
        {"id": SKU, "price": {"amount": "120000", "currency": "VND"}}
    ]


async def test_a_price_revert_never_restores_a_sandbox_write_onto_the_shop(
    session, shop, sandbox, transport, monkeypatch, tmp_path
):
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)
    session.add(
        RunWriteValue(
            shop_id=shop.id,
            workflow_run_id=run.id,
            tool_call_id="sandbox-call",
            tool_name=UPDATE_PRICE,
            tiktok_product_id=PRODUCT,
            field=f"price:{SKU}",
            before_value={"amount": "1", "currency": "VND"},
            after_value={"amount": "2", "currency": "VND"},
            after_source="intended",
        )
    )
    await session.flush()
    authorization = await _authorize(session, shop, UPDATE_PRICE)
    revert = _payload(shop, UPDATE_PRICE, run=run, revert_of_run_id=str(run.id))
    revert.pop("price_update")
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, UPDATE_PRICE, revert)
    assert refused.value.precondition is PreconditionName.REVERT_OF_SIMULATED_RUN
    assert not await _consumed(session, authorization)
    assert transport.calls == []


async def test_a_variation_set_records_the_skus_it_replaces(
    session, shop, sandbox, transport, monkeypatch, tmp_path
):
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)
    await _authorize(session, shop, SET_VARIATIONS)
    await run_tool_async(session, SET_VARIATIONS, _payload(shop, SET_VARIATIONS, run=run))
    (recorded,) = (await session.execute(select(RunWriteValue))).scalars().all()
    assert recorded.field == "skus"
    assert recorded.before_value[0]["id"] == SKU
    (edit,) = transport.writes()
    assert (edit["method"], edit["path"]) == ("POST", PARTIAL_EDIT)  # ruling A: Partial Edit


# --- shop-level rows and product-level refusals ---------------------------------------------


@pytest.mark.parametrize(
    "kind", [CREATE_ACTIVITY, UPDATE_ACTIVITY, DELETE_ACTIVITY, UPDATE_PRICE, SET_VARIATIONS]
)
async def test_a_product_level_kind_with_an_empty_product_is_refused(
    session, shop, sandbox, transport, monkeypatch, tmp_path, kind
):
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)
    payload = _payload(shop, kind, run=run)
    payload.pop("tiktok_product_id")
    payload.pop("products", None)
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, kind, payload)
    assert refused.value.precondition is PreconditionName.PRODUCT_LEVEL_WITHOUT_PRODUCT
    assert transport.calls == []
    # F4 (ADR-085 decision 7): the refused attempt is audited; the call named no product.
    (audit,) = await _audits(session)
    assert (audit.mutation_kind, audit.precondition_name) == (
        kind,
        PreconditionName.PRODUCT_LEVEL_WITHOUT_PRODUCT.value,
    )
    assert audit.authorization_id is None and audit.tiktok_product_id == ""


@pytest.mark.parametrize("kind", [CREATE_ACTIVITY, UPDATE_PRICE, SET_VARIATIONS, "x.listing"])
async def test_the_table_refuses_an_empty_product_for_a_product_level_kind(session, shop, kind):
    session.add(
        ProductionWriteAuthorization(
            shop_id=shop.id,
            tiktok_product_id=None,
            mutation_kind=kind,
            authorized_by="owner",
            expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=1),
        )
    )
    with pytest.raises(IntegrityError) as refused:
        await session.flush()
    assert "ck_production_write_authorizations_product_or_shop_level" in str(refused.value)


@pytest.mark.parametrize("kind", sorted(SHOP_LEVEL))
async def test_the_table_takes_an_empty_product_for_a_shop_level_kind(session, shop, kind):
    row = await _authorize(session, shop, kind)
    assert row.tiktok_product_id is None and row.target_id is not None


async def test_the_repo_issues_and_looks_up_a_shop_level_row_by_target(session, shop):
    from juli_backend.repositories.repos import ProductionWriteAuthorizationsRepo

    repo = ProductionWriteAuthorizationsRepo(session)
    expires = datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=1)
    row = await repo.issue(shop.id, None, CREATE_COUPON, "owner", expires, target_id="new")
    assert await repo.lookup(shop.id, None, CREATE_COUPON, target_id="new") == row
    assert await repo.lookup(shop.id, None, CREATE_COUPON, target_id="other") is None
    with pytest.raises(ValueError):
        await repo.issue(shop.id, None, UPDATE_PRICE, "owner", expires)


async def test_an_activity_on_another_product_is_refused(
    session, shop, sandbox, transport, monkeypatch, tmp_path
):
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)
    authorization = await _authorize(session, shop, CREATE_ACTIVITY)
    payload = _payload(shop, CREATE_ACTIVITY, run=run, products=[{"id": PRODUCT}, {"id": "5555"}])
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, CREATE_ACTIVITY, payload)
    assert refused.value.precondition is PreconditionName.MUTATION_SHAPE_NOT_OPENED
    assert not await _consumed(session, authorization)
    assert transport.calls == []


# --- what stays closed ------------------------------------------------------------------------


@pytest.mark.parametrize("display_type", ["REVIEW", "CREATOR_EXCLUSIVE", "LIVE", "PROMO_CODE"])
@pytest.mark.parametrize("kind", [CREATE_COUPON, UPDATE_COUPON])
async def test_the_unopened_coupon_display_types_are_refused(
    session, shop, sandbox, transport, monkeypatch, tmp_path, display_type, kind
):
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)
    authorization = await _authorize(session, shop, kind)
    payload = _payload(shop, kind, run=run)
    payload["coupon"] = {**payload["coupon"], "display_type": display_type}
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, kind, payload)
    assert refused.value.precondition is PreconditionName.MUTATION_SHAPE_NOT_OPENED
    assert not await _consumed(session, authorization)
    assert transport.calls == []


async def test_a_coupon_threshold_other_than_min_spend_is_refused(
    session, shop, sandbox, transport, monkeypatch, tmp_path
):
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)
    payload = _payload(shop, CREATE_COUPON, run=run)
    payload["coupon"] = {**payload["coupon"], "threshold": {"type": "MIN_QUANTITY"}}
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, CREATE_COUPON, payload)
    assert refused.value.precondition is PreconditionName.MUTATION_SHAPE_NOT_OPENED


@pytest.mark.parametrize(
    ("kind", "activity_type"),
    [
        (CREATE_ACTIVITY, "SHIPPING_DISCOUNT"),  # shop-level: its own kinds
        (CREATE_ACTIVITY, "GIFT_WITH_PURCHASE"),
        (CREATE_ACTIVITY, "ADD_ON_DEAL"),
        (CREATE_SHIPPING, "DIRECT_DISCOUNT"),
        (UPDATE_ACTIVITY, "SHIPPING_DISCOUNT"),
    ],
)
async def test_an_activity_type_outside_its_kind_is_refused(
    session, shop, sandbox, transport, monkeypatch, tmp_path, kind, activity_type
):
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)
    payload = _payload(shop, kind, run=run)
    payload["activity"] = {**(payload.get("activity") or {}), "activity_type": activity_type}
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, kind, payload)
    assert refused.value.precondition is PreconditionName.MUTATION_SHAPE_NOT_OPENED
    assert transport.calls == []


@pytest.mark.parametrize(
    "activity_type", ["DIRECT_DISCOUNT", "FIXED_PRICE", "FLASHSALE", "BUY_MORE_SAVE_MORE"]
)
async def test_the_four_product_activity_types_are_open(
    session, shop, sandbox, transport, monkeypatch, tmp_path, activity_type
):
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)
    await _authorize(session, shop, CREATE_ACTIVITY)
    payload = _payload(shop, CREATE_ACTIVITY, run=run)
    payload["activity"] = {**payload["activity"], "activity_type": activity_type}
    outcome = await run_tool_async(session, CREATE_ACTIVITY, payload)
    assert outcome["write_mode"] == "live"


# --- strategy -> kind ---------------------------------------------------------------------------


def test_every_w_star_strategy_maps_to_an_opened_kind_and_its_closing_write():
    from juli_backend.services.execution.runner import is_tool_registered
    from juli_backend.services.execution.tool_routing import (
        TIKTOK_RECOMMEND_ONLY_STRATEGIES,
        TIKTOK_STRATEGY_WRITES,
        resolve_tiktok_strategy_write,
    )

    expected = {
        "product_discount": (CREATE_ACTIVITY, DELETE_ACTIVITY),
        "discount_shrink": (UPDATE_ACTIVITY, None),
        "discount_end": (DELETE_ACTIVITY, None),
        "flash_sale": (CREATE_ACTIVITY, DELETE_ACTIVITY),
        "combo": (CREATE_ACTIVITY, DELETE_ACTIVITY),
        "combo_end": (DELETE_ACTIVITY, None),
        "shipping_discount": (CREATE_SHIPPING, DEACTIVATE_SHIPPING),
        "voucher": (CREATE_COUPON, DEACTIVATE_COUPON),
        "min_spend_voucher": (CREATE_COUPON, DEACTIVATE_COUPON),
        "follower_voucher": (CREATE_COUPON, DEACTIVATE_COUPON),
        "voucher_shrink": (UPDATE_COUPON, None),
        "voucher_end": (DEACTIVATE_COUPON, None),
        "price_down": (UPDATE_PRICE, UPDATE_PRICE),
        "price_up": (UPDATE_PRICE, UPDATE_PRICE),
        "variation_set": (SET_VARIATIONS, None),
    }
    assert {k: (v.tool_name, v.closing_tool_name) for k, v in TIKTOK_STRATEGY_WRITES.items()} == (
        expected
    )
    for strategy, write in TIKTOK_STRATEGY_WRITES.items():
        assert is_tool_registered(write.tool_name), strategy
        assert resolve_tiktok_strategy_write(strategy) is write
    for strategy in ("affiliate_commission", "gift", "add_on", "cover_image", "cover_video"):
        assert strategy in TIKTOK_RECOMMEND_ONLY_STRATEGIES
        assert resolve_tiktok_strategy_write(strategy) is None
    assert "description" in TIKTOK_RECOMMEND_ONLY_STRATEGIES


# --- verify fixes F1-F4 (security verify 2026-12-28) --------------------------------------------


async def test_f1_an_update_with_two_activity_bodies_is_refused_and_audited(
    session, shop, sandbox, transport, monkeypatch, tmp_path
):
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)
    authorization = await _authorize(session, shop, UPDATE_ACTIVITY)
    payload = _payload(
        shop,
        UPDATE_ACTIVITY,
        run=run,
        activity_body={"activity_type": "DIRECT_DISCOUNT"},
        update_body={"activity_type": "SHIPPING_DISCOUNT"},
    )
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, UPDATE_ACTIVITY, payload)
    assert refused.value.precondition is PreconditionName.MUTATION_SHAPE_NOT_OPENED
    assert not await _consumed(session, authorization)
    assert transport.calls == []
    (audit,) = await _audits(session)
    assert audit.precondition_name == PreconditionName.MUTATION_SHAPE_NOT_OPENED.value


@pytest.mark.parametrize("key", ["activity", "activity_body", "update_body"])
async def test_f1_the_update_sends_exactly_the_body_it_checked(
    session, shop, sandbox, transport, monkeypatch, tmp_path, key
):
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)
    await _authorize(session, shop, UPDATE_ACTIVITY)
    body = {"title": "Giảm sâu hơn", "activity_type": "FIXED_PRICE"}
    payload = _payload(shop, UPDATE_ACTIVITY, run=run, **{key: body})
    payload.pop("products")
    await run_tool_async(session, UPDATE_ACTIVITY, payload)
    (put,) = transport.writes()
    assert put["path"] == f"/promotion/202309/activities/{ACTIVITY_ID}"
    assert json.loads(put["body"]) == body


@pytest.mark.parametrize(
    "field",
    ["title", "description", "main_images", "video", "category_id", "brand_id", "certifications"],
)
async def test_f2_a_variation_set_refuses_every_field_outside_the_skus(
    session, shop, sandbox, transport, monkeypatch, tmp_path, field
):
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)
    authorization = await _authorize(session, shop, SET_VARIATIONS)
    payload = _payload(shop, SET_VARIATIONS, run=run)
    payload["product_edit"] = {**payload["product_edit"], field: "changed"}
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, SET_VARIATIONS, payload)
    assert refused.value.precondition is PreconditionName.MUTATION_SHAPE_NOT_OPENED
    assert not await _consumed(session, authorization)
    assert transport.calls == []


@pytest.mark.parametrize(
    "skus",
    [
        # an existing SKU's price changes: price writes go through product.update_price
        [{"id": SKU, "price": {"amount": "1000", "currency": "VND"}}],
        # a SKU key outside the variation fields
        [{"id": SKU, "external_sku_id": "x"}],
    ],
)
async def test_f2_a_variation_set_never_changes_a_price_or_another_sku_field(
    session, shop, sandbox, transport, monkeypatch, tmp_path, skus
):
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)
    authorization = await _authorize(session, shop, SET_VARIATIONS)
    payload = _payload(shop, SET_VARIATIONS, run=run)
    payload["product_edit"] = {"skus": skus}
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, SET_VARIATIONS, payload)
    assert refused.value.precondition is PreconditionName.MUTATION_SHAPE_NOT_OPENED
    assert not await _consumed(session, authorization)
    assert transport.writes() == []
    (audit,) = await _audits(session)
    assert audit.precondition_name == PreconditionName.MUTATION_SHAPE_NOT_OPENED.value


async def test_f2_the_partial_edit_carries_only_skus_each_existing_one_copied_in_full(
    session, shop, sandbox, transport, monkeypatch, tmp_path
):
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)
    await _authorize(session, shop, SET_VARIATIONS)
    payload = _payload(shop, SET_VARIATIONS, run=run)
    payload["product_edit"]["skus"][0]["sales_attributes"] = [{"name": "Combo", "value_name": "1x"}]
    await run_tool_async(session, SET_VARIATIONS, payload)
    (edit,) = transport.writes()
    assert (edit["method"], edit["path"]) == ("POST", PARTIAL_EDIT)
    body = json.loads(edit["body"])
    assert set(body) == {"skus"}  # an omitted top-level property stays unchanged
    (existing,) = body["skus"]
    assert existing == {
        "id": SKU,
        "price": {"amount": "120000", "currency": "VND"},  # unchanged
        "sales_attributes": [{"name": "Combo", "value_name": "1x"}],  # the one change
        "inventory": [{"warehouse_id": "w1", "quantity": 5}],
    }


async def test_f2_read_only_sku_fields_are_not_sent_and_any_other_unknown_field_refuses(
    session, shop, sandbox, transport, monkeypatch, tmp_path
):
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)
    await _authorize(session, shop, SET_VARIATIONS)
    current = transport.listings[PRODUCT]["skus"][0]
    current["status_info"] = {"status": "NORMAL"}  # read-only per the OAS: not a write field
    current["seller_sku"] = "SKU-A"  # a write field: carried as read
    await run_tool_async(session, SET_VARIATIONS, _payload(shop, SET_VARIATIONS, run=run))
    existing = json.loads(transport.writes()[0]["body"])["skus"][0]
    assert "status_info" not in existing
    assert existing["seller_sku"] == "SKU-A"

    current["warranty_period"] = "12m"  # a field the builder does not carry: refuse, not drop
    authorization = await _authorize(session, shop, SET_VARIATIONS)
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, SET_VARIATIONS, _payload(shop, SET_VARIATIONS, run=run))
    assert refused.value.precondition is PreconditionName.VARIATION_FIELD_NOT_CARRIED
    assert "warranty_period" in str(refused.value)
    assert not await _consumed(session, authorization)
    assert len(transport.writes()) == 1


@pytest.mark.parametrize("case", ["absent_sku", "no_price", "read_fails"])
async def test_f3_an_unreadable_before_price_refuses_before_the_authorization_is_spent(
    session, shop, sandbox, transport, monkeypatch, tmp_path, case
):
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)
    authorization = await _authorize(session, shop, UPDATE_PRICE)
    if case == "absent_sku":
        transport.listings[PRODUCT]["skus"] = []
    elif case == "no_price":
        transport.listings[PRODUCT]["skus"][0]["price"] = {}
    else:

        def boom(*args, **kwargs):
            raise ConnectionError("read failed")

        monkeypatch.setattr(transport, "get", boom)
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, UPDATE_PRICE, _payload(shop, UPDATE_PRICE, run=run))
    assert refused.value.precondition is PreconditionName.BEFORE_VALUE_UNREADABLE
    assert not await _consumed(session, authorization)
    assert transport.writes() == []
    assert (await session.execute(select(RunWriteValue))).scalars().all() == []
    (audit,) = await _audits(session)
    assert audit.precondition_name == PreconditionName.BEFORE_VALUE_UNREADABLE.value


async def test_f3_the_before_price_is_read_before_the_authorization_is_consumed(
    session, shop, sandbox, transport, monkeypatch, tmp_path
):
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)
    authorization = await _authorize(session, shop, UPDATE_PRICE)
    seen: list[bool] = []
    real_get = transport.get

    def spying_get(*args, **kwargs):
        seen.append(authorization.consumed_at is None)
        return real_get(*args, **kwargs)

    monkeypatch.setattr(transport, "get", spying_get)
    outcome = await run_tool_async(session, UPDATE_PRICE, _payload(shop, UPDATE_PRICE, run=run))
    assert outcome["write_mode"] == "live"
    assert seen == [True]  # one read, while the row was still unspent


async def test_f3_a_revert_never_skips_a_sku_without_a_recorded_price(
    session, shop, sandbox, transport, monkeypatch, tmp_path
):
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)
    authorization = await _authorize(session, shop, UPDATE_PRICE)
    audit_row = ProductionWriteAudit(
        run_id=run.id,
        shop_id=shop.id,
        tiktok_product_id=PRODUCT,
        mutation_kind=UPDATE_PRICE,
        release_sha="b" * 40,
    )
    session.add(audit_row)
    await session.flush()
    session.add(
        RunWriteValue(
            shop_id=shop.id,
            workflow_run_id=run.id,
            tool_call_id="old-call",
            tool_name=UPDATE_PRICE,
            tiktok_product_id=PRODUCT,
            field=f"price:{SKU}",
            before_value=None,
            after_value={"amount": "2", "currency": "VND"},
            after_source="intended",
            production_write_audit_id=audit_row.id,
        )
    )
    await session.flush()
    revert = _payload(shop, UPDATE_PRICE, run=run, revert_of_run_id=str(run.id))
    revert.pop("price_update")
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, UPDATE_PRICE, revert)
    assert refused.value.precondition is PreconditionName.BEFORE_VALUE_UNREADABLE
    assert not await _consumed(session, authorization)
    assert transport.calls == []


async def test_f4_a_shape_refusal_on_a_live_shop_is_audited(
    session, shop, sandbox, transport, monkeypatch, tmp_path
):
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)
    payload = _payload(shop, CREATE_COUPON, run=run)
    payload["coupon"] = {**payload["coupon"], "display_type": "LIVE"}
    with pytest.raises(PreconditionFailure):
        await run_tool_async(session, CREATE_COUPON, payload)
    (audit,) = await _audits(session)
    assert (audit.mutation_kind, audit.precondition_name, audit.target_id) == (
        CREATE_COUPON,
        PreconditionName.MUTATION_SHAPE_NOT_OPENED.value,
        "new",
    )
    assert audit.authorization_id is None and audit.tiktok_product_id is None


# --- re-verify fixes (F6-F10, products lines) and rulings A, B ---------------------------------


async def test_f7_a_run_less_execution_cannot_borrow_a_run_from_its_payload(
    session, shop, sandbox, transport, monkeypatch, tmp_path
):
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)  # an existing run the payload names
    authorization = await _authorize(session, shop, UPDATE_PRICE)
    record = ToolExecution(
        id=uuid.uuid4(),
        shop_id=shop.id,
        approval_id="a",
        tool_name=UPDATE_PRICE,
        status="queued",
        workflow_run_id=None,
    )
    enriched = _tool_payload(record, _payload(shop, UPDATE_PRICE, run=run))
    assert "_execution_workflow_run_id" not in enriched
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, UPDATE_PRICE, enriched)
    assert refused.value.precondition is PreconditionName.NO_WORKFLOW_RUN
    assert not await _consumed(session, authorization)
    assert transport.calls == []
    assert await _audits(session) == []  # nothing linked to the named run
    assert (await session.execute(select(RunWriteValue))).scalars().all() == []


@pytest.mark.parametrize("kind", [UPDATE_PRICE, SET_VARIATIONS])
async def test_f6_a_row_with_a_target_is_not_spent_by_a_call_without_one(
    session, shop, sandbox, transport, monkeypatch, tmp_path, kind
):
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)
    targeted = await _authorize(session, shop, kind, target="7777")
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, kind, _payload(shop, kind, run=run))
    assert refused.value.precondition is PreconditionName.NO_MATCHING_AUTHORIZATION
    assert not await _consumed(session, targeted)
    assert transport.writes() == []


@pytest.mark.parametrize("target", ["12\n", "\u0661\u0662", "12a", " 12", ""])
async def test_f6_issue_accepts_only_digit_or_new_targets(session, shop, target):
    repo = ProductionWriteAuthorizationsRepo(session)
    expires = datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=1)
    with pytest.raises(ValueError, match="target"):
        await repo.issue(shop.id, None, CREATE_COUPON, "owner", expires, target_id=target)
    for good in ("new", "123"):
        row = await repo.issue(shop.id, None, CREATE_COUPON, "owner", expires, target_id=good)
        assert row.target_id == good


def _bad_activity(payload, bad):
    payload["activity_id"] = bad


def _bad_coupon(payload, bad):
    payload["coupon_id"] = bad


def _bad_product(payload, bad):
    payload["tiktok_product_id"] = bad


def _bad_price_sku(payload, bad):
    payload["price_update"]["skus"][0]["id"] = bad


def _bad_variation_sku(payload, bad):
    payload["product_edit"]["skus"][0]["id"] = bad


def _bad_line(payload, bad):
    payload["products"][0]["id"] = bad


@pytest.mark.parametrize("bad", ["9001\n", "\u0669\u0660\u0660\u0661"])
@pytest.mark.parametrize(
    ("kind", "spoil"),
    [
        (UPDATE_ACTIVITY, _bad_activity),
        (DEACTIVATE_SHIPPING, _bad_activity),
        (DEACTIVATE_COUPON, _bad_coupon),
        (UPDATE_PRICE, _bad_product),
        (UPDATE_PRICE, _bad_price_sku),
        (SET_VARIATIONS, _bad_variation_sku),
        (CREATE_ACTIVITY, _bad_line),
    ],
)
async def test_f6_a_non_ascii_digit_id_is_refused_before_any_call(
    session, shop, sandbox, transport, monkeypatch, tmp_path, kind, spoil, bad
):
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)
    authorization = await _authorize(session, shop, kind)
    payload = _payload(shop, kind, run=run)
    spoil(payload, bad)
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, kind, payload)
    assert refused.value.precondition is PreconditionName.MUTATION_SHAPE_NOT_OPENED
    assert not await _consumed(session, authorization)
    assert transport.calls == []


@pytest.mark.parametrize("line", [{"product_id": PRODUCT}, PRODUCT, {"id": None}])
async def test_an_activity_product_line_without_an_id_is_refused(
    session, shop, sandbox, transport, monkeypatch, tmp_path, line
):
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)
    authorization = await _authorize(session, shop, CREATE_ACTIVITY)
    payload = _payload(shop, CREATE_ACTIVITY, run=run)
    payload["products"] = [payload["products"][0], line]
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, CREATE_ACTIVITY, payload)
    assert refused.value.precondition is PreconditionName.MUTATION_SHAPE_NOT_OPENED
    assert not await _consumed(session, authorization)
    assert transport.calls == []


async def test_f8_the_kill_switch_stops_the_before_read_too(
    session, shop, sandbox, transport, monkeypatch, tmp_path
):
    _arm(monkeypatch, tmp_path)
    monkeypatch.setenv("PRODUCTION_WRITE_KILL_SWITCH", "true")
    run = await _run(session, shop)
    authorization = await _authorize(session, shop, UPDATE_PRICE)
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, UPDATE_PRICE, _payload(shop, UPDATE_PRICE, run=run))
    assert refused.value.precondition is PreconditionName.PRODUCTION_WRITE_KILL_SWITCH_ACTIVE
    assert transport.calls == []  # the seller's shop is not contacted at all
    assert not await _consumed(session, authorization)
    (audit,) = await _audits(session)
    assert audit.precondition_name == PreconditionName.PRODUCTION_WRITE_KILL_SWITCH_ACTIVE.value


def _sandbox_resources(transport):
    class _Factory(SandboxWriteClientFactory):
        def create(self, config):
            client = super().create(config)
            client._session = transport
            return client

    return _Factory().create_resources(
        ClientFactoryConfig(
            app_key="app-key",
            app_secret="app-secret",
            access_token=SANDBOX_TOKEN,
            merchant_auth_id="sandbox-merchant",
            shop_cipher="sandbox-cipher",
            credential_capability=TikTokCapability.SANDBOX_WRITE.value,
        )
    )


async def test_a_kind_not_released_is_refused_in_production_and_works_on_the_sandbox(
    session, shop, sandbox, transport, monkeypatch, tmp_path
):
    """Ruling A(5): production variation writes stay off until A5's sandbox read-back."""
    assert SET_VARIATIONS in write_kinds_module.KINDS_NOT_RELEASED_FOR_PRODUCTION
    _arm(monkeypatch, tmp_path, release_all=False)
    run = await _run(session, shop)
    authorization = await _authorize(session, shop, SET_VARIATIONS)
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, SET_VARIATIONS, _payload(shop, SET_VARIATIONS, run=run))
    assert refused.value.precondition is PreconditionName.KIND_NOT_RELEASED
    assert not await _consumed(session, authorization)
    assert transport.calls == []
    (audit,) = await _audits(session)
    assert audit.precondition_name == PreconditionName.KIND_NOT_RELEASED.value

    # The sandbox path (flag off) still performs it, on the sandbox credential.
    monkeypatch.setenv("PRODUCTION_WRITE_ENABLED", "false")
    sandbox.return_value = _sandbox_resources(transport)
    outcome = await run_tool_async(session, SET_VARIATIONS, _payload(shop, SET_VARIATIONS, run=run))
    assert outcome["write_mode"] == "simulated"
    (edit,) = transport.writes()
    assert (edit["path"], edit["access_token"]) == (PARTIAL_EDIT, SANDBOX_TOKEN)
    assert not await _consumed(session, authorization)


def test_the_variation_request_is_on_both_lists_and_the_put_is_not_widened():
    from juli_backend.integrations.tiktok.capabilities import (
        PRODUCTION_WRITE_ALLOWED_REQUESTS,
        SANDBOX_ALLOWED_REQUESTS,
    )

    def allowed(entries, method, path):
        return any(m == method and rx.match(path) for m, rx in entries)

    for entries in (SANDBOX_ALLOWED_REQUESTS, PRODUCTION_WRITE_ALLOWED_REQUESTS):
        assert allowed(entries, "POST", PARTIAL_EDIT)
        assert not allowed(entries, "POST", f"/product/202309/products/{PRODUCT}/partial_edit")
    puts = [rx.pattern for m, rx in PRODUCTION_WRITE_ALLOWED_REQUESTS if m == "PUT"]
    assert sum("/product/" in p for p in puts) == 1  # the pre-B15 listing edit PUT, only


async def _sandbox_credential_shop(session) -> Shop:
    user = User(id=uuid.uuid4(), phone=f"+8492{uuid.uuid4().int % 10**7:07d}")
    holder = Shop(id=uuid.uuid4(), user_id=user.id, shop_name="B15 sandbox holder")
    session.add_all([user, holder])
    await session.flush()
    session.add(
        TikTokCredential(
            shop_id=holder.id,
            merchant_authorization_id="sandbox-merchant",
            capability=TikTokCapability.SANDBOX_WRITE.value,
            shop_cipher="sandbox-cipher",
            access_token=SANDBOX_TOKEN,
            refresh_token="sandbox-refresh",
            token_expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(days=30),
        )
    )
    session.add(
        Product(
            id=uuid.uuid4(),
            shop_id=holder.id,
            tiktok_product_id=PRODUCT,
            name="B15 sandbox product",
            status="ACTIVE",
            update_time=datetime.now(UTC).replace(tzinfo=None),
        )
    )
    await session.flush()
    return holder


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        (UPDATE_PRICE, "no_production_credential"),
        (SET_VARIATIONS, "kind_not_released"),
    ],
)
async def test_f11_flag_on_and_no_row_on_the_sandbox_holder_fails_closed(
    session, sandbox, transport, monkeypatch, tmp_path, kind, expected
):
    """Ruling B: the flag ON with no production_write_shops row never reaches the sandbox
    holder's shop through the production path: refused before the resolver, audited."""
    _arm(monkeypatch, tmp_path, release_all=False)
    holder = await _sandbox_credential_shop(session)
    assert (await session.execute(select(ProductionWriteShop))).scalars().all() == []
    run = await _run(session, holder)
    authorization = await _authorize(session, holder, kind)
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, kind, _payload(holder, kind, run=run))
    assert refused.value.precondition.value == expected
    assert transport.calls == []
    assert not await _consumed(session, authorization)
    sandbox.assert_not_awaited()
    (audit,) = await _audits(session)
    assert (audit.shop_id, audit.precondition_name) == (holder.id, expected)


# --- rulings 2026-12-28 (2): bundles, the production credential before the resolver ------------


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("combined_skus", [{"product_id": "1", "sku_id": "2"}]),
        ("global_listing_policy", {"replicate_source": {"product_id": "1"}}),
    ],
)
async def test_a_bundle_or_synced_sku_is_refused_on_the_shop_and_on_the_sandbox(
    session, shop, sandbox, transport, monkeypatch, tmp_path, field, value
):
    """R2-1: Partial Edit cannot send these back, so a non-empty one refuses the write (it is
    not dropped), until A5's sandbox diff shows it unchanged."""
    _arm(monkeypatch, tmp_path)  # the not-released gate opened: this test is the bundle rule
    transport.listings[PRODUCT]["skus"][0][field] = value
    run = await _run(session, shop)
    authorization = await _authorize(session, shop, SET_VARIATIONS)
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, SET_VARIATIONS, _payload(shop, SET_VARIATIONS, run=run))
    assert refused.value.precondition.value == "bundle_not_released"
    assert field in str(refused.value)
    assert not await _consumed(session, authorization)
    assert transport.writes() == []
    (audit,) = await _audits(session)
    assert audit.precondition_name == "bundle_not_released"

    monkeypatch.setenv("PRODUCTION_WRITE_ENABLED", "false")
    sandbox.return_value = _sandbox_resources(transport)
    with pytest.raises(PreconditionFailure) as on_sandbox:
        await run_tool_async(session, SET_VARIATIONS, _payload(shop, SET_VARIATIONS, run=run))
    assert on_sandbox.value.precondition.value == "bundle_not_released"
    assert transport.writes() == []


@pytest.mark.parametrize("field", ["combined_skus", "global_listing_policy", "status_info"])
async def test_an_empty_sync_field_or_the_status_is_left_out_of_the_edit(
    session, shop, sandbox, transport, monkeypatch, tmp_path, field
):
    _arm(monkeypatch, tmp_path)
    transport.listings[PRODUCT]["skus"][0][field] = (
        {"status": "NORMAL"} if field == "status_info" else []
    )
    run = await _run(session, shop)
    await _authorize(session, shop, SET_VARIATIONS)
    await run_tool_async(session, SET_VARIATIONS, _payload(shop, SET_VARIATIONS, run=run))
    (edit,) = transport.writes()
    assert field not in json.loads(edit["body"])["skus"][0]


@pytest.mark.parametrize("kind", [UPDATE_PRICE, SET_VARIATIONS])
async def test_a_tax_exclusive_price_is_never_read_as_the_price(
    session, shop, sandbox, transport, monkeypatch, tmp_path, kind
):
    """R2-3: the write's amount is the read's sale_price; tax_exclusive_price is no fallback."""
    _arm(monkeypatch, tmp_path)
    transport.listings[PRODUCT]["skus"][0]["price"] = {
        "tax_exclusive_price": "100000",
        "currency": "VND",
    }
    run = await _run(session, shop)
    authorization = await _authorize(session, shop, kind)
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, kind, _payload(shop, kind, run=run))
    assert refused.value.precondition is PreconditionName.BEFORE_VALUE_UNREADABLE
    assert not await _consumed(session, authorization)
    assert transport.writes() == []


async def test_an_existing_sku_keeps_its_seller_sku(
    session, shop, sandbox, transport, monkeypatch, tmp_path
):
    _arm(monkeypatch, tmp_path)
    transport.listings[PRODUCT]["skus"][0]["seller_sku"] = "SKU-A"
    run = await _run(session, shop)
    await _authorize(session, shop, SET_VARIATIONS)
    payload = _payload(shop, SET_VARIATIONS, run=run)
    await run_tool_async(session, SET_VARIATIONS, payload)
    (existing,) = json.loads(transport.writes()[0]["body"])["skus"]
    assert existing["seller_sku"] == "SKU-A"

    authorization = await _authorize(session, shop, SET_VARIATIONS)
    payload["product_edit"]["skus"][0]["seller_sku"] = "SKU-RENAMED"
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, SET_VARIATIONS, payload)
    assert refused.value.precondition is PreconditionName.MUTATION_SHAPE_NOT_OPENED
    assert not await _consumed(session, authorization)


SECOND_SKU = "4005"


def _two_sku_listing(transport) -> None:
    transport.listings[PRODUCT]["skus"].append(
        {
            "id": SECOND_SKU,
            "price": {"sale_price": "130000", "currency": "VND"},
            "sales_attributes": [{"name": "Combo", "value_name": "2"}],
            "inventory": [{"warehouse_id": "w1", "quantity": 3}],
        }
    )


@pytest.mark.parametrize(
    "skus",
    [
        pytest.param([{"id": SKU}], id="missing"),
        pytest.param([{"id": SKU}, {"id": SECOND_SKU}, {"sales_attributes": []}], id="new"),
        pytest.param([{"id": SKU}, {"id": SECOND_SKU}, {"id": "9999"}], id="unknown"),
        pytest.param([{"id": SKU}, {"id": SECOND_SKU}, {"id": SKU}], id="duplicate"),
    ],
)
async def test_a_variation_set_never_adds_or_deletes_a_sku(
    session, shop, sandbox, transport, monkeypatch, tmp_path, skus
):
    """Partial Edit's skus is a full replacement list: a SKU left out is deleted and cannot
    come back under its id. The ids sent must equal the read's, or the write is refused."""
    _arm(monkeypatch, tmp_path)
    _two_sku_listing(transport)
    run = await _run(session, shop)
    authorization = await _authorize(session, shop, SET_VARIATIONS)
    payload = _payload(shop, SET_VARIATIONS, run=run)
    payload["product_edit"] = {"skus": skus}
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, SET_VARIATIONS, payload)
    assert refused.value.precondition.value == "sku_set_changed"
    assert not await _consumed(session, authorization)
    assert transport.writes() == []
    (audit,) = await _audits(session)
    assert audit.precondition_name == "sku_set_changed"


async def test_the_equal_sku_set_sends_every_sku_whole(
    session, shop, sandbox, transport, monkeypatch, tmp_path
):
    _arm(monkeypatch, tmp_path)
    _two_sku_listing(transport)
    run = await _run(session, shop)
    await _authorize(session, shop, SET_VARIATIONS)
    payload = _payload(shop, SET_VARIATIONS, run=run)
    payload["product_edit"] = {
        "skus": [
            {"id": SECOND_SKU},
            {"id": SKU, "sales_attributes": [{"name": "Combo", "value_name": "1x"}]},
        ]
    }
    await run_tool_async(session, SET_VARIATIONS, payload)
    (edit,) = transport.writes()
    sent = {sku["id"]: sku for sku in json.loads(edit["body"])["skus"]}
    assert set(sent) == {SKU, SECOND_SKU}
    assert sent[SECOND_SKU] == {
        "id": SECOND_SKU,
        "price": {"amount": "130000", "currency": "VND"},
        "sales_attributes": [{"name": "Combo", "value_name": "2"}],
        "inventory": [{"warehouse_id": "w1", "quantity": 3}],
    }
    assert sent[SKU]["sales_attributes"] == [{"name": "Combo", "value_name": "1x"}]


async def test_a_read_with_no_sku_never_sends_an_empty_list(
    session, shop, sandbox, transport, monkeypatch, tmp_path
):
    _arm(monkeypatch, tmp_path)
    transport.listings[PRODUCT]["skus"] = []
    run = await _run(session, shop)
    authorization = await _authorize(session, shop, SET_VARIATIONS)
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, SET_VARIATIONS, _payload(shop, SET_VARIATIONS, run=run))
    assert refused.value.precondition is PreconditionName.BEFORE_VALUE_UNREADABLE
    assert not await _consumed(session, authorization)
    assert transport.writes() == []


async def test_the_release_gate_holds_after_the_resolver_too(
    session, shop, sandbox, transport, monkeypatch, tmp_path
):
    """R2-5: the flag flipped on between the pre-resolver check (sandbox then) and the
    resolver: the unreleased kind is still refused, and nothing is sent."""
    from juli_backend.services.execution import tiktok_write_leg

    _arm(monkeypatch, tmp_path, release_all=False)

    async def sandbox_at_first(*args, **kwargs):
        return False

    monkeypatch.setattr(tiktok_write_leg, "production_write_possible", sandbox_at_first)
    run = await _run(session, shop)
    await _authorize(session, shop, SET_VARIATIONS)
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, SET_VARIATIONS, _payload(shop, SET_VARIATIONS, run=run))
    assert refused.value.precondition is PreconditionName.KIND_NOT_RELEASED
    assert transport.calls == []
    assert [a.precondition_name for a in await _audits(session)] == [None, "kind_not_released"]


@pytest.mark.parametrize("bad", ["9001\n", "\u0669\u0660\u0660\u0661", " 9001", "x"])
def test_every_b15_write_path_builder_refuses_a_non_ascii_digit_id(bad):
    from juli_backend.integrations.tiktok import constants

    builders = [
        constants.promotion_activity_write_path,
        constants.promotion_activity_products_path,
        constants.promotion_deactivate_path,
        constants.promotion_coupon_path,
        constants.promotion_coupon_deactivate_path,
        constants.product_prices_update_path,
        constants.product_partial_edit_path,
    ]
    for build in builders:
        with pytest.raises(ValueError, match="ASCII digits"):
            build(bad)
        assert build("9001").count("9001") == 1


@pytest.mark.parametrize(
    "kind",
    [
        UPDATE_PRICE,
        SET_VARIATIONS,
        UPDATE_ACTIVITY,
        DELETE_ACTIVITY,
        CREATE_SHIPPING,
        UPDATE_SHIPPING,
        DEACTIVATE_SHIPPING,
        CREATE_COUPON,
    ],
)
async def test_no_production_credential_refuses_every_kind_before_the_resolver(
    session, sandbox, transport, monkeypatch, tmp_path, kind
):
    """Each family (price, variation, product promotion incl. delete, shop-level shipping
    discount, coupon): flag on, no production write credential on the shop, nothing consumed,
    nothing sent, audited."""
    _arm(monkeypatch, tmp_path)  # set_variations released here, so it reaches this check
    holder = await _sandbox_credential_shop(session)
    run = await _run(session, holder)
    authorization = await _authorize(session, holder, kind)
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, kind, _payload(holder, kind, run=run))
    assert refused.value.precondition.value == "no_production_credential"
    assert not await _consumed(session, authorization)
    assert transport.calls == []
    sandbox.assert_not_awaited()
    (audit,) = await _audits(session)
    assert (audit.mutation_kind, audit.precondition_name) == (kind, "no_production_credential")


async def test_the_credential_check_makes_no_network_call(session, shop, monkeypatch):
    from juli_backend.core.security import credential_resolver

    async def no_refresh(*args, **kwargs):
        raise AssertionError("the pre-resolver credential check must not refresh a token")

    monkeypatch.setattr(credential_resolver, "_lazy_refresh", no_refresh)
    found = await credential_resolver.find_write_credential_for_shop(session, shop.id)
    assert found is not None and found.shop_id == shop.id


@pytest.mark.parametrize(
    "attributes",
    [
        pytest.param([], id="empty"),
        pytest.param(None, id="null"),
        pytest.param("Combo:1x", id="not-a-list"),
        pytest.param(["Combo"], id="item-not-an-object"),
        pytest.param([{"name": "Combo"}], id="no-value"),
        pytest.param([{"value_name": "1x"}], id="no-name"),
        pytest.param([{"name": "Combo", "value_name": ""}], id="blank-value"),
        pytest.param([{"name": "Combo", "value_name": "  "}], id="whitespace-value"),
        pytest.param(
            [{"name": "Combo", "value_name": "1x"}, {"name": "Size", "value_name": "L"}],
            id="an-attribute-added",
        ),
    ],
)
async def test_a_sku_attributes_cannot_be_blanked_or_malformed(
    session, shop, sandbox, transport, monkeypatch, tmp_path, attributes
):
    """R3-3: a SKU's sales_attributes are sent whole by Partial Edit; an empty or malformed
    list would blank or break the variation. Each item carries the read's id and value fields."""
    _arm(monkeypatch, tmp_path)
    run = await _run(session, shop)
    authorization = await _authorize(session, shop, SET_VARIATIONS)
    payload = _payload(shop, SET_VARIATIONS, run=run)
    payload["product_edit"]["skus"][0]["sales_attributes"] = attributes
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, SET_VARIATIONS, payload)
    assert refused.value.precondition is PreconditionName.MUTATION_SHAPE_NOT_OPENED
    assert "sales_attributes" in str(refused.value)
    assert not await _consumed(session, authorization)
    assert transport.writes() == []


READ_WITH_IDS = [{"id": "100", "name": "Combo", "value_id": "200", "value_name": "1"}]


@pytest.mark.parametrize(
    ("attributes", "ok"),
    [
        pytest.param(
            [{"id": "100", "name": "Combo", "value_id": "201", "value_name": "1x"}],
            True,
            id="all-fields",
        ),
        pytest.param([{"name": "Combo", "value_name": "1x"}], False, id="ids-dropped"),
        pytest.param(
            [{"id": "100", "name": "Combo", "value_name": "1x"}], False, id="value-id-dropped"
        ),
        pytest.param(
            [{"id": "", "name": "Combo", "value_id": "201", "value_name": "1x"}],
            False,
            id="blank-id",
        ),
    ],
)
async def test_each_attribute_item_carries_the_fields_the_read_shows(
    session, shop, sandbox, transport, monkeypatch, tmp_path, attributes, ok
):
    _arm(monkeypatch, tmp_path)
    transport.listings[PRODUCT]["skus"][0]["sales_attributes"] = READ_WITH_IDS
    run = await _run(session, shop)
    await _authorize(session, shop, SET_VARIATIONS)
    payload = _payload(shop, SET_VARIATIONS, run=run)
    payload["product_edit"]["skus"][0]["sales_attributes"] = attributes
    if ok:
        await run_tool_async(session, SET_VARIATIONS, payload)
        (sku,) = json.loads(transport.writes()[0]["body"])["skus"]
        assert sku["sales_attributes"] == attributes
        return
    with pytest.raises(PreconditionFailure) as refused:
        await run_tool_async(session, SET_VARIATIONS, payload)
    assert refused.value.precondition is PreconditionName.MUTATION_SHAPE_NOT_OPENED
    assert transport.writes() == []
