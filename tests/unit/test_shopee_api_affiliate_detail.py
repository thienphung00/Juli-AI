"""SAPI-R2-affiliate-detail (D639, spec G-1218-shopee-api v3 §6.3 affiliate row, §6.5): the AMS
conversion report, product and affiliate (KOL) performance and the targeted campaign list,
through the gateway's existing Connector datasets, ``source="api"``, app ``ams``.

- conversions -> ``affiliate_order_lines`` (``affiliate_lines``) on the Connector's basis: the
  day is the order's placed time, ``valid`` is the platform's validation, the order number
  leaves only as the shop's keyed ``order_ref``; no buyer field, no affiliate name;
- product / KOL performance -> ``affiliate_product_period`` / ``affiliate_partner_period``, one
  post per Vietnam day (the shop rows' days); affiliate ids kept, names dropped;
- the campaign list -> ``affiliate_shop_campaigns``, a snapshot of the capture day;
- the conversion window ends on Shopee's latest data date (a later end is refused).

Answers come from Shopee's API reference schema (``*_docschema.json``; the sandbox has no AMS
data, Q250) with test values on top; the client double is bound to ``ShopeeClient.call``.
"""

from __future__ import annotations

import copy
import json
import uuid
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from juli_backend.ingest.adapters import shopee_api
from juli_backend.ingest.adapters.shopee_api import endpoints as ep
from juli_backend.ingest.adapters.shopee_api.affiliate import (
    CONVERSION_DAYS,
    conversion_window,
    map_campaigns,
    map_conversions,
    map_partner_page,
    map_product_page,
    report_time,
)
from juli_backend.integrations.shopee import ShopeeError
from juli_backend.integrations.shopee.client import ShopeeResponse
from juli_backend.models.platform_data import PlatformPeriodMetric
from juli_backend.models.shopee_profit import ShopeeAffiliateLine
from juli_backend.services.ingest import order_ref
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.ingest.schemas import (
    ShopeeAffiliateOrderLineRow,
    ShopeeAffiliatePartnerPeriodRow,
    ShopeeAffiliateProductPeriodRow,
    ShopeeAffiliateShopCampaignRow,
)
from juli_backend.services.privacy.payload_allowlist import SHOPEE, allowlist_payload
from tests.support.builders import make_tenant
from tests.support.consent import grant_service_consent

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "shopee_api"
NOW = datetime(2026, 12, 21, 3, 0, tzinfo=UTC)  # 10:00 Vietnam
LATEST = date(2026, 12, 20)
VN = timezone(timedelta(hours=7))
MASTER = "test-order-ref-master-key-0123456789"
ORDER_SN = "FIXTUREORDER1"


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


def kept(call: str, answer: dict[str, Any]) -> dict[str, Any]:
    """The answer as the mapper sees it: after the endpoint's allowlist."""
    return allowlist_payload(SHOPEE, f"api.ams.{call}", answer)["response"]


def conversions(**order_over: Any) -> dict[str, Any]:
    answer = fixture("ams.get_conversion_report_docschema.json")
    answer["response"]["list"][0].update(order_over)
    return answer


def ref_of(shop_id: uuid.UUID, order_sn: str = ORDER_SN) -> str:
    return order_ref.order_ref(order_sn, order_ref.shop_key(MASTER.encode(), shop_id))


def plain_ref(order_sn: str) -> str:
    return order_ref.order_ref(order_sn, b"k" * 32)


def performance(name: str, day: date, **over: Any) -> dict[str, Any]:
    answer = fixture(name)
    ymd = day.strftime("%Y%m%d")
    answer["response"]["fetched_date_range"] = f"{ymd}-{ymd}"
    answer["response"].update(over)
    return answer


def shop_day(day: date) -> dict[str, Any]:
    answer = fixture("ams.get_shop_performance_docschema.json")
    ymd = day.strftime("%Y%m%d")
    answer["response"].update(
        sales="1250000",
        gross_item_sold=11,
        orders=9,
        clicks=340,
        est_commission="62500",
        roi="20",
        total_buyers=8,
        new_buyers=5,
        fetched_date_range=f"{ymd}-{ymd}",
    )
    return answer


def marker(last: str = "2026-12-20") -> dict[str, Any]:
    answer = fixture("ams.get_performance_data_update_time_docschema.json")
    answer["response"]["last_report_date"] = last
    return answer


