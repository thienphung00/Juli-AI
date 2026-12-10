"""B9 ledger item ``B9-tiktok-price-write-skurefs``: a seller-approved price change reaches TikTok.

``update_product_price`` names each SKU by an opaque per-run ref (``"S1"``), and the handler
resolves it against ``ProductToolContext.sku_refs``, a closed per-run map. Production never
filled that map (``workers/tasks/agent_workflow.py::_construct_runner`` built the
``ProductToolExecutor`` without it since #1183), so every agent price write raised
``UnresolvedSkuRefError`` before any TikTok call.

The map is now built from the run's own product read (``tools.product.sku_ref_map``): the same
read the model saw the refs in (``get_product_information``'s ``sku_prices``), and the raw detail
that survives the CONFIRM pause in ``RunState.product_detail`` (#1389). These tests drive the real
construction (``_construct_runner``) and a real ``WorkflowRunner`` pause/resume with a fake write
resource. Synthetic data only; no TikTok call.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from juli_backend.integrations.tiktok.factories import (
    ProductionReadResources,
    SandboxWriteResources,
)
from juli_backend.models.models import Product, Shop, User, WorkflowRun
from juli_backend.services.agent.events import InMemoryEventSink
from juli_backend.services.agent.llm import AssistantTurn, FinalResponse, ToolCallBlock, Usage
from juli_backend.services.agent.llm.fake import FakeLLMService
from juli_backend.services.agent.playbooks.base import Playbook, PlaybookStep
from juli_backend.services.agent.playbooks.optimize_product import (
    OPTIMIZE_PRODUCT_PLAYBOOK,
    OPTIMIZE_PRODUCT_TERMINATION_POLICY,
)
from juli_backend.services.agent.runner.concurrency import (
    ConcurrencyGuard,
    capture_basis_snapshot,
    extract_mutable_fields,
)
from juli_backend.services.agent.runner.conversation_store import JsonbConversationStore
from juli_backend.services.agent.runner.core import WorkflowRunner
from juli_backend.services.agent.runner.state import RunState
from juli_backend.services.agent.runner.tool_executor import ProductToolExecutor
from juli_backend.services.agent.status import StopReason
from juli_backend.services.agent.tools import ToolPolicy, ToolRegistry
from juli_backend.services.agent.tools.product import (
    GetProductInformationInput,
    ProductToolContext,
    handle_get_product_information,
    register_product_read_tools,
    sku_ref_map,
)
from juli_backend.services.agent.tools.product_write import (
    UnresolvedSkuRefError,
    UpdateProductPriceInput,
    register_product_write_tools,
)
from juli_backend.services.agent.tools.terminal import register_terminal_tools
from juli_backend.workers.tasks import agent_workflow

PRODUCT_REF = "tt-price-1"
#: the resources a price run never touches (the fake stands in for products only)
_NONE: Any = None


def _detail() -> dict:
    """A two-SKU product, shaped like TikTok's GetProduct (synthetic ids)."""
    return {
        "id": PRODUCT_REF,
        "title": "Synthetic kettle",
        "description": "<p>Synthetic description</p>",
        "status": "ACTIVATE",
        "skus": [
            {
                "id": "vendor-sku-a",
                "seller_sku": "KET-A",
                "price": {"tax_exclusive_price": "120000", "currency": "VND"},
                "inventory": [{"quantity": 4}],
            },
            {
                "id": "vendor-sku-b",
                "seller_sku": "KET-B",
                "price": {"tax_exclusive_price": "180000", "currency": "VND"},
                "inventory": [{"quantity": 2}],
            },
        ],
        "main_images": [{"uri": "synthetic-cover", "width": 800, "height": 800}],
    }


class _FakeProducts:
    """The products resource: reads return the current detail; a price write is recorded and
    applied, like TikTok would."""

    def __init__(self) -> None:
        self.details = _detail()
        self.update_prices_calls: list[tuple[str, dict]] = []

    def get_details(self, product_id: str) -> dict:
        return dict(self.details)

    def get_seo_words(self, *, product_ids: list[str]) -> dict:
        return {"products": []}

    def get_suggestions(self, *, product_ids: list[str]) -> dict:
        return {"products": []}

    def update_prices(self, *, product_id: str, body: dict) -> dict:
        self.update_prices_calls.append((product_id, body))
        new = {row["id"]: row["price"] for row in body["skus"]}
        skus = []
        for sku in self.details["skus"]:
            sku = dict(sku)
            if sku["id"] in new:
                sku["price"] = {
                    "tax_exclusive_price": new[sku["id"]]["amount"],
                    "currency": new[sku["id"]]["currency"],
                }
            skus.append(sku)
        self.details = {**self.details, "skus": skus}
        return {}


def _read(products: _FakeProducts) -> ProductionReadResources:
    return ProductionReadResources(
        authorization=_NONE,
        orders=_NONE,
        products=cast(Any, products),
        returns=_NONE,
        inventory=_NONE,
        analytics=_NONE,
        promotion=_NONE,
    )


def _write(products: _FakeProducts) -> SandboxWriteResources:
    return SandboxWriteResources(
        inventory=_NONE,
        products=cast(Any, products),
        fulfillment=_NONE,
        promotion=_NONE,
    )


