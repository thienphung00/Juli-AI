"""SAPI-R2 ads (spec G-1218-shopee-api v3 §6.3 ads row, §6.5; brief §7 D1): the CPC product
campaigns' daily counts and money through the gateway's ``ads_campaign_daily`` dataset
(``platform_daily_metrics``, stream ``ads``), ``source="api"``, order type ``placed`` (D85.3).

Answers come from Shopee's API reference schema (``*_docschema.json``: the sandbox had no
campaign) with test values on top; the client double is bound to ``ShopeeClient.call``.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from juli_backend.ingest.adapters import shopee_api
from juli_backend.ingest.adapters.shopee_api import endpoints as ep
from juli_backend.ingest.adapters.shopee_api.ads import map_campaign_days, parse_api_date
from juli_backend.ingest.adapters.shopee_api.windows import finished_ads_days
from juli_backend.integrations.shopee.client import ShopeeResponse
from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.services import ingest as svc
from juli_backend.services.ingest.mapping import campaign_segment
from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from juli_backend.services.ingest.schemas import ShopeeAdsCampaignDailyRow
from juli_backend.services.privacy.payload_allowlist import SHOPEE, allowlist_payload
from tests.support.builders import make_tenant
from tests.support.consent import grant_service_consent

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "shopee_api"
#: 2026-12-21 10:00 Vietnam: the ads day of 2026-12-20 closed at 06:00
NOW = datetime(2026, 12, 21, 3, 0, tzinfo=UTC)
DAYS = [date(2026, 12, d) for d in range(14, 21)]


@pytest.fixture(autouse=True)
def generous_gate():
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


def fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text("utf-8"))


def metrics(day: str, **over: Any) -> dict[str, Any]:
    base = fixture("ads.get_product_campaign_daily_performance_docschema.json")
    entry = copy.deepcopy(base["response"][0]["campaign_list"][0]["metrics_list"][0])
    entry.update(
        date=day,
        impression=1200,
        clicks=40,
        ctr=3.33,
        expense=52000.0,
        broad_gmv=310000.0,
        broad_order=4,
        direct_gmv=250000.0,
        direct_order=3,
        cpc=13000.0,  # cost per CONVERSION in this API
        broad_roi=5.96,
    )
    entry.update(over)
    return entry


def performance(*days: dict[str, Any], campaign_id: int = 9001) -> dict[str, Any]:
    answer = fixture("ads.get_product_campaign_daily_performance_docschema.json")
    shop = answer["response"][0]
    campaign = shop["campaign_list"][0]
    campaign.update(campaign_id=campaign_id, ad_name="Áo thun - tìm kiếm", ad_type="manual")
    campaign["metrics_list"] = list(days)
    return answer


def campaign_list(*ids: int) -> dict[str, Any]:
    answer = fixture("ads.get_product_level_campaign_id_list_docschema.json")
    answer["response"].update(has_next_page=False)
    answer["response"]["campaign_list"] = [{"campaign_id": i, "ad_type": "manual"} for i in ids]
    return answer


class FakeShopee:
    def __init__(self, answers: Mapping[str, Any]) -> None:
        self.answers = dict(answers)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call(
        self,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        body: Mapping[str, Any] | None = None,
    ) -> ShopeeResponse:
        self.calls.append((path, dict(params or {})))
        return ShopeeResponse(body=copy.deepcopy(self.answers[path]), request_id="req")


async def _shop(session):
    _, shop = await make_tenant(session, platform="shopee", tiktok_shop_id=None)
    await grant_service_consent(session, shop.id)
    return shop


async def _rows(session, shop):
    stmt = (
        select(PlatformDailyMetric)
        .where(PlatformDailyMetric.shop_id == shop.id)
        .execution_options(populate_existing=True)
    )
    return list((await session.execute(stmt)).scalars())


# -- days -----------------------------------------------------------------------------------


def test_the_seven_newest_closed_ads_days_oldest_first():
    assert finished_ads_days(NOW) == DAYS
    # 05:00 Vietnam on 2026-12-21: the 20th has not closed yet
    early = datetime(2026, 12, 20, 22, 0, tzinfo=UTC)
    assert finished_ads_days(early)[-1] == date(2026, 12, 19)


def test_the_api_date_is_day_month_year():
    assert parse_api_date("20-12-2026") == date(2026, 12, 20)
    assert parse_api_date("2026-12-20") is None
    assert parse_api_date(None) is None


# -- mapper ---------------------------------------------------------------------------------


def test_a_campaign_day_maps_to_the_connector_row_fields_counts_and_money_only():
    answer = allowlist_payload(
        SHOPEE, "api.ads.get_product_campaign_daily_performance", performance(metrics("20-12-2026"))
    )
    mapped = map_campaign_days(answer["response"], frozenset(DAYS))
    (row,) = mapped.rows
    parsed = ShopeeAdsCampaignDailyRow.model_validate(row)
    assert (parsed.date, parsed.campaign_id) == (date(2026, 12, 20), "9001")
    assert parsed.campaign_name == "Áo thun - tìm kiếm"
    assert (parsed.impression, parsed.click) == (Decimal(1200), Decimal(40))
    assert parsed.cost == Decimal(52000)
    assert (parsed.broad_gmv, parsed.broad_order) == (Decimal(310000), Decimal(4))
    assert (parsed.direct_gmv, parsed.direct_order) == (Decimal(250000), Decimal(3))
    # no ratio, no cost-per-conversion posing as cost per click, no other vocabulary's ad type
    for absent in ("cpc", "ctr", "broad_roi", "broad_cir", "direct_roi", "ad_type"):
        assert absent not in row


def test_a_day_outside_the_days_asked_or_unreadable_is_counted_not_posted():
    answer = performance(metrics("01-12-2026"), metrics("2026-12-20"), metrics("19-12-2026"))
    mapped = map_campaign_days(answer["response"], frozenset(DAYS))
    assert [r["date"] for r in mapped.rows] == ["2026-12-19"]
    assert mapped.off_days == 2


# -- through the gateway --------------------------------------------------------------------


async def test_the_ads_pull_lands_placed_api_rows_and_ranks_over_the_connector(session):
    shop = await _shop(session)
    connector = svc.IngestBody.model_validate(
        {
            "source": "extension",
            "source_version": "0.3.45",
            "captured_at": "2026-12-21T07:00:00+07:00",
            "period": {"start": "2026-12-20", "end": "2026-12-20", "granularity": "day"},
            "order_type": "placed",
            "rows": [
                {
                    "date": "2026-12-20",
                    "campaign_id": "9001",
                    "campaign_name": "Áo thun - tìm kiếm",
                    "impression": 1100,
                    "click": 38,
                    "broad_order": 3,
                    "broad_gmv": 290000,
                }
            ],
        }
    )
    await svc.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset="ads_campaign_daily",
        body=connector,
        token_id=None,
        now=datetime(2026, 12, 21, 0, 0),
    )
    client = FakeShopee(
        {
            ep.ADS_CAMPAIGN_ID_LIST: campaign_list(9001),
            ep.ADS_CAMPAIGN_DAILY: performance(metrics("20-12-2026"), metrics("19-12-2026")),
        }
    )
    outcome = await shopee_api.pull(session, shop.id, "ads", client=client, now=NOW)
    assert (outcome.state, outcome.posts, outcome.rows) == ("ok", 1, 2)
    rows = {r.day: r for r in await _rows(session, shop)}
    assert set(rows) == {date(2026, 12, 19), date(2026, 12, 20)}
    day = rows[date(2026, 12, 20)]
    assert (day.source, day.stream, day.order_type) == ("api", "ads", "placed")
    assert day.segment == campaign_segment("9001")  # the Connector's key: one row, replaced
    assert (day.impressions, day.clicks, day.orders, day.gmv) == (
        Decimal(1200),
        Decimal(40),
        Decimal(4),
        Decimal(310000),
    )
    # the request: every campaign id, the seven closed days in Shopee's date format
    (perf,) = [p for path, p in client.calls if path == ep.ADS_CAMPAIGN_DAILY]
    assert perf == {
        "start_date": "14-12-2026",
        "end_date": "20-12-2026",
        "campaign_id_list": "9001",
    }


async def test_the_ads_pull_uses_the_ads_app():
    assert shopee_api.JOB_ENDPOINTS["ads"][0] == "ads"


async def test_d560_rank_connector_then_api_keeps_the_connector_extra_keys(session):
    """D560: ``extra`` of an ads row merges key by key (the ``platform_promotions`` rule). The
    API outranks the Connector but posts counts and money only; its post must not erase the
    Connector's cpc, atc and daily budget."""
    shop = await _shop(session)
    connector = svc.IngestBody.model_validate(
        {
            "source": "extension",
            "source_version": "0.3.45",
            "captured_at": "2026-12-21T07:00:00+07:00",
            "period": {"start": "2026-12-20", "end": "2026-12-20", "granularity": "day"},
            "order_type": "placed",
            "rows": [
                {
                    "date": "2026-12-20",
                    "campaign_id": "9001",
                    "campaign_name": "Áo thun - tìm kiếm",
                    "impression": 1100,
                    "click": 38,
                    "cpc": 1300,
                    "atc": 6,
                    "daily_budget": 200000,
                }
            ],
        }
    )
    await svc.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset="ads_campaign_daily",
        body=connector,
        token_id=None,
        now=datetime(2026, 12, 21, 0, 0),
    )
    client = FakeShopee(
        {
            ep.ADS_CAMPAIGN_ID_LIST: campaign_list(9001),
            ep.ADS_CAMPAIGN_DAILY: performance(metrics("20-12-2026")),
        }
    )
    outcome = await shopee_api.pull(session, shop.id, "ads", client=client, now=NOW)
    assert outcome.state == "ok"
    (day,) = [r for r in await _rows(session, shop) if r.day == date(2026, 12, 20)]
    assert day.source == "api"
    assert day.impressions == Decimal(1200)  # the API's count replaces the Connector's
    # cpc and the budget live in ``extra`` (D560 merge); atc is the ``add_to_cart`` column, which
    # the API leaves NULL and a NULL never clears
    extra = day.extra or {}
    assert (extra.get("cpc"), extra.get("daily_budget")) == (1300, 200000)
    assert day.add_to_cart == Decimal(6)


