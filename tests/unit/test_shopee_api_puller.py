"""SAPI-R1 (spec G-1218-shopee-api v3 §6.1 row 4, §6.3, A4, A11): the real puller, through the
real ingest gateway, on SQLite.

The Shopee client is a double bound to the real ``ShopeeClient.call`` signature (a test checks
it), answering from the saved answers in ``tests/fixtures/shopee_api`` with test values set on
top. Everything after the client is the production path: allowlist, mapper, gateway, writers.

- every pull posts ``source="api"`` and ranks over the Connector's row on the same key (API 4 >
  extension 3) while a field the API does not state keeps the Connector's value (a NULL never
  clears);
- a Shopee error, a missing order-ref key or a refused post ends the job for that shop with a
  logged state; nothing is raised (G-NOBLOCK);
- the call budget stops a job with ``complete=false``; the next pull starts 15 min before the
  last API post.
"""

from __future__ import annotations

import copy
import inspect
import json
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from juli_backend.ingest.adapters import shopee_api
from juli_backend.ingest.adapters.shopee_api import endpoints as ep
from juli_backend.ingest.adapters.shopee_api import puller
from juli_backend.integrations.shopee import ShopeeError
from juli_backend.integrations.shopee.client import ShopeeClient, ShopeeResponse
from juli_backend.models.ingest import IngestRawPayload
from juli_backend.models.platform_data import PlatformItem, PlatformPromotion
from juli_backend.models.shopee_profit import ShopeeOrderIncome, ShopeeOrderLine
from juli_backend.services import ingest as svc
from juli_backend.services.ingest import order_ref
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.privacy.payload_allowlist import (
    SHOPEE,
    SHOPEE_API_SPECS,
    shopee_api_endpoint,
)
from tests.support.builders import make_tenant
from tests.support.consent import grant_service_consent

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "shopee_api"
NOW = datetime(2026, 12, 21, 3, 0, tzinfo=UTC)
#: 2026-12-20 09:30 Vietnam
CREATED = 1_797_733_800
ORDER_SN = "2612200001ABCD"
MASTER = "test-order-ref-master-key-0123456789"


@pytest.fixture(autouse=True)
def generous_gate():
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


@pytest.fixture(autouse=True)
def master(monkeypatch):
    monkeypatch.setenv(order_ref.ENV_MASTER, MASTER)


def fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text("utf-8"))


class FakeShopee:
    """Answers by path; records every call. Bound to the real ``ShopeeClient.call``."""

    def __init__(self, answers: Mapping[str, Any]) -> None:
        self.answers = dict(answers)
        self.calls: list[tuple[str, dict[str, Any] | None, dict[str, Any] | None]] = []

    async def call(
        self,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        body: Mapping[str, Any] | None = None,
    ) -> ShopeeResponse:
        self.calls.append((path, dict(params or {}) or None, dict(body or {}) or None))
        answer = self.answers[path]
        if isinstance(answer, Exception):
            raise answer
        if callable(answer):
            answer = answer(params or {}, body or {})
        return ShopeeResponse(body=copy.deepcopy(answer), request_id="req")


async def _shop(session):
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await grant_service_consent(session, shop.id)
    return shop


def ref_of(shop_id: uuid.UUID, order_sn: str = ORDER_SN) -> str:
    return order_ref.order_ref(order_sn, order_ref.shop_key(MASTER.encode(), shop_id))


async def _all(session, model, shop):
    stmt = select(model).where(model.shop_id == shop.id).execution_options(populate_existing=True)
    return list((await session.execute(stmt)).scalars())


async def _connector(session, shop, dataset: str, rows: list[dict[str, Any]]) -> None:
    """The Connector's post of the same key, before the API's."""
    await svc.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset=dataset,
        body=svc.IngestBody.model_validate(
            {
                "source": "extension",
                "source_version": "0.3.45",
                "captured_at": "2026-12-20T20:00:00+07:00",
                "period": {"start": "2026-12-20", "end": "2026-12-20", "granularity": "period"},
                "rows": rows,
            }
        ),
        token_id=None,
        now=datetime(2026, 12, 20, 13, 0),
    )


