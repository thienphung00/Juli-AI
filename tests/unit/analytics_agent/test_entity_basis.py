"""Chat's affiliate entity (D674: the one kind `entity_totals` reads). One product's figures
come from its affiliate lines on the product basis (paid, qty > 0, no refund status, not
cancelled, D677); the shop's commission is the gold day rows' (`cost_affiliate`, the dashboard's
figure, D670), never the line sum. Runs the real `ServiceData` on in-memory SQLite with
synthetic rows."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime
from decimal import Decimal
from typing import Any, cast

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from juli_backend.models.ingest import IngestRawPayload
from juli_backend.models.platform_kernel import Shop
from juli_backend.models.shopee_metrics import ShopeeShopMetricsDaily
from juli_backend.models.shopee_profit import ShopeeAffiliateLine, ShopeeOrderLine
from juli_backend.services.analytics_agent.data_service import ServiceData
from juli_backend.services.shopee_profit.order_profit import REFUND_STATUSES

SHOP = uuid.uuid4()
A, B = date(2026, 11, 16), date(2026, 11, 22)


class SqliteData(ServiceData):
    async def _q(self, sql: str, **p: Any) -> list[dict[str, Any]]:  # SQLite stores uuid as hex
        from sqlalchemy import text

        async with self._f() as s:
            res = await s.execute(text(sql), {"s": self.shop.hex, **p})
            return [dict(r._mapping) for r in res]

    async def affiliate_row(self, a: date, b: date) -> dict[str, Any] | None:
        # order-line tables only, no stored channel days: the shop TTLK row is tested in
        # test_b10_chat_leftovers and test_g7_screen_payload
        return None


def _line(
    ref: str,
    status: str,
    day: date,
    price: int,
    voucher: int,
    code: str | None,
    paid: bool = True,
    qty: int = 1,
    item: str = "p1",
    affiliate: bool = True,
) -> ShopeeOrderLine:
    at = datetime(day.year, day.month, day.day, 10)
    return ShopeeOrderLine(
        shop_id=SHOP, platform="shopee", order_ref=ref, line_no=1, ordered_at=at, day=day,
        status=status, item_id=item, qty=qty, original_price=Decimal(price),
        deal_price=Decimal(price),
        shop_voucher_share=Decimal(voucher), voucher_code=code, affiliate=affiliate,
        paid_at=at if paid else None, source="test", source_version="t",
    )  # fmt: skip


def _aff(
    ref: str, day: date, commission: int, *, valid: bool | None = True, item: str = "p1"
) -> ShopeeAffiliateLine:
    return ShopeeAffiliateLine(
        shop_id=SHOP, platform="shopee", order_ref=ref, line_no=1, day=day, item_id=item,
        commission=Decimal(commission), valid=valid,
        ordered_at=datetime(day.year, day.month, day.day, 10), source="test", source_version="t",
    )  # fmt: skip


def _gold(day: date, *, orders: int | None, commission: int | None) -> ShopeeShopMetricsDaily:
    return ShopeeShopMetricsDaily(
        shop_id=SHOP, day=day, order_type="confirmed", complete=True, orders=orders,
        affiliate_commission=None if commission is None else Decimal(commission),
    )  # fmt: skip


@pytest_asyncio.fixture
async def data() -> AsyncIterator[SqliteData]:
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        # IngestRawPayload: the channel split reads the affiliate report's coverage from it
        for t in (
            ShopeeOrderLine,
            ShopeeAffiliateLine,
            ShopeeShopMetricsDaily,
            Shop,
            IngestRawPayload,
        ):
            await conn.run_sync(lambda c, t=t: cast(Any, t).__table__.create(c))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        s.add_all(
            [
                _line("o1", "delivered", date(2026, 11, 17), 100, 10, "VC-A"),
                _line("o2", "in_transit", date(2026, 11, 18), 200, 20, "VC-B"),
                _line("o3", "delivered", date(2026, 11, 19), 300, 0, None),
                _line(
                    "o4", "cancelled", date(2026, 11, 19), 50, 0, None
                ),  # paid: counts (headline)
                _line("o5", "returned", date(2026, 11, 20), 999, 99, "VC-A"),  # refund: never
                _line(
                    "o6", "delivered", date(2026, 11, 20), 888, 0, None, paid=False
                ),  # never paid
                _line("o7", "delivered", date(2026, 11, 25), 777, 0, None),  # outside the window
                _line("o8", "delivered", date(2026, 11, 18), 400, 0, None, affiliate=False),
                _aff("o1", date(2026, 11, 17), 7, valid=True),
                _aff("o3", date(2026, 11, 19), 9, valid=None),
                _aff("o2", date(2026, 11, 18), 500, valid=False),  # an invalid line: never
                _aff("o9", date(2026, 11, 19), 1000, item="p2"),  # another product
                # gold: the shop's commission per day (what the dashboard shows)
                _gold(date(2026, 11, 17), orders=2, commission=30),
                _gold(date(2026, 11, 18), orders=1, commission=None),
                _gold(date(2026, 11, 19), orders=None, commission=999),  # no order data
            ]
        )
        await s.commit()

    @asynccontextmanager
    async def factory() -> AsyncIterator[AsyncSession]:
        async with maker() as s:
            yield s

    yield SqliteData(factory, SHOP)
    await engine.dispose()


async def test_a_products_affiliate_figures_use_the_product_line_basis(data: SqliteData) -> None:
    """D677: one product's đơn / GMV are its affiliate lines; owner #99: the cancelled o4, the
    returned o5 and the unpaid o6 are not sales; o8 is not an affiliate line."""
    got = await data.entity_totals("affiliate", A, B, "p1")
    assert got["orders"] == 3 and float(got["gmv"]) == 600.0  # o1 o2 o3
    assert float(got["cost"]) == 16.0  # valid (or unflagged) commission lines of p1 only


async def test_the_shops_commission_is_golds_not_the_line_sum(data: SqliteData) -> None:
    """D670 / ro-t2: the shop's commission is the gold days' sum (the dashboard's
    `cost_affiliate`), not the affiliate lines (1,016 here); a day with no order data is no
    day of the window."""
    got = await data.entity_totals("affiliate", A, B)
    assert got["cost"] == Decimal(30)
    assert got["orders"] is None and got["gmv"] is None  # no traffic report: missing, never 0


async def test_the_removed_kinds_are_refused(data: SqliteData) -> None:
    """D674: voucher / no_voucher / all are no longer read (no live caller, no gold split)."""
    for kind in ("voucher", "no_voucher", "all"):
        with pytest.raises(ValueError):
            await data.entity_totals(kind, A, B)
    assert data.ENTITY_KINDS == ("affiliate",)


def test_basis_is_built_from_the_registry_refund_statuses() -> None:
    basis = ServiceData._sales_basis()
    assert "paid_at is not null" in basis and "qty > 0" in basis
    for st in REFUND_STATUSES:
        assert f"'{st.value}'" in basis
    assert "in_transit" not in basis and "delivered" not in basis  # no hardcoded counted set


@pytest.mark.parametrize("item", [None, "p1"])
async def test_the_affiliate_kind_runs(data: SqliteData, item: str | None) -> None:
    assert {"orders", "gmv", "cost"} <= set(await data.entity_totals("affiliate", A, B, item))
