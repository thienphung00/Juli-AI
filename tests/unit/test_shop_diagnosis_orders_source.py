"""Orders-derived KPIs for the sandbox shop's ADR-108 report (fast track P64, D73.3).

A shop read through its own ``sandbox_write`` credential whose A-34 product-days
are all zero gets GMV / SKU orders / AOV and the hero ranking from its real paid
orders, marked ``metrics_source = "orders"``; funnel traffic stays empty.
A real shop is built from A-34 exactly as before (no ``metrics_source`` key).

w4-r4 CL-S2: the orders come from the shop's gold product days (``gold_source``, the kept paid
lines the materializer stores), no longer from summing the legacy ``order_items`` (D669). The
same report numbers as before (pin); a day without a gold shop row with order data is no day.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from juli_backend.integrations.tiktok.merchant import TikTokCapability
from juli_backend.models.ingestion import ShopIngestionState
from juli_backend.models.models import Order, OrderItem, Product, Shop, User
from juli_backend.models.shop_diagnosis import ShopDiagnosisReport
from juli_backend.models.shopee_metrics import ShopeeProductMetricsDaily, ShopeeShopMetricsDaily
from juli_backend.repositories import ShopDiagnosisReportsRepo, TikTokCredentialRepo
from juli_backend.services.ingest import tiktok_canonical
from juli_backend.services.shop_diagnosis_daily import build_and_store_shop_diagnosis
from juli_backend.services.shop_diagnosis_daily.gold_source import (
    ProductDay,
    analytics_all_zero,
    daily_rows_from_gold,
    load_product_days,
)
from juli_backend.services.shopee_analytics import materialize, stored
from tests.support.shop_diagnosis import END, FakeTikTokReadResources
from tests.unit.test_w3_t1_tiktok_layer4 import _line as _canonical_line

#: 2026-10-07 10:00 UTC is 17:00 in UTC+7, so "yesterday" there is END (10-06).
NOW = datetime(2026, 10, 7, 10, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _no_lazy_refresh(monkeypatch):
    monkeypatch.delenv("TIKTOK_APP_KEY", raising=False)
    monkeypatch.delenv("TIKTOK_APP_SECRET", raising=False)


@pytest.fixture
def factory(engine):
    return async_sessionmaker(engine, expire_on_commit=False)


class _ZeroAnalytics:
    """A-34 the way TikTok answers for a sandbox shop: every product-day at zero."""

    def __init__(self, inner, calls: list) -> None:
        self._inner = inner
        self._calls = calls

    def list_product_performance_all(self, *, start_date_ge: str, end_date_lt: str):
        self._calls.append(("a34", start_date_ge))
        return [{"id": "p-listed", "total_performance": {"gmv": {"amount": "0"}, "sku_orders": 0}}]

    def __getattr__(self, name):
        return getattr(self._inner, name)


def _sandbox_resources() -> FakeTikTokReadResources:
    resources = FakeTikTokReadResources()
    resources.analytics = _ZeroAnalytics(resources.analytics, resources.calls)
    return resources


async def _shop(session, *, label: str, capability: TikTokCapability, **extra) -> Shop:
    user = User(id=uuid.uuid4(), phone=f"+8492{uuid.uuid4().int % 10_000_000:07d}")
    shop = Shop(
        id=uuid.uuid4(),
        user_id=user.id,
        shop_name=f"{label} shop",
        tiktok_shop_id=f"tt-{label}-{uuid.uuid4().hex[:6]}",
        is_active=True,
        **extra,
    )
    session.add_all([user, shop])
    await session.flush()
    await TikTokCredentialRepo(session).create(
        shop_id=shop.id,
        access_token=f"access-{label}",
        refresh_token=f"refresh-{label}",
        token_expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(days=7),
        merchant_authorization_id=f"merchant-{label}",
        capability=capability.value,
        shop_cipher=f"cipher-{label}",
    )
    await session.commit()
    return shop


def _at(day: date, hour: int = 12) -> datetime:
    """Naive UTC for ``hour`` o'clock local (UTC+7) on ``day``."""
    return datetime(day.year, day.month, day.day, hour) - timedelta(hours=7)