class FakeShopee:
    """Every AMS read the affiliate pull makes; per-path overrides (an answer, a callable of the
    params, or an exception). Bound to the real ``ShopeeClient.call``."""

    def __init__(self, last: str = "2026-12-20", **over: Any) -> None:
        self.last = last
        self.over = over
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call(
        self,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        body: Mapping[str, Any] | None = None,
    ) -> ShopeeResponse:
        params = dict(params or {})
        self.calls.append((path, params))
        name = path.rsplit("/", 1)[-1]
        if name in self.over:
            answer = self.over[name]
            if isinstance(answer, Exception):
                raise answer
            if callable(answer):
                answer = answer(params)
        elif path == ep.AMS_DATA_UPDATE_TIME:
            answer = marker(self.last)
        elif path == ep.AMS_SHOP_PERFORMANCE:
            answer = shop_day(datetime.strptime(params["start_date"], "%Y%m%d").date())
        elif path in (ep.AMS_PRODUCT_PERFORMANCE, ep.AMS_AFFILIATE_PERFORMANCE):
            day = datetime.strptime(params["start_date"], "%Y%m%d").date()
            answer = performance(f"ams.{name}_docschema.json", day)
        elif path == ep.AMS_CONVERSION_REPORT:
            answer = conversions()
        elif path == ep.AMS_TARGETED_CAMPAIGN_LIST:
            answer = fixture("ams.get_targeted_campaign_list_docschema.json")
        else:
            raise AssertionError(path)
        return ShopeeResponse(body=copy.deepcopy(answer), request_id="req")

    def asked(self, path: str) -> list[dict[str, Any]]:
        return [p for called, p in self.calls if called == path]


async def _shop(session):
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await grant_service_consent(session, shop.id)
    return shop


async def _all(session, model, shop):
    stmt = select(model).where(model.shop_id == shop.id).execution_options(populate_existing=True)
    return list((await session.execute(stmt)).scalars())


# -- A6: the windows ------------------------------------------------------------------------


def test_the_conversion_window_ends_on_the_last_second_of_the_latest_data_date():
    window = conversion_window(LATEST)
    assert window.last == LATEST
    assert window.first == LATEST - timedelta(days=CONVERSION_DAYS - 1)
    assert datetime.fromtimestamp(window.end, VN) == datetime(2026, 12, 20, 23, 59, 59, tzinfo=VN)
    assert datetime.fromtimestamp(window.start, VN) == datetime(2026, 11, 21, 0, 0, tzinfo=VN)


def test_the_conversion_window_stays_inside_the_gateway_and_shopee_limits():
    window = conversion_window(LATEST)
    # one post per window: the gateway takes at most 31 days, Shopee at most three months
    assert (window.last - window.first).days + 1 == CONVERSION_DAYS <= 31
    # never past the data date, so never "place_order_time_end too late" (sandbox 2026-12-19)
    assert window.end < int(datetime(2026, 12, 21, tzinfo=VN).timestamp())


def test_the_report_time_is_seller_centre_wall_clock():
    assert report_time("2025/8/10 15:36:22") == "2025-08-10T15:36:22"
    assert report_time("2026/12/10 9:05:07") == "2026-12-10T09:05:07"
    assert report_time("") is None
    assert report_time("--") is None
    assert report_time(None) is None


# -- A1: the conversion report -> affiliate_order_lines --------------------------------------


def test_a_conversion_maps_to_the_connector_order_line_fields():
    mapped = map_conversions(kept("get_conversion_report", conversions())["list"], plain_ref)
    assert mapped.incomplete == 0
    [row] = mapped.rows
    parsed = ShopeeAffiliateOrderLineRow.model_validate(row)
    assert parsed.order_ref == plain_ref(ORDER_SN)
    assert (parsed.item_id, parsed.model_id, parsed.line_no) == ("2000000001", "3000000001", 0)
    assert parsed.ordered_at == datetime(2026, 12, 10, 9, 5, 7)
    assert parsed.completed_at == datetime(2026, 12, 14, 18, 0)
    assert parsed.conversion_at == datetime(2026, 12, 15, 8, 30)
    assert parsed.valid is True
    assert (parsed.price, parsed.qty, parsed.order_value) == (
        Decimal(150000),
        Decimal(1),
        Decimal(150000),
    )
    assert (parsed.refund_amount, parsed.cost) == (Decimal(0), Decimal(15000))
    assert parsed.order_status == "Completed"
    assert (parsed.campaign_type, parsed.campaign_partner) == (
        "Seller Open Campaign",
        "partner.fixture",
    )
    assert (parsed.mcn, parsed.order_kind, parsed.channel) == (
        "mcn.fixture",
        "Direct Order",
        "Shopeevideo",
    )