# -- answers ------------------------------------------------------------------------------------


def order_answers(status: str = "COMPLETED") -> dict[str, Any]:
    listed = fixture("order.get_order_list.json")
    listed["response"].update(more=False, next_cursor="")
    listed["response"]["order_list"] = [{"order_sn": ORDER_SN}]
    detail = fixture("order.get_order_detail.json")
    order = detail["response"]["order_list"][0]
    order["item_list"] = order["item_list"][:1]
    order["item_list"][0].update(
        item_id=1001,
        model_id=2002,
        item_sku="SKU-A",
        model_sku="SKU-A-RED",
        model_name="Đỏ",
        model_original_price=100000.0,
        model_discounted_price=80000.0,
        model_quantity_purchased=2,
        returned_qty=0,
        add_on_deal_id=0,
        promotion_type="product_promotion",
    )
    order.update(
        order_sn=ORDER_SN,
        order_status=status,
        create_time=CREATED,
        pay_time=CREATED + 600,
        update_time=CREATED + 600,
    )
    detail["response"]["order_list"] = [order]
    return {ep.ORDER_LIST: listed, ep.ORDER_DETAIL: detail}


def income_answers(**income: Any) -> dict[str, Any]:
    listed = fixture("payment.get_escrow_list_docschema.json")
    listed["response"].update(more=False)
    listed["response"]["escrow_list"] = [{"order_sn": ORDER_SN, "escrow_release_time": CREATED}]
    batch = fixture("payment.get_escrow_detail_batch.json")
    entry = batch["response"][0]
    entry["escrow_detail"]["order_sn"] = ORDER_SN
    values = {
        "escrow_amount": 61000.0,
        "commission_fee": 8000.0,
        "service_fee": 6000.0,
        "seller_transaction_fee": 4000.0,
        "withholding_vat_tax": 1600.0,
        "withholding_pit_tax": 800.0,
    }
    entry["escrow_detail"]["order_income"] = {**values, **income}
    batch["response"] = [entry]
    return {ep.ESCROW_LIST: listed, ep.ESCROW_DETAIL_BATCH: batch}


def product_answers() -> dict[str, Any]:
    listed = fixture("product.get_item_list.json")
    listed["response"].update(has_next_page=False, next_offset=0, total_count=1)
    listed["response"]["item"] = [{"item_id": 1001, "item_status": "NORMAL"}]
    base = fixture("product.get_item_base_info.json")
    item = base["response"]["item_list"][0]
    item.update(
        item_id=1001,
        item_name="Áo thun API",
        item_sku="SKU-A",
        item_status="NORMAL",
        has_model=True,
    )
    base["response"]["item_list"] = [item]
    models = fixture("product.get_model_list.json")
    model = models["response"]["model"][0]
    model.update(model_id=2002, model_name="Đỏ", model_sku="SKU-A-RED")
    models["response"]["model"] = [model]
    return {ep.ITEM_LIST: listed, ep.ITEM_BASE_INFO: base, ep.MODEL_LIST: models}