def _registry() -> ToolRegistry:
    registry = ToolRegistry()
    register_product_read_tools(registry)
    register_product_write_tools(registry)
    register_terminal_tools(registry)
    return registry


def _price(ref: str, amount: str) -> UpdateProductPriceInput:
    return UpdateProductPriceInput.model_validate(
        {"skus": [{"sku_ref": ref, "amount": amount, "currency": "VND"}]}
    )


# ------------------------------------------------------------------- the map and the read


class TestTheMapComesFromTheProductRead:
    def test_each_sku_gets_the_ref_the_read_shows_the_model(self):
        assert sku_ref_map(_detail()) == {"S1": "vendor-sku-a", "S2": "vendor-sku-b"}

        products = _FakeProducts()
        shown = handle_get_product_information(
            _read(products),
            ProductToolContext(product_id=PRODUCT_REF),
            GetProductInformationInput(),
        )
        items = shown.sku_prices["items"]
        assert [item["sku_ref"] for item in items] == ["S1", "S2"]
        assert [item["amount"] for item in items] == [120000, 180000]
        # the model sees refs, never TikTok's SKU ids
        assert "vendor-sku-a" not in repr(shown.model_dump())

    def test_no_read_means_an_empty_closed_map(self):
        assert sku_ref_map(None) == {}
        assert sku_ref_map({"skus": "not a list"}) == {}
        # a SKU TikTok gives no id for gets no ref, and the next SKU keeps its position
        assert sku_ref_map({"skus": [{"price": {}}, {"id": "vendor-sku-b"}]}) == {
            "S2": "vendor-sku-b"
        }


# ------------------------------------------------- the real construction (_construct_runner)


class _SpyRunner:
    last_kwargs: dict | None = None

    def __init__(self, **kwargs) -> None:
        type(self).last_kwargs = kwargs


@pytest.fixture
def constructed(monkeypatch):
    """The ProductToolExecutor ``_construct_runner`` builds for the resume leg of a run whose
    first leg read the product (``RunState.product_detail``), over a fake write resource."""
    import juli_backend.services.agent.runner as runner_pkg
    from juli_backend.services import lever_flows

    products = _FakeProducts()

    async def _no_flow(*_a, **_k):
        return None

    async def _read_resources(session, shop_id=None):
        return _read(products)

    async def _write_resources(session):
        return _write(products)

    async def _no_production_write(*_a, **_k):
        return False

    def _no_session(*_a, **_k):
        raise AssertionError("constructing a runner must not open a worker session")

    monkeypatch.setattr(lever_flows, "wiring_for_run", _no_flow)
    monkeypatch.setattr(runner_pkg, "WorkflowRunner", _SpyRunner)
    monkeypatch.setattr(agent_workflow, "_ensure_session_factory", lambda: _no_session)
    monkeypatch.setattr(agent_workflow, "_default_llm_service", lambda: "FAKE_LLM_SERVICE")
    monkeypatch.setattr(agent_workflow, "_default_tool_registry", _registry)
    monkeypatch.setattr(agent_workflow, "_default_read_resources", _read_resources)
    monkeypatch.setattr(agent_workflow, "_default_write_resources", _write_resources)

    shop_id = uuid.uuid4()
    product = Product(
        id=uuid.uuid4(),
        shop_id=shop_id,
        tiktok_product_id=PRODUCT_REF,
        name="Synthetic kettle",
        status="active",
        update_time=datetime.now(UTC),
    )
    run = WorkflowRun(
        id=uuid.uuid4(),
        shop_id=shop_id,
        product_id=product.id,
        workflow_key="optimize_product_2",
        state={
            "basis_snapshots": capture_basis_snapshot(extract_mutable_fields(_detail())),
            "product_detail": _detail(),
        },
        status="running",
        prompt_version="v1",
        prompt_sha256="0" * 64,
    )

    async def _build():
        await agent_workflow._construct_runner(
            session=object(), sync_session=object(), run=run, product=product
        )
        assert _SpyRunner.last_kwargs is not None
        return _SpyRunner.last_kwargs["tool_executor"], products

    return _build


class TestTheRealConstructionResolvesTheRef:
    async def test_the_tiktok_body_carries_the_real_sku_id_and_amount(self, constructed):
        executor, products = await constructed()
        assert isinstance(executor, ProductToolExecutor)

        result = executor.execute(tool_name="update_product_price", params=_price("S2", "150000"))

        assert products.update_prices_calls == [
            (
                PRODUCT_REF,
                {
                    "skus": [
                        {"id": "vendor-sku-b", "price": {"currency": "VND", "amount": "150000"}}
                    ]
                },
            )
        ]
        assert result["updated_skus"] == [{"sku_ref": "S2", "amount": "150000", "currency": "VND"}]

    async def test_an_unknown_ref_still_refuses_before_any_tiktok_write(self, constructed):
        executor, products = await constructed()

        with pytest.raises(UnresolvedSkuRefError) as excinfo:
            executor.execute(tool_name="update_product_price", params=_price("S9", "150000"))

        assert "S9" in str(excinfo.value)
        assert products.update_prices_calls == []

    async def test_a_raw_tiktok_sku_id_is_not_a_ref(self, constructed):
        executor, products = await constructed()

        with pytest.raises(UnresolvedSkuRefError) as excinfo:
            executor.execute(
                tool_name="update_product_price", params=_price("vendor-sku-b", "150000")
            )

        assert "vendor-sku-b" in str(excinfo.value)
        assert products.update_prices_calls == []