def test_a_conversion_row_carries_no_order_number_buyer_or_affiliate_name():
    mapped = map_conversions(kept("get_conversion_report", conversions())["list"], plain_ref)
    text = json.dumps(mapped.rows)
    assert ORDER_SN not in text
    assert "PII-MARKER" not in text
    # the creator's handle is dropped with the name (spec §6.5, Q251)
    assert "affiliate_account" not in mapped.rows[0]


@pytest.mark.parametrize(
    ("verified", "valid"),
    [("Valid", True), ("Verified", True), ("Invalid", False), ("Unverified", None), (None, None)],
)
def test_valid_is_the_platform_validation_and_unknown_stays_absent(verified, valid):
    mapped = map_conversions(
        kept("get_conversion_report", conversions(verified_status=verified))["list"], plain_ref
    )
    assert mapped.rows[0].get("valid") is valid


def test_an_order_without_number_or_placed_time_is_counted_never_posted():
    answer = conversions()
    good = answer["response"]["list"][0]
    answer["response"]["list"] = [
        {**good, "order_sn": ""},
        {**good, "order_sn": "FIXTUREORDER2", "place_order_time": ""},
    ]
    mapped = map_conversions(kept("get_conversion_report", answer)["list"], plain_ref)
    assert (mapped.rows, mapped.incomplete) == ([], 2)


def test_twin_lines_get_their_place_and_a_repeated_order_is_read_once():
    """Shape probe (affiliate_lines): ``line_no`` 0 and 1 both occur; an order may repeat on two
    pages."""
    answer = conversions()
    order = answer["response"]["list"][0]
    order["items"] = [order["items"][0], copy.deepcopy(order["items"][0])]
    answer["response"]["list"] = [order, copy.deepcopy(order)]
    rows = map_conversions(kept("get_conversion_report", answer)["list"], plain_ref).rows
    assert [r["line_no"] for r in rows] == [0, 1]


def test_unstated_money_stays_absent_never_0():
    """Shape probe: ``qty`` 0 occurs, ``refund_amount`` is null on 14 %."""
    answer = conversions(linked_mcn="")
    item = answer["response"]["list"][0]["items"][0]
    item.update(qty=0, refund_amount=None, item_brand_commission="--")
    [row] = map_conversions(kept("get_conversion_report", answer)["list"], plain_ref).rows
    assert row["qty"] == 0
    assert "refund_amount" not in row and "cost" not in row
    assert "mcn" not in row


@pytest.mark.parametrize(
    ("model_id", "expected"),
    [(0, "0"), (3000000001, "3000000001"), ("42", "42"), (None, ""), (-1, ""), ("4a", "")],
)
def test_the_model_id_is_keyed_exactly_as_the_connector_keys_it(model_id, expected):
    """Verifier R-A: the Connector's ``digits`` keeps a model id of 0 as "0"
    (``affiliate-map.ts``); the model is part of the ``affiliate_lines`` key."""
    answer = conversions()
    answer["response"]["list"][0]["items"][0]["model_id"] = model_id
    [row] = map_conversions(kept("get_conversion_report", answer)["list"], plain_ref).rows
    assert ShopeeAffiliateOrderLineRow.model_validate(row).model_id == expected


def test_the_order_status_is_passed_as_the_platform_states_it():
    """Shape probe: the Connector's statuses are COMPLETED / CANCEL / PAID / UNPAID; the API's
    are Completed / Cancelled / Pending / Unpaid. The readers classify by words (``status_of``),
    so the text is passed, not translated."""
    for status in ("Completed", "Cancelled", "Pending", "Unpaid"):
        answer = conversions(order_status=status)
        [row] = map_conversions(kept("get_conversion_report", answer)["list"], plain_ref).rows
        assert row["order_status"] == status


# -- A2: product and affiliate performance ----------------------------------------------------