def promotion_answers() -> dict[str, Any]:
    def only_ongoing(list_key: str, entry: dict[str, Any], status_key: str, name: str):
        answer = fixture(name)
        answer["response"]["more"] = False

        def respond(params: Mapping[str, Any], _body: Mapping[str, Any]) -> dict[str, Any]:
            out = copy.deepcopy(answer)
            out["response"][list_key] = [entry] if params[status_key] == "ongoing" else []
            return out

        return respond

    discount = {
        "discount_id": 501,
        "discount_name": "Sale 12.12",
        "status": "ongoing",
        "start_time": CREATED,
        "end_time": CREATED + 86400,
    }
    voucher = {
        "voucher_id": 701,
        "voucher_name": "Giảm 10K",
        "voucher_code": "SHOP10K",
        "reward_type": 1,
        "discount_amount": 10000.0,
        "usage_quantity": 100,
        "current_usage": 7,
        "start_time": CREATED,
        "end_time": CREATED + 86400,
    }
    return {
        ep.DISCOUNT_LIST: only_ongoing(
            "discount_list",
            discount,
            "discount_status",
            "discount.get_discount_list_docschema.json",
        ),
        ep.ADD_ON_DEAL_LIST: only_ongoing(
            "add_on_deal_list",
            {},
            "promotion_status",
            "add_on_deal.get_add_on_deal_list_docschema.json",
        ),
        ep.VOUCHER_LIST: only_ongoing(
            "voucher_list", voucher, "status", "voucher.get_voucher_list_docschema.json"
        ),
        ep.BUNDLE_DEAL_LIST: only_ongoing(
            "bundle_deal_list",
            {},
            "time_status",
            "bundle_deal.get_bundle_deal_list_docschema.json",
        ),
        # Q268: empty here (their mapping: test_sapi_r1_unhoused_r2.py)
        ep.FOLLOW_PRIZE_LIST: only_ongoing(
            "follow_prize_list", {}, "status", "follow_prize.get_follow_prize_list_docschema.json"
        ),
        ep.FLASH_SALE_LIST: {"error": "", "response": {"total_count": 0, "flash_sale_list": []}},
    }


def return_answers(**over: Any) -> dict[str, Any]:
    listed = fixture("returns.get_return_list_docschema.json")
    entry = {
        "return_sn": "2612200000RET1",
        "order_sn": ORDER_SN,
        "status": "ACCEPTED",
        "return_solution": 0,
        "needs_logistics": True,
        "refund_amount": 80000.0,
        "update_time": CREATED + 3600,
        **over,
    }
    listed["response"].update(more=False)
    listed["response"]["return"] = [entry]
    return {ep.RETURN_LIST: listed}


# -- the contract -------------------------------------------------------------------------------


def test_the_double_binds_to_the_real_client_signature():
    assert inspect.signature(FakeShopee.call) == inspect.signature(ShopeeClient.call)
    assert inspect.signature(puller.ShopeeCaller.call).parameters.keys() == (
        inspect.signature(ShopeeClient.call).parameters.keys()
    )


def test_every_endpoint_the_puller_reads_has_its_allowlist_and_no_other():
    assert {shopee_api_endpoint(p) for p in shopee_api.all_endpoints()} == set(SHOPEE_API_SPECS)


def test_every_job_posts_known_shopee_datasets():
    assert set(puller.JOBS) == set(shopee_api.JOB_DATASETS) == set(shopee_api.JOB_ENDPOINTS)
    for datasets in shopee_api.JOB_DATASETS.values():
        for dataset in datasets:
            assert svc.mapping.DATASETS[(SHOPEE, dataset)]


# -- A4: each dataset through the gateway, ranked over the Connector ----------------------------


async def test_orders_land_as_api_lines_and_rank_over_the_connector_line(session):
    shop = await _shop(session)
    ref = ref_of(shop.id)
    await _connector(
        session,
        shop,
        "order_lines",
        [
            {
                "order_ref": ref,
                "line_no": 0,
                "ordered_at": "2026-12-20T09:30:00",
                "status": "in_transit",
                "sku": "SKU-A",
                "qty": 2,
                "original_price": 100000,
                "deal_price": 85000,
                "fee_fixed": 3000,
            }
        ],
    )
    client = FakeShopee(order_answers())
    outcome = await shopee_api.pull(session, shop.id, "orders", client=client, now=NOW)
    assert (outcome.state, outcome.posts, outcome.rows) == ("ok", 1, 1)
    (line,) = await _all(session, ShopeeOrderLine, shop)
    assert (line.source, line.source_version) == ("api", "shopee-api-1")
    assert (line.status, line.deal_price) == ("delivered", Decimal(80000))  # the API replaced
    assert line.seller_subsidy == Decimal(40000)
    assert line.fee_fixed == Decimal(3000)  # the API does not state it: the Connector's stays
    assert line.paid_at is not None