async def _order(session, shop: Shop, order_id: str, day: date, status: str, lines) -> None:
    created = _at(day)
    order = Order(
        shop_id=shop.id,
        tiktok_order_id=order_id,
        status=status,
        total_amount=Decimal(sum(q * p for _, q, p in lines)),
        currency="VND",
        tiktok_created_at=created,
        update_time=created,
    )
    session.add(order)
    await session.flush()
    for n, (product_id, quantity, price) in enumerate(lines):
        session.add(
            OrderItem(
                shop_id=shop.id,
                order_id=order.id,
                tiktok_order_id=order_id,
                tiktok_product_id=product_id,
                tiktok_sku_id=f"{product_id}-sku{n}",
                quantity=quantity,
                unit_price=Decimal(price),
                line_total=Decimal(quantity * price),
                update_time=created,
            )
        )
    await session.commit()


async def _seed_orders(session, shop: Shop) -> None:
    """Legacy ``order_items`` the job read before w4-r4: it must not read them any more."""
    last = END - timedelta(days=3)
    await _order(session, shop, "o-1", last, "confirmed", [("p-sbx-1", 7, 900_000)])


def _gold_day(shop: Shop, day: date, *, orders: int | None = 1) -> ShopeeShopMetricsDaily:
    return ShopeeShopMetricsDaily(
        shop_id=shop.id,
        day=day,
        order_type="confirmed",
        gmv=None if orders is None else Decimal(999_999),
        orders=orders,
        complete=True,
    )


def _gold_product(shop: Shop, day: date, gmv: int, orders: int, units: int):
    return ShopeeProductMetricsDaily(
        shop_id=shop.id,
        day=day,
        order_type="confirmed",
        item_id="p-sbx-1",
        gmv=Decimal(gmv * 3),  # the split scaled to the shop totals: not the report's figure
        orders=orders,
        units=units,
        line_gmv=Decimal(gmv),  # the kept paid lines
        line_orders=orders,
        source="order_lines",
    )


async def _seed_gold(session, shop: Shop) -> None:
    """The gold days the materializer stores for the paid orders of the old fixture: 2 orders /
    300k on a day of the last 30 days, 1 / 100k on a day of the prior 30 (unpaid, cancelled and
    returned orders are no kept line, so they are not in gold)."""
    session.add(
        Product(
            shop_id=shop.id,
            tiktok_product_id="p-sbx-1",
            title="Áo thun cotton sandbox",
            name="Áo thun cotton sandbox",
            status="ACTIVATE",
            update_time=_at(END),
        )
    )
    last, prior = END - timedelta(days=3), END - timedelta(days=40)
    no_data, outside = END - timedelta(days=5), END - timedelta(days=70)
    session.add_all(
        [
            _gold_day(shop, last),
            _gold_product(shop, last, 300_000, 2, 3),
            _gold_day(shop, prior),
            _gold_product(shop, prior, 100_000, 1, 1),
            # a stale product stamp on a day without order data: inside the history, so 0 (D682)
            _gold_day(shop, no_data, orders=None),
            _gold_product(shop, no_data, 500_000, 5, 5),
            # outside the 60 days
            _gold_day(shop, outside),
            _gold_product(shop, outside, 9, 9, 9),
        ]
    )
    await session.commit()


async def _build(factory, shop_id, resources, tmp_path: Path, **kwargs):
    return await build_and_store_shop_diagnosis(
        session_factory=factory,
        shop_id=shop_id,
        app_key="app-key",
        app_secret="app-secret",
        create_resources=lambda _config: resources,
        now=NOW,
        tmp_root=tmp_path,
        sleep_s=0,
        backoff_sleep=lambda _s: None,
        **kwargs,
    )


async def _report(session, shop_id) -> dict:
    row = await ShopDiagnosisReportsRepo(session).latest(shop_id, "60d")
    assert row is not None
    return row.report


