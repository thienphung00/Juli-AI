"""GAP-r4-sc-ads-extra: ONE typed loader of Shopee's ads per campaign-day
(``facts.ads_campaign_days``). The five readers that used to read the report row's ``extra`` JSON
themselves give the same figures through it: the expected values below are worked by hand from
the fixture rows, not produced by calling the old code. Synthetic days, invented figures."""

from __future__ import annotations

import ast
from contextlib import asynccontextmanager
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from juli_backend.core.windows import Window
from juli_backend.facts import ads_campaign_days as facts
from juli_backend.models.businesses import Business
from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.repositories import PlatformDailyMetricsRepo
from juli_backend.services.analytics_agent.data_service import ServiceData
from juli_backend.services.shopee_recommendations import ads_readback, loader, measure
from tests.support.builders import make_tenant

D1 = date(2026, 11, 10)
D2 = date(2026, 11, 11)


def _spec(day: date, segment: str, order_type: str, stamp: datetime, **kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "day": day,
        "segment": segment,
        "order_type": order_type,
        "platform_source": "Camp One" if segment == "c1" else None,
        "captured_at": stamp,
        "orders": Decimal(0),
        "gmv": Decimal(0),
        "impressions": Decimal(0),
        "clicks": Decimal(0),
        "extra": {},
    }
    return base | kw


NOON1 = datetime(2026, 11, 10, 5, 0)  # naive UTC: 12:00 GMT+7 the same day
NOON2 = datetime(2026, 11, 12, 5, 0)  # the day after D2
EARLY1 = datetime(2026, 11, 10, 4, 0)

#: c1 on D1 has a placed row and a paid row (the placed one is the campaign-day), on D2 a row
#: with no cost key and a null target; "all" is the shop total row and is never a campaign
CLEAN = [
    _spec(
        D1,
        "c1",
        "paid",
        EARLY1,
        orders=Decimal(9),
        gmv=Decimal(9),
        extra={"cost": 999, "direct_order": 9, "direct_gmv": 999},
    ),  # fmt: skip
    _spec(
        D1,
        "c1",
        "placed",
        NOON1,
        orders=Decimal(5),
        gmv=Decimal(800),
        impressions=Decimal(1000),
        clicks=Decimal(50),
        extra={
            "cost": 100,
            "daily_budget": 1000,
            "direct_order": 4,
            "direct_gmv": 400,
            "roi_two_target": 3.5,
            "campaign_id": 77,
            "ad_type": "product",
        },
    ),  # fmt: skip
    _spec(
        D2,
        "c1",
        "placed",
        NOON2,
        extra={"daily_budget": 500, "direct_order": 2, "roi_two_target": None},
    ),  # fmt: skip
    _spec(D1, "all", "placed", NOON1, extra={"cost": 5000, "direct_gmv": 5000}),
]