def test_a_product_page_maps_to_the_connector_product_row():
    answer = performance("ams.get_product_performance_docschema.json", LATEST)
    rows = map_product_page(kept("get_product_performance", answer), LATEST)
    assert rows is not None
    [row] = rows
    parsed = ShopeeAffiliateProductPeriodRow.model_validate(row)
    assert parsed.item_id == "2000000001"
    assert (parsed.sales, parsed.units, parsed.orders, parsed.clicks) == (
        Decimal(300000),
        Decimal(2),
        Decimal(2),
        Decimal(40),
    )
    assert (parsed.buyers, parsed.new_buyers) == (Decimal(2), Decimal(1))
    assert (parsed.est_commission, parsed.roi) == (Decimal(30000), Decimal(10))
    assert "PII-MARKER" not in json.dumps(rows)


def test_a_partner_page_keeps_the_affiliate_id_and_drops_the_names():
    answer = performance("ams.get_affiliate_performance_docschema.json", LATEST)
    rows = map_partner_page(kept("get_affiliate_performance", answer), LATEST)
    assert rows is not None
    [row] = rows
    parsed = ShopeeAffiliatePartnerPeriodRow.model_validate(row)
    assert parsed.affiliate_id == "1000000001"
    assert parsed.account is None
    assert (parsed.sales, parsed.units, parsed.est_commission) == (
        Decimal(300000),
        Decimal(2),
        Decimal(30000),
    )
    assert "PII-MARKER" not in json.dumps(rows)


def test_a_shifted_performance_range_is_never_posted_as_the_day_asked():
    shifted = performance(
        "ams.get_product_performance_docschema.json",
        LATEST,
        fetched_date_range="20261219-20261219",
    )
    assert map_product_page(kept("get_product_performance", shifted), LATEST) is None
    assert map_partner_page(kept("get_affiliate_performance", shifted), LATEST) is None


def test_a_missing_id_a_dash_roi_or_an_impossible_roi_is_left_out():
    answer = performance("ams.get_product_performance_docschema.json", LATEST)
    good = answer["response"]["list"][0]
    answer["response"]["list"] = [
        {**good, "item_id": 0},
        {**good, "roi": "--"},
        {**good, "item_id": 2000000002, "roi": "1000000"},
    ]
    rows = map_product_page(kept("get_product_performance", answer), LATEST)
    assert rows is not None
    assert [r["item_id"] for r in rows] == ["2000000001", "2000000002"]
    assert all("roi" not in r for r in rows)


# -- A3: the campaign list --------------------------------------------------------------------


def test_a_targeted_campaign_maps_to_the_connector_campaign_row():
    answer = fixture("ams.get_targeted_campaign_list_docschema.json")
    [row] = map_campaigns(kept("get_targeted_campaign_list", answer)["campaign_list"])
    parsed = ShopeeAffiliateShopCampaignRow.model_validate(row)
    assert (parsed.campaign_id, parsed.campaign_name, parsed.status) == (
        "5000000001",
        "Fixture campaign",
        "Ongoing",
    )
    assert parsed.starts_on == date(2026, 12, 12)
    assert parsed.ends_on is None  # 2999-12-31 is Shopee's "no limit"
    assert parsed.commission_rate == Decimal("0.1")  # 10.0 means 10 %
    assert "PII-MARKER" not in json.dumps(row)


def test_a_rate_range_is_kept_as_numbers_and_no_single_rate_is_invented():
    answer = fixture("ams.get_targeted_campaign_list_docschema.json")
    answer["response"]["campaign_list"][0].update(
        min_rate=5.0, max_rate=12.5, period_end_time=1798736399, campaign_name=""
    )
    [row] = map_campaigns(kept("get_targeted_campaign_list", answer)["campaign_list"])
    parsed = ShopeeAffiliateShopCampaignRow.model_validate(row)
    assert parsed.commission_rate is None
    assert parsed.extra == {"min_rate": 0.05, "max_rate": 0.125}
    assert parsed.ends_on == date(2026, 12, 31)
    assert parsed.campaign_name == "Chiến dịch 5000000001"


# -- through the gateway ----------------------------------------------------------------------