@pytest.mark.asyncio
async def test_a_zero_analytics_sandbox_report_is_built_from_its_paid_orders(
    session, factory, tmp_path
):
    shop = await _shop(session, label="sbx", capability=TikTokCapability.SANDBOX_WRITE)
    await _seed_orders(session, shop)
    await _seed_gold(session, shop)
    # The sandbox's analytics day lags; the report still ends yesterday (UTC+7).
    session.add(ShopIngestionState(shop_id=shop.id, analytics_through_date=END - timedelta(days=9)))
    await session.commit()

    result = await _build(factory, shop.id, _sandbox_resources(), tmp_path)

    assert result.built and result.end_date == END
    report = await _report(session, shop.id)
    assert report["metrics_source"] == "orders"
    total = report["total"]
    # Daily averages over the history days of each window (D682: END-70 .. END-3, so 27 days of
    # the last window, all 30 of the prior; END-5's stale product stamp counts 0): 300k ₫ / 2
    # orders last, 100k ₫ / 1 prior.
    assert total["last"]["gmv"] * 27 == pytest.approx(300_000)
    assert total["prior"]["gmv"] * 30 == pytest.approx(100_000)
    assert total["orders_last"] == 2 and total["orders_prior"] == 1
    # The funnel is never derived: no traffic, so no CTR / CTOR.
    assert total["last"]["impressions"] == 0 and total["last"]["clicks"] == 0
    for row in report["channels"]:
        assert row["comparison"]["last"]["gmv"] == 0
    assert report["selection"]["heroes"] == ["p-sbx-1"]
    assert report["titles"]["p-sbx-1"] == "Áo thun cotton sandbox"


async def _seed_canonical_lines(session, shop: Shop) -> None:
    """The sandbox shop's canonical order lines (what ``tiktok_canonical`` maps its orders to):
    the old fixture's orders, pending / cancelled / returned ones included."""
    sid = shop.id
    last, prior = END - timedelta(days=3), END - timedelta(days=40)
    never_paid = _canonical_line(sid, 3, last, "p-sbx-1", status="pending", deal=400_000)
    never_paid.paid_at = None
    session.add_all(
        [
            _canonical_line(sid, 1, last, "p-sbx-1", deal=100_000, qty=2),
            _canonical_line(sid, 2, last, "p-sbx-1", status="in_transit", deal=100_000),
            never_paid,  # pending, never paid: no sale
            _canonical_line(sid, 4, last, "p-sbx-1", status="cancelled", deal=200_000),
            _canonical_line(sid, 5, last, "p-sbx-1", status="returned", deal=800_000),
            _canonical_line(sid, 6, prior, "p-sbx-1", deal=100_000),
            _canonical_line(sid, 7, END - timedelta(days=70), "p-sbx-1", deal=9_000),  # outside
        ]
    )
    await session.commit()


@pytest.mark.asyncio
async def test_the_report_from_gold_the_materializer_built_keeps_the_old_exclusions(
    session, factory, tmp_path
):
    """M1: the gold days come from the real materializer, not from hand-made rows. Pending,
    cancelled and returned orders and the day outside the 60 are out, as the legacy reader had
    them: 300k / 2 orders last, 100k / 1 prior."""
    shop = await _shop(
        session, label="sbx-gold", capability=TikTokCapability.SANDBOX_WRITE, platform="tiktok"
    )
    await _seed_canonical_lines(session, shop)
    await materialize.backfill_shop(session, shop.id)
    await session.commit()

    days = await load_product_days(session, shop.id, END - timedelta(days=59), END)
    assert [(p.day, p.product_id, p.gmv, p.orders) for p in days] == [
        (END - timedelta(days=40), "p-sbx-1", 100_000.0, 1),
        (END - timedelta(days=3), "p-sbx-1", 300_000.0, 2),
    ]

    # D681: items sold are the stored product units, scaled to the shop headline like the
    # dashboard's product table (the paid-then-cancelled 200k is in the TikTok headline): 5, not
    # the 3 kept units
    assert [p.units for p in days] == [1, 5]

    result = await _build(factory, shop.id, _sandbox_resources(), tmp_path)

    assert result.built
    report = await _report(session, shop.id)
    assert report["metrics_source"] == "orders"
    total = report["total"]
    # D682: the history runs from the first stored gold day (END-70) to the last (END-3); the
    # last window holds 27 of its days, the prior all 30
    assert total["last"]["gmv"] * 27 == pytest.approx(300_000)
    assert total["prior"]["gmv"] * 30 == pytest.approx(100_000)
    assert total["orders_last"] == 2 and total["orders_prior"] == 1
    assert report["selection"]["heroes"] == ["p-sbx-1"]