# -- D560 per stream: a mixed post (verifier, check 4) ----------------------------------------

ADS_SOURCE = "psd_label_shopee_ads"
CARD_SOURCE = "psd_label_product_card"


def _by_source(source: str, captured_at: str, order: list[str], **metrics: Any) -> Any:
    rows = [{"date": "2026-12-20", "item_id": "424242", "source": s, **metrics} for s in order]
    return svc.IngestBody.model_validate(
        {
            "source": source,
            "source_version": f"{source}-1",
            "captured_at": captured_at,
            "period": {"start": "2026-12-20", "end": "2026-12-20", "granularity": "day"},
            "order_type": "confirmed",
            "rows": rows,
        }
    )


@pytest.mark.parametrize(
    "order", [[ADS_SOURCE, CARD_SOURCE], [CARD_SOURCE, ADS_SOURCE]], ids=["ads_first", "card_first"]
)
async def test_d560_a_mixed_post_merges_extra_on_its_ads_rows_only(session, order):
    """``item_by_source`` mixes streams: each ads row merges ``extra`` key by key, whichever row
    the post lists first. S1 ruling 2026-12-30 (t6a point 1): every other row merges too (an absent
    key is "not stated", never a wipe), so the card row keeps the Connector key as well."""
    shop = await _shop(session)
    for body in (
        _by_source(
            "extension", "2026-12-21T07:00:00+07:00", order, sales=100, unique_product_clicks=9
        ),
        _by_source("api", "2026-12-21T10:00:00+07:00", order, sales=120),
    ):
        await svc.ingest(
            session,
            shop_id=shop.id,
            platform="shopee",
            dataset="item_by_source",
            body=body,
            token_id=None,
            now=datetime(2026, 12, 21, 4, 0),
        )
    rows = {r.platform_source: r for r in await _rows(session, shop)}
    ads, card = rows[ADS_SOURCE], rows[CARD_SOURCE]
    assert ads.stream == "ads" and card.stream != "ads"
    assert (ads.source, card.source) == ("api", "api")
    assert (ads.gmv, card.gmv) == (Decimal(120), Decimal(120))
    assert (ads.extra or {}).get("unique_product_clicks") == 9  # merged: the Connector key stays
    assert (card.extra or {}).get("unique_product_clicks") == 9  # t6a: merged on every stream