async def test_income_lands_in_order_settlements_and_keeps_what_the_escrow_does_not_state(session):
    shop = await _shop(session)
    ref = ref_of(shop.id)
    await _connector(
        session,
        shop,
        "order_income",
        [{"order_ref": ref, "payout": 60000, "fee_fixed": 7000, "fee_infra": 500}],
    )
    client = FakeShopee(income_answers())
    outcome = await shopee_api.pull(session, shop.id, "income", client=client, now=NOW)
    assert (outcome.state, outcome.rows) == ("ok", 1)
    (settled,) = await _all(session, ShopeeOrderIncome, shop)
    assert settled.source == "api"
    assert (settled.payout, settled.fee_fixed) == (Decimal(61000), Decimal(8000))
    assert (settled.vat_withheld, settled.pit_withheld) == (Decimal(1600), Decimal(800))
    assert settled.fee_infra == Decimal(500)
    # the detail batch is a POST with the order numbers in the body
    (posted,) = [c for c in client.calls if c[0] == ep.ESCROW_DETAIL_BATCH]
    assert posted[2] == {"order_sn_list": [ORDER_SN]}


async def test_an_api_only_order_gets_its_vouchers_split_by_the_api_income(session):
    """Q204 end to end: the API's order line (0 vouchers), then the API's income with the order's
    shop and Shopee vouchers: rule B splits them onto the line."""
    shop = await _shop(session)
    await shopee_api.pull(session, shop.id, "orders", client=FakeShopee(order_answers()), now=NOW)
    client = FakeShopee(income_answers(voucher_from_seller=10000.0, voucher_from_shopee=5000.0))
    outcome = await shopee_api.pull(session, shop.id, "income", client=client, now=NOW)
    assert outcome.state == "ok"
    (line,) = await _all(session, ShopeeOrderLine, shop)
    assert line.source == "api"
    assert (line.shop_voucher_share, line.platform_voucher_share) == (
        Decimal(10000),
        Decimal(5000),
    )


async def test_products_land_in_the_catalogue_over_the_connector_name(session):
    shop = await _shop(session)
    await _connector(
        session,
        shop,
        "item_catalog",
        [{"item_id": "1001", "item_name": "Áo thun cũ", "seller_sku": "SKU-A", "status": "1"}],
    )
    client = FakeShopee(product_answers())
    outcome = await shopee_api.pull(session, shop.id, "products", client=client, now=NOW)
    # the catalogue's item and model, and their item_snapshot rows (D666)
    assert (outcome.state, outcome.rows) == ("ok", 4)
    items = {(i.item_id, i.variation_id): i for i in await _all(session, PlatformItem, shop)}
    assert items[("1001", "")].name == "Áo thun API"
    assert items[("1001", "")].source == "api"
    assert items[("1001", "2002")].seller_sku == "SKU-A-RED"
    # the first pull reads the whole catalogue (no update-time range)
    (listed,) = [c for c in client.calls if c[0] == ep.ITEM_LIST]
    assert "update_time_from" not in (listed[1] or {})


async def test_promotions_land_as_the_programme_snapshot_and_the_voucher_settings(session):
    shop = await _shop(session)
    client = FakeShopee(promotion_answers())
    outcome = await shopee_api.pull(session, shop.id, "promotions", client=client, now=NOW)
    # programmes and vouchers; the empty combo list (D666) posts nothing
    assert (outcome.state, outcome.posts, outcome.rows) == ("ok", 2, 2)
    promos = {
        (p.promo_type, p.program_name): p for p in await _all(session, PlatformPromotion, shop)
    }
    # the programme (Chương Trình Khuyến Mãi) and the voucher, as the gateway codes their types
    assert set(promos) == {("discount", "Sale 12.12"), ("voucher", "Giảm 10K")}
    assert all(p.source == "api" for p in promos.values())