# ------------------------------------------------------- the CONFIRM pause and the resume


def _turn(*blocks) -> AssistantTurn:
    return AssistantTurn(blocks=tuple(blocks), usage=Usage(input_tokens=1, output_tokens=1))


def _read_then_price_playbook() -> Playbook:
    return Playbook(
        workflow_key=OPTIMIZE_PRODUCT_PLAYBOOK.workflow_key,
        version=OPTIMIZE_PRODUCT_PLAYBOOK.version,
        steps=(
            PlaybookStep(
                step_id="1",
                intent="Read the product.",
                tools=("get_product_information",),
                policy=ToolPolicy.AUTO,
            ),
            PlaybookStep(
                step_id="6",
                intent="Reprice the product.",
                tools=("update_product_price",),
                policy=ToolPolicy.CONFIRM,
            ),
        ),
        termination_policy=replace(OPTIMIZE_PRODUCT_TERMINATION_POLICY, terminal_tools=()),
    )


class TestTheMapSurvivesTheConfirmPause:
    async def test_the_resume_leg_writes_the_sku_the_first_leg_read(self, engine: AsyncEngine):
        products = _FakeProducts()
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as s:
            user = User(id=uuid.uuid4(), phone=f"+8490{uuid.uuid4().int % 10_000_000:07d}")
            shop = Shop(id=uuid.uuid4(), user_id=user.id, shop_name="Price ref shop")
            product = Product(
                id=uuid.uuid4(),
                shop_id=shop.id,
                tiktok_product_id=PRODUCT_REF,
                name="Synthetic kettle",
                status="active",
                update_time=datetime.now(UTC),
            )
            run = WorkflowRun(
                id=uuid.uuid4(),
                shop_id=shop.id,
                product_id=product.id,
                state=RunState().to_dict(),
                status="running",
                prompt_version="optimize_product.v1",
                prompt_sha256="0" * 64,
            )
            s.add_all([user, shop, product, run])
            await s.commit()
        run_id = run.id

        # Leg 1: the model reads the product, then asks to change S2's price -> CONFIRM pause.
        async with factory() as session:
            leg1 = ProductToolExecutor(
                registry=_registry(),
                read_resources=_read(products),
                write_resources=_write(products),
                product_id=PRODUCT_REF,
                concurrency_guard=ConcurrencyGuard(),
            )
            paused = await WorkflowRunner(
                llm_service=FakeLLMService(
                    script=[
                        _turn(ToolCallBlock(call_id="r1", tool_name="get_product_information")),
                        _turn(
                            ToolCallBlock(
                                call_id="p1",
                                tool_name="update_product_price",
                                arguments={
                                    "skus": [
                                        {"sku_ref": "S2", "amount": "150000", "currency": "VND"}
                                    ]
                                },
                            )
                        ),
                    ]
                ),
                tool_executor=leg1,
                event_sink=InMemoryEventSink(),
                conversation_store=JsonbConversationStore(session),
                registry=_registry(),
                playbook=_read_then_price_playbook(),
                concurrency_guard=leg1._concurrency_guard,
            ).run(run_id, product_ref=PRODUCT_REF)
            assert paused.stop_reason == StopReason.PAUSED_FOR_CONFIRMATION
            assert products.update_prices_calls == []
            await session.commit()

        # Leg 2, a fresh process: built from the persisted state only, exactly as
        # `_construct_runner` does (no sku_refs argument, product_detail from RunState).
        async with factory() as session:
            state = (await session.get(WorkflowRun, run_id)).state
            assert state["product_detail"]["skus"][1]["id"] == "vendor-sku-b"
            guard = ConcurrencyGuard(basis_snapshot=state.get("basis_snapshots", {}))
            leg2 = ProductToolExecutor(
                registry=_registry(),
                read_resources=_read(products),
                write_resources=_write(products),
                product_id=PRODUCT_REF,
                concurrency_guard=guard,
                product_detail=state.get("product_detail"),
            )
            resumed = await WorkflowRunner(
                llm_service=FakeLLMService(script=[_turn(FinalResponse(content="Đã đổi giá."))]),
                tool_executor=leg2,
                event_sink=InMemoryEventSink(),
                conversation_store=JsonbConversationStore(session),
                registry=_registry(),
                playbook=_read_then_price_playbook(),
                concurrency_guard=guard,
            ).resume(run_id, approved=True)

        assert resumed.stop_reason == StopReason.FINAL_RESPONSE
        assert products.update_prices_calls == [
            (
                PRODUCT_REF,
                {
                    "skus": [
                        {"id": "vendor-sku-b", "price": {"currency": "VND", "amount": "150000"}}
                    ]
                },
            )
        ]