async def test_the_affiliate_pull_lands_conversions_in_affiliate_lines(session):
    shop = await _shop(session)
    client = FakeShopee()
    outcome = await shopee_api.pull(session, shop.id, "affiliate", client=client, now=NOW)
    assert outcome.state == "ok", outcome
    [line] = await _all(session, ShopeeAffiliateLine, shop)
    assert line.order_ref == ref_of(shop.id)
    assert (line.source, line.source_rank) == ("api", 4)
    assert line.day == date(2026, 12, 10)  # the placed day, Vietnam
    assert line.valid is True
    assert line.commission == Decimal(15000)
    assert line.kol_key is None  # no handle from the API (Q251)
    # the request: the window ending on the data date, the widest page Shopee allows
    [asked] = client.asked(ep.AMS_CONVERSION_REPORT)
    window = conversion_window(LATEST)
    assert asked == {
        "page_no": 1,
        "page_size": 500,
        "place_order_time_start": window.start,
        "place_order_time_end": window.end,
    }


async def test_the_affiliate_pull_lands_product_partner_and_campaign_rows(session):
    shop = await _shop(session)
    client = FakeShopee()
    await shopee_api.pull(session, shop.id, "affiliate", client=client, now=NOW)
    by_dataset: dict[str, list[PlatformPeriodMetric]] = {}
    for m in await _all(session, PlatformPeriodMetric, shop):
        by_dataset.setdefault(m.dataset, []).append(m)
    products = by_dataset["affiliate_product_period"]
    assert {m.period_start for m in products} == {LATEST - timedelta(days=n) for n in range(7)}
    assert all(m.source == "api" and m.item_id == "2000000001" for m in products)
    partners = by_dataset["affiliate_partner_period"]
    assert len(partners) == 7 and all(m.segment and m.source == "api" for m in partners)
    [campaign] = by_dataset["affiliate_shop_campaigns"]
    assert (campaign.platform_source, campaign.period_start) == (
        "Fixture campaign",
        LATEST + timedelta(days=1),
    )
    assert len(by_dataset["affiliate_shop_period"]) == 7
    # the performance requests mirror the shop rows: Day / PlacedOrder / AllChannel, 20 a page
    assert client.asked(ep.AMS_PRODUCT_PERFORMANCE)[-1] == {
        "period_type": "Day",
        "start_date": "20261220",
        "end_date": "20261220",
        "order_type": "PlacedOrder",
        "channel": "AllChannel",
        "page_no": 1,
        "page_size": 20,
    }
    assert client.asked(ep.AMS_TARGETED_CAMPAIGN_LIST) == [{"page_no": 1, "page_size": 100}]


async def test_the_calls_of_one_first_pull_are_counted(session):
    """G-SPEED: a first pull of a shop with one page of each read is 1 + 7 + 1 + 1 + 7 + 7."""
    shop = await _shop(session)
    outcome = await shopee_api.pull(session, shop.id, "affiliate", client=FakeShopee(), now=NOW)
    assert outcome.calls == 24


async def test_pages_are_followed_until_shopee_says_no_more(session):
    shop = await _shop(session)

    def conversion_page(params: dict[str, Any]) -> dict[str, Any]:
        answer = conversions(order_sn=f"FIXTUREORDER{params['page_no']}")
        answer["response"]["has_more"] = params["page_no"] < 3
        return answer

    def product_page(params: dict[str, Any]) -> dict[str, Any]:
        day = datetime.strptime(params["start_date"], "%Y%m%d").date()
        answer = performance("ams.get_product_performance_docschema.json", day)
        answer["response"]["list"][0]["item_id"] = 2000000000 + params["page_no"]
        answer["response"]["has_more"] = params["page_no"] < 2
        return answer

    def campaign_page(params: dict[str, Any]) -> dict[str, Any]:
        answer = fixture("ams.get_targeted_campaign_list_docschema.json")
        answer["response"]["total_count"] = 2
        answer["response"]["campaign_list"][0]["campaign_id"] = 5000000000 + params["page_no"]
        return answer

    client = FakeShopee(
        get_conversion_report=conversion_page,
        get_product_performance=product_page,
        get_targeted_campaign_list=campaign_page,
    )
    outcome = await shopee_api.pull(session, shop.id, "affiliate", client=client, now=NOW)
    assert outcome.state == "ok"
    assert [p["page_no"] for p in client.asked(ep.AMS_CONVERSION_REPORT)] == [1, 2, 3]
    assert len(await _all(session, ShopeeAffiliateLine, shop)) == 3
    assert [p["page_no"] for p in client.asked(ep.AMS_TARGETED_CAMPAIGN_LIST)] == [1, 2]
    latest_products = [
        m
        for m in await _all(session, PlatformPeriodMetric, shop)
        if m.dataset == "affiliate_product_period" and m.period_start == LATEST
    ]
    assert {m.item_id for m in latest_products} == {"2000000001", "2000000002"}