async def test_returns_move_the_status_of_existing_lines_only(session):
    shop = await _shop(session)
    await shopee_api.pull(session, shop.id, "orders", client=FakeShopee(order_answers()), now=NOW)
    outcome = await shopee_api.pull(
        session, shop.id, "returns", client=FakeShopee(return_answers()), now=NOW
    )
    assert outcome.state == "ok"
    (line,) = await _all(session, ShopeeOrderLine, shop)
    assert line.status == "refunded_accepted"
    # a return of an order with no line creates nothing
    other = return_answers(order_sn="2612200099ZZZZ", return_sn="2612200000RET9")
    await shopee_api.pull(session, shop.id, "returns", client=FakeShopee(other), now=NOW)
    assert len(await _all(session, ShopeeOrderLine, shop)) == 1


async def test_raw_copies_keep_no_order_number(session):
    shop = await _shop(session)
    await shopee_api.pull(session, shop.id, "orders", client=FakeShopee(order_answers()), now=NOW)
    await shopee_api.pull(session, shop.id, "income", client=FakeShopee(income_answers()), now=NOW)
    raws = await _all(session, IngestRawPayload, shop)
    assert {r.source for r in raws} == {"api"}
    assert ORDER_SN not in json.dumps([r.payload for r in raws], default=str)


# -- G-NOBLOCK, budget, cursor ------------------------------------------------------------------


async def test_a_shopee_error_ends_the_job_with_a_logged_state_never_raises(session, caplog):
    shop = await _shop(session)
    client = FakeShopee({ep.ESCROW_LIST: ShopeeError("error_auth", "refused")})
    with caplog.at_level("INFO", logger=puller.__name__):
        outcome = await shopee_api.pull(session, shop.id, "income", client=client, now=NOW)
    assert (outcome.state, outcome.error, outcome.posts) == ("shopee_error", "error_auth", 0)
    assert any(r.message == "shopee_api_pull" for r in caplog.records)


async def test_no_order_ref_key_skips_the_order_jobs_without_a_call(session, monkeypatch):
    monkeypatch.setenv(order_ref.ENV_MASTER, "short")
    shop = await _shop(session)
    client = FakeShopee(order_answers())
    outcome = await shopee_api.pull(session, shop.id, "orders", client=client, now=NOW)
    assert (outcome.state, client.calls) == ("no_order_ref_key", [])


async def test_a_refused_post_is_a_state_not_an_exception(session):
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)  # no consent
    client = FakeShopee(product_answers())
    outcome = await shopee_api.pull(session, shop.id, "products", client=client, now=NOW)
    assert (outcome.state, outcome.error) == ("rejected", "consent_required")


async def test_the_call_budget_stops_the_job_and_posts_it_incomplete(session):
    shop = await _shop(session)
    answers = product_answers()
    base = answers[ep.ITEM_BASE_INFO]["response"]["item_list"]
    base.append({**base[0], "item_id": 1002, "item_name": "Quần"})
    answers[ep.ITEM_LIST]["response"]["item"].append({"item_id": 1002, "item_status": "NORMAL"})
    client = FakeShopee(answers)
    # item list, base info, the first item's models: the second item's models wait
    outcome = await shopee_api.pull(session, shop.id, "products", client=client, now=NOW, budget=3)
    assert (outcome.state, outcome.calls) == ("partial", 3)
    # two items and the first item's model, in the catalogue and in item_snapshot (D666)
    assert outcome.rows == 6
    raws = await _all(session, IngestRawPayload, shop)
    assert sorted(r.dataset for r in raws) == ["item_catalog", "item_snapshot"]
    assert all(r.payload["complete"] is False for r in raws)


async def test_the_next_pull_starts_15_minutes_before_the_last_api_post(session):
    shop = await _shop(session)
    await shopee_api.pull(session, shop.id, "income", client=FakeShopee(income_answers()), now=NOW)
    later = NOW + timedelta(hours=1)
    client = FakeShopee(income_answers(escrow_amount=62000.0))
    await shopee_api.pull(session, shop.id, "income", client=client, now=later)
    (listed,) = [c for c in client.calls if c[0] == ep.ESCROW_LIST]
    assert listed[1]["release_time_from"] == int((NOW - timedelta(minutes=15)).timestamp())
    assert listed[1]["release_time_to"] == int(later.timestamp())