@pytest.mark.asyncio
async def test_d682_a_day_inside_the_history_without_a_sale_counts_as_zero(
    session, factory, tmp_path
):
    """(1) A gap day between the first and last stored gold day is a real 0 and in the average."""
    shop = await _shop(
        session, label="sbx-gap", capability=TikTokCapability.SANDBOX_WRITE, platform="tiktok"
    )
    await _seed_canonical_lines(session, shop)
    await materialize.backfill_shop(session, shop.id)
    await session.commit()

    await _build(factory, shop.id, _sandbox_resources(), tmp_path)

    report = await _report(session, shop.id)
    gap = (END - timedelta(days=10)).isoformat()
    assert report["daily_gmv"][gap] == 0
    assert gap not in report["missing_days"]
    # the 26 gap days of the last window count: 300k over 27 days, not over the 1 sale day
    assert report["total"]["last"]["gmv"] == pytest.approx(300_000 / 27)


@pytest.mark.asyncio
async def test_d682_a_day_after_the_last_gold_day_is_left_out(session, factory, tmp_path):
    """(2) The days after the last stored gold day (a lagging newest day) are no day, not 0."""
    shop = await _shop(
        session, label="sbx-tail", capability=TikTokCapability.SANDBOX_WRITE, platform="tiktok"
    )
    await _seed_canonical_lines(session, shop)
    await materialize.backfill_shop(session, shop.id)
    await session.commit()

    await _build(factory, shop.id, _sandbox_resources(), tmp_path)

    report = await _report(session, shop.id)
    trailing = [(END - timedelta(days=n)).isoformat() for n in (2, 1, 0)]
    assert report["missing_days"] == trailing
    assert [d for d in trailing if d in report["daily_gmv"]] == []
    assert report["total"]["last"]["gmv"] * 27 == pytest.approx(300_000)


@pytest.mark.asyncio
async def test_d682_a_new_sandbox_with_no_prior_day_gets_the_analytics_report(
    session, factory, tmp_path
):
    """(3) All orders in the last 30 days: the prior window has no gold day, so the build does
    not raise; the whole report is the standard A-34 one (``analytics``)."""
    shop = await _shop(
        session, label="sbx-new", capability=TikTokCapability.SANDBOX_WRITE, platform="tiktok"
    )
    session.add_all(
        [
            _canonical_line(shop.id, 1, END - timedelta(days=12), "p-sbx-1", deal=100_000),
            _canonical_line(shop.id, 2, END - timedelta(days=3), "p-sbx-1", deal=200_000),
        ]
    )
    await session.commit()
    await materialize.backfill_shop(session, shop.id)
    await session.commit()

    result = await _build(factory, shop.id, _sandbox_resources(), tmp_path)

    assert result.built
    report = await _report(session, shop.id)
    assert report["metrics_source"] == "analytics"
    assert report["total"]["last"]["gmv"] == 0