async def test_the_conversion_pages_stop_at_shopees_10000_row_ceiling(session):
    shop = await _shop(session)

    def endless(params: dict[str, Any]) -> dict[str, Any]:
        answer = conversions(order_sn=f"FIXTUREORDER{params['page_no']}")
        answer["response"]["has_more"] = True
        return answer

    client = FakeShopee(get_conversion_report=endless)
    outcome = await shopee_api.pull(session, shop.id, "affiliate", client=client, now=NOW)
    asked = client.asked(ep.AMS_CONVERSION_REPORT)
    assert len(asked) == 20 and asked[-1]["page_no"] * asked[-1]["page_size"] == 10000
    assert outcome.state == "partial"


async def test_a_refused_detail_read_is_counted_and_the_rest_still_lands(session):
    """G-NOBLOCK: Shopee refusing one detail read (e.g. the AMS terms not yet accepted for the
    campaign list) never drops the shop totals or the other reads."""
    shop = await _shop(session)
    refused = ShopeeError("error_business", "terms", "req")
    client = FakeShopee(get_targeted_campaign_list=refused)
    outcome = await shopee_api.pull(session, shop.id, "affiliate", client=client, now=NOW)
    assert outcome.state == "partial"
    assert outcome.left_out == {"refused_reads": 1}
    datasets = {m.dataset for m in await _all(session, PlatformPeriodMetric, shop)}
    assert "affiliate_shop_campaigns" not in datasets
    assert {"affiliate_shop_period", "affiliate_product_period"} <= datasets
    assert await _all(session, ShopeeAffiliateLine, shop)


async def test_no_order_ref_key_skips_the_conversions_only(session, monkeypatch):
    monkeypatch.setenv(order_ref.ENV_MASTER, "short")
    shop = await _shop(session)
    client = FakeShopee()
    outcome = await shopee_api.pull(session, shop.id, "affiliate", client=client, now=NOW)
    assert client.asked(ep.AMS_CONVERSION_REPORT) == []
    assert outcome.left_out == {"no_order_ref_key": 1}
    assert outcome.state == "partial"
    assert not await _all(session, ShopeeAffiliateLine, shop)
    assert len(client.asked(ep.AMS_SHOP_PERFORMANCE)) == 7


async def test_a_shifted_detail_day_is_counted_and_not_posted(session):
    shop = await _shop(session)

    def product_page(params: dict[str, Any]) -> dict[str, Any]:
        day = datetime.strptime(params["start_date"], "%Y%m%d").date()
        answer = performance("ams.get_product_performance_docschema.json", day)
        if day == LATEST:
            answer["response"]["fetched_date_range"] = "20261219-20261219"
        return answer

    client = FakeShopee(get_product_performance=product_page)
    outcome = await shopee_api.pull(session, shop.id, "affiliate", client=client, now=NOW)
    assert outcome.left_out == {"shifted_detail_days": 1}
    products = [
        m
        for m in await _all(session, PlatformPeriodMetric, shop)
        if m.dataset == "affiliate_product_period"
    ]
    assert LATEST not in {m.period_start for m in products}


async def test_an_api_conversion_ranks_over_the_connector_line_and_keeps_its_handle(session):
    """API 4 > extension 3; a field the API does not state (the creator's handle) keeps the
    Connector's value: a NULL never clears."""
    from juli_backend.services import ingest as svc

    shop = await _shop(session)
    connector_row = {
        "order_ref": ref_of(shop.id),
        "item_id": "2000000001",
        "model_id": "3000000001",
        "ordered_at": "2026-12-10T09:05:07",
        "order_status": "COMPLETED",
        "cost": 14000,
        "affiliate_account": "creator.handle",
    }
    await svc.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset="affiliate_order_lines",
        body=svc.IngestBody.model_validate(
            {
                "source": "extension",
                "source_version": "0.3.38",
                "captured_at": (NOW - timedelta(hours=2)).isoformat(),
                "period": {"start": "2026-12-10", "end": "2026-12-10", "granularity": "period"},
                "rows": [connector_row],
                "complete": True,
            }
        ),
        token_id=None,
        now=(NOW - timedelta(hours=2)).replace(tzinfo=None),
    )
    await shopee_api.pull(session, shop.id, "affiliate", client=FakeShopee(), now=NOW)
    [line] = await _all(session, ShopeeAffiliateLine, shop)
    assert (line.source, line.commission, line.status) == ("api", Decimal(15000), "Completed")
    assert line.kol_handle == "creator.handle"


