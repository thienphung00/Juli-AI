"""SAPI-R2 affiliate, Q209 owner A: the shop's affiliate totals per day through the gateway's
``affiliate_shop_period`` dataset (``platform_period_metrics``, stream ``affiliate``),
``source="api"``, app ``ams``. The detail reads of the same pull (conversions, product / KOL
performance, campaign list; D639) are ``test_shopee_api_affiliate_detail.py``: here they answer
empty lists, so only the shop rows are posted.

Answers come from Shopee's API reference schema (``*_docschema.json``: the sandbox grant had not
accepted the AMS terms) with test values on top; the client double is bound to
``ShopeeClient.call``.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from juli_backend.ingest.adapters import shopee_api
from juli_backend.ingest.adapters.shopee_api import endpoints as ep
from juli_backend.ingest.adapters.shopee_api.affiliate import (
    affiliate_days,
    map_shop_day,
    parse_report_date,
)
from juli_backend.integrations.shopee.client import ShopeeResponse
from juli_backend.models.ingest import IngestRawPayload
from juli_backend.models.platform_data import PlatformPeriodMetric
from juli_backend.services.ingest import order_ref
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.ingest.schemas import ShopeeAffiliateShopPeriodRow
from juli_backend.services.privacy.payload_allowlist import SHOPEE, allowlist_payload
from tests.support.builders import make_tenant
from tests.support.consent import grant_service_consent

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "shopee_api"
NOW = datetime(2026, 12, 21, 3, 0, tzinfo=UTC)  # 10:00 Vietnam
LATEST = date(2026, 12, 20)


@pytest.fixture(autouse=True)
def generous_gate():
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


@pytest.fixture(autouse=True)
def master(monkeypatch):
    monkeypatch.setenv(order_ref.ENV_MASTER, "test-order-ref-master-key-0123456789")


#: the detail reads answer empty lists (D639; their mapping is the detail module's subject)
EMPTY_DETAIL: dict[str, dict[str, Any]] = {
    ep.AMS_CONVERSION_REPORT: {"list": [], "has_more": False, "total_count": 0},
    ep.AMS_TARGETED_CAMPAIGN_LIST: {"campaign_list": [], "total_count": 0},
}


def fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text("utf-8"))


def marker(last: str = "2026-12-20") -> dict[str, Any]:
    answer = fixture("ams.get_performance_data_update_time_docschema.json")
    answer["response"]["last_report_date"] = last
    return answer


def shop_day(day: date, **over: Any) -> dict[str, Any]:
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
    answer["response"].update(over)
    return answer


class FakeShopee:
    """Answers the marker once and the shop performance per ``start_date``."""

    def __init__(self, last: str = "2026-12-20", days: Mapping[str, dict] | None = None) -> None:
        self.last = last
        self.days = dict(days or {})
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
        if path == ep.AMS_DATA_UPDATE_TIME:
            return ShopeeResponse(body=marker(self.last), request_id="req")
        if path in EMPTY_DETAIL:
            return ShopeeResponse(
                body={"error": "", "response": EMPTY_DETAIL[path]}, request_id="r"
            )
        if path in (ep.AMS_PRODUCT_PERFORMANCE, ep.AMS_AFFILIATE_PERFORMANCE):
            ymd = params["start_date"]
            empty = {"list": [], "has_more": False, "fetched_date_range": f"{ymd}-{ymd}"}
            return ShopeeResponse(body={"error": "", "response": empty}, request_id="r")
        assert path == ep.AMS_SHOP_PERFORMANCE, path
        day = datetime.strptime(params["start_date"], "%Y%m%d").date()
        answer = self.days.get(params["start_date"]) or shop_day(day)
        return ShopeeResponse(body=copy.deepcopy(answer), request_id="req")


async def _shop(session):
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await grant_service_consent(session, shop.id)
    return shop


async def _rows(session, shop) -> list[PlatformPeriodMetric]:
    stmt = (
        select(PlatformPeriodMetric)
        .where(PlatformPeriodMetric.shop_id == shop.id)
        .execution_options(populate_existing=True)
    )
    return list((await session.execute(stmt)).scalars())


# -- days -----------------------------------------------------------------------------------


def test_the_report_date_is_year_month_day():
    assert parse_report_date("2026-12-20") == LATEST
    assert parse_report_date("20-12-2026") is None
    assert parse_report_date(None) is None


def test_the_first_pull_reads_the_seven_days_up_to_the_latest_data_date():
    assert affiliate_days(None, LATEST) == [LATEST - timedelta(days=n) for n in range(6, -1, -1)]


def test_a_later_pull_reads_from_the_last_post_day_and_never_more_than_seven():
    assert affiliate_days(date(2026, 12, 18), LATEST) == [
        date(2026, 12, 18),
        date(2026, 12, 19),
        LATEST,
    ]
    assert affiliate_days(date(2026, 11, 1), LATEST)[0] == LATEST - timedelta(days=6)
    # Shopee has nothing newer than the last post: the latest day is read again (late updates)
    assert affiliate_days(date(2026, 12, 21), LATEST) == [LATEST]


# -- mapper ---------------------------------------------------------------------------------


def test_a_shop_day_maps_to_the_connector_row_fields():
    kept = allowlist_payload(SHOPEE, "api.ams.get_shop_performance", shop_day(LATEST))
    row = map_shop_day(kept["response"], LATEST)
    assert row is not None
    parsed = ShopeeAffiliateShopPeriodRow.model_validate(row)
    assert (parsed.sales, parsed.units, parsed.orders, parsed.clicks) == (
        Decimal(1250000),
        Decimal(11),
        Decimal(9),
        Decimal(340),
    )
    assert (parsed.buyers, parsed.new_buyers) == (Decimal(8), Decimal(5))
    assert (parsed.est_commission, parsed.roi) == (Decimal(62500), Decimal(20))
    assert "fetched_date_range" not in row


def test_a_shifted_or_unreadable_range_is_never_posted_as_the_day_asked():
    shifted = shop_day(LATEST, fetched_date_range="20261219-20261219")["response"]
    assert map_shop_day(shifted, LATEST) is None
    assert map_shop_day(shop_day(LATEST, fetched_date_range=None)["response"], LATEST) is None


# -- through the gateway --------------------------------------------------------------------


async def test_the_affiliate_pull_posts_one_api_shop_row_per_day(session):
    shop = await _shop(session)
    client = FakeShopee()
    outcome = await shopee_api.pull(session, shop.id, "affiliate", client=client, now=NOW)
    assert (outcome.state, outcome.posts, outcome.rows) == ("ok", 7, 7)
    stored = {m.period_start: m for m in await _rows(session, shop)}
    assert set(stored) == {LATEST - timedelta(days=n) for n in range(7)}
    m = stored[LATEST]
    assert (m.dataset, m.stream, m.platform_source, m.order_type, m.source) == (
        "affiliate_shop_period",
        "affiliate",
        "affiliate_shop",
        "none",
        "api",
    )
    assert m.period_end == LATEST
    assert (m.gmv, m.orders, m.units, m.clicks, m.buyers) == (
        Decimal(1250000),
        Decimal(9),
        Decimal(11),
        Decimal(340),
        Decimal(8),
    )
    # the requests: the marker, then Day / PlacedOrder / AllChannel for each day
    assert client.calls[0] == (ep.AMS_DATA_UPDATE_TIME, {"marker_type": "AmsMarker"})
    performance = [p for path, p in client.calls if path == ep.AMS_SHOP_PERFORMANCE]
    assert performance[-1] == {
        "period_type": "Day",
        "start_date": "20261220",
        "end_date": "20261220",
        "order_type": "PlacedOrder",
        "channel": "AllChannel",
    }
    assert len(performance) == 7


async def test_a_later_pull_starts_at_the_last_api_post_day(session):
    shop = await _shop(session)
    await shopee_api.pull(session, shop.id, "affiliate", client=FakeShopee(), now=NOW)
    later = NOW + timedelta(days=1)  # 2026-12-22 10:00 Vietnam; Shopee now has the 21st
    client = FakeShopee(last="2026-12-21")
    outcome = await shopee_api.pull(session, shop.id, "affiliate", client=client, now=later)
    asked = [p["start_date"] for path, p in client.calls if path == ep.AMS_SHOP_PERFORMANCE]
    assert asked == ["20261221"]  # the last post was read on the 21st (Vietnam)
    assert outcome.state == "ok"


async def test_a_shifted_day_is_counted_and_the_others_still_land(session):
    shop = await _shop(session)
    client = FakeShopee(days={"20261220": shop_day(LATEST, fetched_date_range="20261219-20261219")})
    outcome = await shopee_api.pull(session, shop.id, "affiliate", client=client, now=NOW)
    assert outcome.left_out == {"shifted_days": 1}
    assert LATEST not in {m.period_start for m in await _rows(session, shop)}
    assert outcome.rows == 6


async def test_no_latest_data_date_reads_nothing_more(session):
    shop = await _shop(session)
    client = FakeShopee(last="")
    outcome = await shopee_api.pull(session, shop.id, "affiliate", client=client, now=NOW)
    assert [path for path, _ in client.calls] == [ep.AMS_DATA_UPDATE_TIME]
    assert (outcome.state, outcome.posts) == ("ok", 0)
    raw = (await session.execute(select(IngestRawPayload))).scalars().all()
    assert not [r for r in raw if r.shop_id == shop.id]


def test_the_affiliate_pull_uses_the_ams_app_and_reads_no_gmv_max():
    """D639: the shop totals plus the detail reads; GMV Max stays out (SAPI-V1). The cursor
    is still the shop rows' dataset (the first)."""
    app, paths = shopee_api.JOB_ENDPOINTS["affiliate"]
    assert app == "ams"
    assert paths == (
        ep.AMS_DATA_UPDATE_TIME,
        ep.AMS_SHOP_PERFORMANCE,
        ep.AMS_CONVERSION_REPORT,
        ep.AMS_TARGETED_CAMPAIGN_LIST,
        ep.AMS_PRODUCT_PERFORMANCE,
        ep.AMS_AFFILIATE_PERFORMANCE,
    )
    assert not [p for p in paths if "gms" in p]
    assert shopee_api.JOB_DATASETS["affiliate"] == (
        "affiliate_shop_period",
        "affiliate_order_lines",
        "affiliate_shop_campaigns",
        "affiliate_product_period",
        "affiliate_partner_period",
    )