@pytest.mark.asyncio
async def test_a_sandbox_with_canonical_sync_off_gets_the_analytics_report(
    session, factory, tmp_path, monkeypatch
):
    """Canonical sync off (or keyless): the shop has legacy ``order_items`` only. They are no
    gold producer, so the report is the A-34 one (all zero), not built from them as before."""
    monkeypatch.setenv(tiktok_canonical.ENABLED_ENV, "0")
    shop = await _shop(
        session, label="sbx-off", capability=TikTokCapability.SANDBOX_WRITE, platform="tiktok"
    )
    await _seed_orders(session, shop)
    await materialize.backfill_shop(session, shop.id)
    await session.commit()
    gold = await stored.load_gold_days(session, shop.id, END - timedelta(days=59), END)
    assert gold.data_days == frozenset() and gold.products == {}

    await _build(factory, shop.id, _sandbox_resources(), tmp_path)

    report = await _report(session, shop.id)
    assert report["metrics_source"] == "analytics"
    assert report["total"]["last"]["gmv"] == 0 and report["total"]["orders_last"] == 0


@pytest.mark.asyncio
async def test_a_real_shop_is_built_from_analytics_unchanged(session, factory, tmp_path):
    shop = await _shop(session, label="real", capability=TikTokCapability.SELLER_CONNECT)
    await _seed_gold(session, shop)

    result = await _build(factory, shop.id, FakeTikTokReadResources(), tmp_path)

    assert result.built
    report = await _report(session, shop.id)
    assert "metrics_source" not in report
    # The synthetic A-34 GMV, nowhere near the 300k ₫ of the gold days.
    assert report["total"]["last"]["gmv"] * 30 > 1_000_000
    assert report["total"]["last"]["impressions"] > 0


@pytest.mark.asyncio
async def test_a_sandbox_without_paid_orders_keeps_the_analytics_report(session, factory, tmp_path):
    shop = await _shop(session, label="sbx-empty", capability=TikTokCapability.SANDBOX_WRITE)
    await _seed_orders(session, shop)  # legacy orders only, no gold day: nothing to build from

    await _build(factory, shop.id, _sandbox_resources(), tmp_path)

    report = await _report(session, shop.id)
    assert report["metrics_source"] == "analytics"
    assert report["total"]["last"]["gmv"] == 0


@pytest.mark.asyncio
async def test_a_sandbox_report_from_before_the_source_flag_is_rebuilt_once(
    session, factory, tmp_path
):
    shop = await _shop(session, label="sbx-old", capability=TikTokCapability.SANDBOX_WRITE)
    await _seed_gold(session, shop)
    async with factory() as other:
        await ShopDiagnosisReportsRepo(other).save(
            shop.id, end_date=END, ranking="60d", report={"total": {}}, built_at=_at(END)
        )
        await other.commit()

    first = await _build(factory, shop.id, _sandbox_resources(), tmp_path)
    second = await _build(factory, shop.id, _sandbox_resources(), tmp_path)

    assert first.built, "the zero-only report stored before the flag is not already_built"
    assert not second.built and second.skipped_reason == "already_built"
    rows = (
        (
            await session.execute(
                select(ShopDiagnosisReport).where(ShopDiagnosisReport.shop_id == shop.id)
            )
        )
        .scalars()
        .all()
    )
    assert {r.report.get("metrics_source") for r in rows} == {"orders"}


def test_analytics_all_zero_reads_every_traffic_and_sales_count():
    zero = {"id": "p", "total_performance": {"gmv": {"amount": "0"}, "sku_orders": 0}}
    clicked = {"id": "p", "total_performance": {"product_clicks": 3}}
    assert analytics_all_zero({END: [zero], END - timedelta(days=1): []})
    assert not analytics_all_zero({END: [zero, clicked]})


def test_daily_rows_carry_each_gold_product_day():
    days = [
        ProductDay(END, "p-a", 350_000.0, 2, 4),
        ProductDay(END, "p-b", 90_000.0, 1, 3),
    ]
    rows = {r["id"]: r["total_performance"] for r in daily_rows_from_gold(days)[END]}
    assert rows["p-a"] == {
        "gmv": {"amount": "350000.00"},
        "sku_orders": 2,
        "orders": 2,
        "items_sold": 4,
    }
    assert rows["p-b"]["sku_orders"] == 1 and rows["p-b"]["items_sold"] == 3
    assert "product_impressions" not in rows["p-a"]
