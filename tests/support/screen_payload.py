"""ETL-G7 (v10 §6.7, E11): the overlap fixture shop for the screen-payload test.

One synthetic Shopee shop, seven days (``CUR_START`` .. ``CUR_END``), every cost known, built so
each rule of §6.7 has a case:

- ads + affiliate overlap: the ads report's placed GMV plus the flagged affiliate GMV exceeds the
  day's GMV on the affiliate days (1, 3, 5);
- one missing ads day: day 6 has no ``traffic_overview`` ads row (the card overlay lacks it) but
  the Connector's ``ads_campaign_daily`` has it (the stored day has its ad figure);
- one unflagged-commission order: day 4's order carries a settlement ``affiliate_commission``
  with no affiliate flag and no affiliate line;
- one untrusted day: day 2 has an in-transit order (its stored profit is "—" in the export);
- the traffic report's affiliate figure differs from the flagged lines (rule 9).

Every figure is invented. The stored rows are built by the real materializer
(``materialize.backfill_shop``), as the ingest hook does.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.models.platform_data import PlatformItem
from juli_backend.models.run_changes import ShopRule
from juli_backend.models.shopee_profit import ShopeeOrderIncome, ShopeeOrderLine
from tests.support.affiliate_coverage import affiliate_coverage
from tests.support.builders import make_shop, make_user
from tests.support.shopee_analytics import NOW, _daily, _line, _src

CUR_START, CUR_END = date(2026, 10, 1), date(2026, 10, 7)
DAYS = [CUR_START + timedelta(days=i) for i in range(7)]
ITEMS = {"2001": ("Sản phẩm A", "PA"), "2002": ("Sản phẩm B", "PB"), "2003": ("Sản phẩm C", "PC")}
AFFILIATE_DAYS = (1, 3, 5)
MISSING_ADS_DAY = 6
UNFLAGGED_DAY = 4
UNTRUSTED_DAY = 2
AFF_COMMISSION = 6_000  # per flagged line
UNFLAGGED_COMMISSION = 4_000  # the settlement deduction of the unflagged order
ADS_GMV = 170_000  # placed GMV the ads report states per day
ADS_SPEND = 30_000
CONNECTOR_ADS_GMV = 120_000  # the missing day's ads GMV, from the Connector
TRAFFIC_AFF_GMV = 40_000  # the traffic report's lien_ket GMV on every day (funnel-only)


def value(line: ShopeeOrderLine) -> Decimal:
    """A line's GMV (deal price x quantity), the order lines' own figure."""
    return line.deal_price * line.qty


@dataclass
class Fixture:
    shop_id: uuid.UUID
    shop: Any
    lines: list[ShopeeOrderLine] = field(default_factory=list)

    @property
    def flagged_gmv(self) -> Decimal:
        return sum((value(ln) for ln in self.lines if ln.affiliate), Decimal(0))

    @property
    def flagged_orders(self) -> int:
        return len({ln.order_ref for ln in self.lines if ln.affiliate})


def _lines(shop_id: uuid.UUID) -> list[ShopeeOrderLine]:
    out: list[ShopeeOrderLine] = []
    n = 0
    for i, day in enumerate(DAYS):
        n += 1
        out.append(_line(shop_id, n, day, "PA", deal=100_000, original=110_000))
        n += 1
        out.append(_line(shop_id, n, day, "PB", deal=50_000, original=55_000))
        if i in AFFILIATE_DAYS:
            n += 1
            out.append(
                _line(
                    shop_id, n, day, "PC", deal=60_000, original=66_000,
                    affiliate=True, commission=AFF_COMMISSION,
                )
            )  # fmt: skip
        if i == UNFLAGGED_DAY:
            n += 1
            out.append(_line(shop_id, n, day, "PC", deal=60_000, original=66_000))
        if i == UNTRUSTED_DAY:
            n += 1
            out.append(
                _line(shop_id, n, day, "PB", deal=20_000, original=22_000, status="in_transit")
            )
    return out


def _day_totals(lines: list[ShopeeOrderLine], day: date) -> tuple[int, int]:
    mine = [ln for ln in lines if ln.ordered_at.date() == day]
    return len({ln.order_ref for ln in mine}), int(sum(value(ln) for ln in mine))


def _daily_rows(shop_id: uuid.UUID, lines: list[ShopeeOrderLine]) -> list[PlatformDailyMetric]:
    rows: list[PlatformDailyMetric] = []
    for i, day in enumerate(DAYS):
        orders, gmv = _day_totals(lines, day)
        card_gmv = gmv - TRAFFIC_AFF_GMV  # Thẻ sản phẩm (all) holds its Trang shop child
        rows += [
            _daily(shop_id, day, "total", "all", orders=orders, gmv=gmv, dataset="shop_overview"),
            _daily(
                shop_id, day, "product_card", "all", impressions=1000, clicks=50,
                orders=orders - 1, gmv=card_gmv,
            ),
            _daily(
                shop_id, day, "product_card", "shop_page", impressions=100, clicks=10,
                orders=1, gmv=30_000,
            ),
            _daily(
                shop_id, day, "affiliate", "all", impressions=60, clicks=12, orders=1,
                gmv=TRAFFIC_AFF_GMV,
            ),
        ]  # fmt: skip
        if i == MISSING_ADS_DAY:
            # no traffic_overview ads row: the card overlay lacks the day; the Connector has it
            rows += [
                _daily(
                    shop_id, day, "ads", seg, impressions=500, clicks=20,
                    orders=2 if seg != "all" else 0,
                    gmv=CONNECTOR_ADS_GMV if seg != "all" else 0,
                    dataset="ads_campaign_daily", order_type="placed",
                    extra={"cost": ADS_SPEND} if seg != "all" else {},
                )
                for seg in ("all", "c1")
            ]  # fmt: skip
            continue
        rows.append(
            _daily(
                shop_id, day, "ads", "ads_roas_custom", impressions=2000, clicks=40, orders=2,
                gmv=ADS_GMV, order_type="placed", extra={"ads_expense": ADS_SPEND},
            )
        )  # fmt: skip
    return rows


def _rules(shop_id: uuid.UUID) -> list[ShopRule]:
    out = []
    for key, scope, value in (
        ("sku_cost", "PA", 40_000),
        ("sku_cost", "PB", 20_000),
        ("sku_cost", "PC", 25_000),
        ("packaging_cost", "PA", 1_000),
        ("packaging_cost", "PB", 1_000),
        ("packaging_cost", "PC", 1_000),
    ):
        out.append(
            ShopRule(
                shop_id=shop_id, rule_key=key, scope_ref=scope, value=value,
                set_by="seller", set_at=NOW,
            )
        )  # fmt: skip
    return out


def _unflagged_income(shop_id: uuid.UUID, line: ShopeeOrderLine) -> ShopeeOrderIncome:
    return ShopeeOrderIncome(
        id=uuid.uuid4(),
        shop_id=shop_id,
        platform="shopee",
        order_ref=line.order_ref,
        fee_fixed=Decimal(8_000),
        fee_service=Decimal(0),
        fee_payment=Decimal(3_000),
        affiliate_commission=Decimal(UNFLAGGED_COMMISSION),
        net_shipping_cost=Decimal(0),
        source="file",
        source_rank=3,
        source_version="seller-centre-xlsx-1",
    )


async def seed_overlap_shop(session: AsyncSession) -> Fixture:
    """The Shopee overlap fixture, materialized by the real materializer."""
    user = await make_user(session)
    shop = await make_shop(session, user, platform="shopee", shop_name="Screen Payload Shop")
    for item, (name, sku) in ITEMS.items():
        session.add(
            PlatformItem(
                shop_id=shop.id, item_id=item, variation_id="", name=name, seller_sku=sku,
                status="Đang hoạt động", extra={}, **_src(),
            )
        )  # fmt: skip
    lines = _lines(shop.id)
    session.add_all(lines)
    session.add_all(_daily_rows(shop.id, lines))
    session.add_all(_rules(shop.id))
    unflagged = next(
        ln
        for ln in lines
        if ln.ordered_at.date() == DAYS[UNFLAGGED_DAY] and ln.sku == "PC" and not ln.affiliate
    )
    session.add(_unflagged_income(shop.id, unflagged))
    session.add(affiliate_coverage(shop.id))  # GAP-ttlk-flags-stale
    await session.flush()
    from juli_backend.services.shopee_analytics import materialize

    await materialize.backfill_shop(session, shop.id)
    await session.flush()
    return Fixture(shop.id, shop, lines)


class _NoRollback:
    """The test session, whose ``rollback`` keeps the unflushed fixture (Chat's reads roll back
    after each read; the SQLite test session holds the fixture in its one transaction)."""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def rollback(self) -> None:
        return None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._s, name)


def session_factory(session: AsyncSession) -> Any:
    """A ``SessionFactory`` for ``ServiceData`` over the test session."""

    @asynccontextmanager
    async def factory() -> AsyncIterator[Any]:
        yield _NoRollback(session)

    return factory


__all__ = [
    "AFF_COMMISSION",
    "CUR_END",
    "CUR_START",
    "DAYS",
    "UNFLAGGED_COMMISSION",
    "Fixture",
    "seed_overlap_shop",
    "session_factory",
]