async def test_a_model_0_line_from_both_sources_is_one_stored_line(session):
    """Verifier R-A: the Connector posts model 0 as "0"; the API line of the same order, item and
    model must land on the same ``affiliate_lines`` key (the real writer's upsert), not twice."""
    from juli_backend.services import ingest as svc

    shop = await _shop(session)
    connector_row = {
        "order_ref": ref_of(shop.id),
        "item_id": "2000000001",
        "model_id": "0",
        "ordered_at": "2026-12-10T09:05:07",
    }
    await svc.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset="affiliate_order_lines",
        body=svc.IngestBody.model_validate(
            {
                "source": "extension",
                "source_version": "0.3.38",
                "captured_at": (NOW - timedelta(hours=2)).isoformat(),
                "period": {"start": "2026-12-10", "end": "2026-12-10", "granularity": "period"},
                "rows": [connector_row],
                "complete": True,
            }
        ),
        token_id=None,
        now=(NOW - timedelta(hours=2)).replace(tzinfo=None),
    )
    answer = conversions()
    answer["response"]["list"][0]["items"][0]["model_id"] = 0
    api_row = map_conversions(
        kept("get_conversion_report", answer)["list"], lambda sn: ref_of(shop.id, sn)
    ).rows[0]
    assert (
        ShopeeAffiliateOrderLineRow.model_validate(api_row).key()
        == ShopeeAffiliateOrderLineRow.model_validate(connector_row).key()
    )
    client = FakeShopee(get_conversion_report=answer)
    await shopee_api.pull(session, shop.id, "affiliate", client=client, now=NOW)
    [line] = await _all(session, ShopeeAffiliateLine, shop)
    assert (line.variation_id, line.source) == ("0", "api")


async def test_a_refused_product_read_still_runs_the_kol_read_and_logs_its_code(session, caplog):
    """Verifier N1 + N2: each detail read is refused on its own; the refusal is logged with the
    read and Shopee's code; the outcome is partial."""
    shop = await _shop(session)
    refused = ShopeeError("error_permission", "no", "req")
    client = FakeShopee(get_product_performance=refused)
    with caplog.at_level("WARNING"):
        outcome = await shopee_api.pull(session, shop.id, "affiliate", client=client, now=NOW)
    assert outcome.state == "partial"
    assert outcome.left_out == {"refused_reads": 1}
    assert len(client.asked(ep.AMS_PRODUCT_PERFORMANCE)) == 1  # its later days are skipped
    assert len(client.asked(ep.AMS_AFFILIATE_PERFORMANCE)) == 7
    datasets = {m.dataset for m in await _all(session, PlatformPeriodMetric, shop)}
    assert "affiliate_partner_period" in datasets
    assert "affiliate_product_period" not in datasets
    [record] = [r for r in caplog.records if r.getMessage() == "shopee_api_refused_read"]
    assert (record.read, record.shopee_error) == (
        "api.ams.get_product_performance",
        "error_permission",
    )


async def test_a_refusal_on_a_later_conversion_page_keeps_the_pages_read(session):
    """Verifier N2: page 2 refused; page 1's lines are still posted, marked incomplete."""
    shop = await _shop(session)

    def pages(params: dict[str, Any]) -> dict[str, Any]:
        if params["page_no"] == 2:
            raise ShopeeError("error_server", "busy", "req")
        answer = conversions(order_sn="FIXTUREORDER1")
        answer["response"]["has_more"] = True
        return answer

    client = FakeShopee(get_conversion_report=pages)
    outcome = await shopee_api.pull(session, shop.id, "affiliate", client=client, now=NOW)
    assert [p["page_no"] for p in client.asked(ep.AMS_CONVERSION_REPORT)] == [1, 2]
    assert (outcome.state, outcome.left_out) == ("partial", {"refused_reads": 1})
    [line] = await _all(session, ShopeeAffiliateLine, shop)
    assert line.order_ref == ref_of(shop.id)