@pytest.mark.parametrize(
    ("order", "label"),
    [([CARD_SOURCE], "single"), ([ADS_SOURCE], "single_ads"), ([ADS_SOURCE, CARD_SOURCE], "mixed")],
)
async def test_g_speed_a_metrics_write_is_two_statements_whatever_its_streams(
    session, monkeypatch, order, label
):
    """G-SPEED (re-verify of c77d53676): a metrics write is one ``count_source_conflicts`` SELECT
    plus one upsert, for a single-stream post and for a mixed one (the merge is per row, inside
    the statement), never one pair per stream."""
    from sqlalchemy import event

    from juli_backend.services.ingest import gateway

    shop = await _shop(session)
    engine = session.bind.sync_engine if hasattr(session.bind, "sync_engine") else session.bind
    counted: list[int] = []
    original = gateway._upsert_metrics

    async def counting(inner_session, values):
        n = {"n": 0}

        def tick(*_a, **_k):
            n["n"] += 1

        event.listen(engine, "before_cursor_execute", tick)
        try:
            return await original(inner_session, values)
        finally:
            event.remove(engine, "before_cursor_execute", tick)
            counted.append(n["n"])

    monkeypatch.setattr(gateway, "_upsert_metrics", counting)
    await svc.ingest(
        session,
        shop_id=shop.id,
        platform="shopee",
        dataset="item_by_source",
        body=_by_source("extension", "2026-12-21T07:00:00+07:00", order, sales=100),
        token_id=None,
        now=datetime(2026, 12, 21, 4, 0),
    )
    assert counted == [2], label