def _ns(spec: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(**spec)


@pytest.fixture
async def shop(session: Any) -> Any:
    business = Business(name="b")
    session.add(business)
    await session.flush()
    _, shop = await make_tenant(session, platform="shopee", business_id=business.id)
    for spec in CLEAN:
        session.add(
            PlatformDailyMetric(
                shop_id=shop.id,
                platform="shopee",
                dataset=facts.ADS_DAILY,
                item_id="",
                stream="ads",
                source="connector",
                source_rank=1,
                source_version="0.3.57",
                confidence="high",
                updated_at=NOON1,
                **{k: v for k, v in spec.items() if k != "order_type"},
                order_type=spec["order_type"],
            )
        )
    await session.commit()
    return shop


def test_campaign_day_keeps_the_stated_values_and_none_for_an_absent_key() -> None:
    day = facts.campaign_day(_ns(CLEAN[2]))
    assert day.daily_budget == 500
    assert day.direct_order == 2
    assert day.cost is None
    assert day.direct_gmv is None
    assert day.roi_two_target is None
    assert day.has_roi_two_target is True
    assert facts.campaign_day(_ns(CLEAN[1])).cost == 100
    assert facts.campaign_day(_ns(CLEAN[0])).has_roi_two_target is False
    assert facts.campaign_day(day) is day


async def test_the_loader_reads_the_ads_dataset_through_the_reader(session: Any, shop: Any) -> None:
    got = await facts.load_campaign_days(PlatformDailyMetricsRepo(session), shop.id, D1, D2)
    assert sorted((d.segment, d.day, d.order_type) for d in got) == [
        ("all", D1, "placed"),
        ("c1", D1, "paid"),
        ("c1", D1, "placed"),
        ("c1", D2, "placed"),
    ]


def test_campaign_days_of_own_orders_gmv_spend_and_unknown_cost() -> None:
    got = measure.campaign_days_of([_ns(s) for s in CLEAN], Decimal("0.5"))
    assert set(got) == {"c1"}
    d1, d2 = got["c1"][D1], got["c1"][D2]
    assert (d1.views, d1.clicks, d1.orders, d1.gmv, d1.spend) == (1000.0, 50.0, 2.0, 400.0, 100.0)
    assert d1.spend_unknown is False
    assert (d2.orders, d2.gmv, d2.spend) == (1.0, 0.0, 0.0)
    assert d2.spend_unknown is True


def test_campaign_days_of_still_refuses_a_non_numeric_cost() -> None:
    bad = _spec(D1, "c9", "placed", NOON1, extra={"cost": "abc"})
    with pytest.raises(InvalidOperation) as excinfo:
        measure.campaign_days_of([_ns(bad)], None)
    assert type(excinfo.value) is InvalidOperation


def test_readback_day_rows_last_row_of_the_day_wins_absent_cost_is_none() -> None:
    rows = [_ns(s) for s in CLEAN]
    got = ads_readback._day_rows(rows, "c1")
    assert [(r.day, r.spend, r.gmv, r.orders) for r in got] == [
        (D1, 100.0, 800.0, 5.0),
        (D2, None, 0.0, 0.0),
    ]


async def test_campaign_settings_history_days_and_target_changes(session: Any, shop: Any) -> None:
    ctx: Any = SimpleNamespace(purposes={})
    got = await loader.load_campaign_settings(session, shop.id, ctx, Window(D1, D2))
    assert got["c1"] is got["Camp One"]
    c1 = got["c1"]
    assert c1.daily_budget == Decimal(500)
    assert c1.roas_target is None  # the latest day states a null target: none, not the old 3.5
    assert c1.campaign_id is None
    assert c1.roas_changes_7d == 2
    assert c1.days == ((Decimal(100), Decimal(1000)), (Decimal(0), Decimal(500)))
    assert c1.history == (
        (Decimal(100), Decimal(1000), Decimal("3.5"), Decimal(400), True),
        (Decimal(0), Decimal(500), None, None, True),
    )


async def test_campaign_settings_unreadable_values_are_not_known(session: Any, shop: Any) -> None:
    session.add(
        PlatformDailyMetric(
            shop_id=shop.id,
            platform="shopee",
            dataset=facts.ADS_DAILY,
            item_id="",
            stream="ads",
            source="connector",
            source_rank=1,
            source_version="0.3.57",
            confidence="high",
            updated_at=NOON1,
            **_spec(
                D1,
                "c2",
                "placed",
                NOON1,
                extra={"cost": "abc", "daily_budget": "x", "roi_two_target": 2, "campaign_id": 8},
            ),  # fmt: skip
        )
    )
    await session.commit()
    ctx: Any = SimpleNamespace(purposes={})
    got = await loader.load_campaign_settings(session, shop.id, ctx, Window(D1, D2))
    c2 = got["c2"]
    assert c2.days == ((Decimal(0), None),)
    assert c2.roas_target == Decimal(2)
    assert c2.campaign_id == "8"


def _factory(session: Any) -> Any:
    @asynccontextmanager
    async def factory() -> Any:
        yield session

    return factory


async def test_chat_campaign_days_rows(session: Any, shop: Any) -> None:
    data = ServiceData(_factory(session), shop.id)
    got = await data._campaign_days(session, D1, D2)
    assert got["days"] == {"c1": {D1: 4, D2: 2}}
    assert sorted(got["budget"]["c1"], key=lambda t: t[0]) == [
        (D1, 100, 1000, Decimal(5)),
        (D2, None, 500, Decimal(0)),
    ]


async def test_chat_budget_days_spend_budget_and_ad_orders(session: Any, shop: Any) -> None:
    data = ServiceData(_factory(session), shop.id)
    got = await data.budget_days(D1, D2)
    # the day's spend is the reconciled one (``measure.reconciled_spend``, unchanged here): the
    # D1 campaign spend is scaled to the shop day's own figure, so the paid row's 999 drops out;
    # the same figures came out of the tip's code on this fixture. Ad orders sum both rows (5 + 9)
    # and the paid row has no budget key, so the day's summed budget is unlimited (None).
    assert [(r["day"], r["spend"], r["budget"], r["ad_orders"]) for r in got] == [
        (D1, Decimal(100), None, 14.0),
        (D2, Decimal(0), Decimal(500), 0.0),
    ]


def test_the_facts_module_imports_nothing_above_l1() -> None:
    src = Path(facts.__file__).read_text(encoding="utf-8")
    modules = [
        n.module for n in ast.walk(ast.parse(src)) if isinstance(n, ast.ImportFrom) and n.module
    ]
    assert [m for m in modules if m.startswith("juli_backend")] == []
