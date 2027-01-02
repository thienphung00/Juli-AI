"""w4-gate-1226 K2 / GAP-walk-n5 / n7: a 90-day synthetic Shopee shop whose stored channel days
lack the Quảng cáo cell on some days, while the ads report now covers every day.

The shape of the walk (synthetic figures, same relations):

- a long window (90 days), every cost known;
- the ads report (``traffic_overview`` ads stream) had gaps when the days were materialized:
  on :data:`GAP_DAYS` it arrived later, so those stored days have a TTLK cell and no
  Organic / Quảng cáo cell, while the window's ads report today has every day;
- affiliate lines every third day, so TTLK is known and the ads + TTLK GMV overlaps the total
  on some days (the cap line is not empty).

Every figure is invented. The stored rows are built by the real materializer
(``materialize.backfill_shop``), as the ingest hook does; the late ads rows are added after it.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.ingest import PlatformDailyMetric
from juli_backend.models.platform_data import PlatformItem
from juli_backend.models.run_changes import ShopRule
from juli_backend.models.shopee_profit import ShopeeOrderLine
from tests.support.affiliate_coverage import affiliate_coverage
from tests.support.builders import make_shop, make_user
from tests.support.shopee_analytics import NOW, _daily, _line, _src

START = date(2026, 8, 1)
DAYS = [START + timedelta(days=i) for i in range(90)]
END = DAYS[-1]
#: the days whose ads report row arrived after the day was materialized
GAP_DAYS = frozenset(range(4, 90, 9))
AFFILIATE_EVERY = 3
ADS_GMV = 120_000  # placed GMV the ads report states per day
ADS_ORDERS = 1
ADS_SPEND = 20_000
AFF_COMMISSION = 5_000
#: days with a large order still in transit: the known-cost share is below 70 %, so the screen
#: withholds that day's profit (R1)
UNKNOWN_COST_DAYS = (10, 40)
ITEMS = {"3001": ("Sản phẩm A", "LA"), "3002": ("Sản phẩm B", "LB")}


@dataclass
class LongWindow:
    shop_id: uuid.UUID
    lines: list[ShopeeOrderLine]

    @property
    def ads_report_gmv(self) -> Decimal:
        return Decimal(ADS_GMV * len(DAYS))


def _lines(shop_id: uuid.UUID) -> list[ShopeeOrderLine]:
    out: list[ShopeeOrderLine] = []
    n = 0
    for i, day in enumerate(DAYS):
        n += 1
        out.append(_line(shop_id, n, day, "LA", deal=100_000, original=110_000))
        if i in UNKNOWN_COST_DAYS:
            n += 1
            out.append(
                _line(shop_id, n, day, "LA", deal=400_000, original=440_000, status="in_transit")
            )
        if i % AFFILIATE_EVERY == 0:
            n += 1
            out.append(
                _line(
                    shop_id, n, day, "LB", deal=60_000, original=66_000,
                    affiliate=True, commission=AFF_COMMISSION,
                )
            )  # fmt: skip
    return out


def _ads_row(shop_id: uuid.UUID, day: date) -> PlatformDailyMetric:
    return _daily(
        shop_id, day, "ads", "ads_roas_custom", impressions=2000, clicks=40, orders=ADS_ORDERS,
        gmv=ADS_GMV, order_type="placed", extra={"ads_expense": ADS_SPEND},
    )  # fmt: skip


def _daily_rows(shop_id: uuid.UUID, lines: list[ShopeeOrderLine]) -> list[PlatformDailyMetric]:
    rows: list[PlatformDailyMetric] = []
    for i, day in enumerate(DAYS):
        mine = [ln for ln in lines if ln.ordered_at.date() == day]
        orders = len({ln.order_ref for ln in mine})
        gmv = int(sum(ln.deal_price * ln.qty for ln in mine))
        rows += [
            _daily(shop_id, day, "total", "all", orders=orders, gmv=gmv, dataset="shop_overview"),
            _daily(
                shop_id, day, "product_card", "all", impressions=800, clicks=40,
                orders=orders, gmv=gmv,
            ),
        ]  # fmt: skip
        if i not in GAP_DAYS:
            rows.append(_ads_row(shop_id, day))
    return rows


def _rules(shop_id: uuid.UUID) -> list[ShopRule]:
    return [
        ShopRule(
            shop_id=shop_id, rule_key=key, scope_ref=sku, value=value,
            set_by="seller", set_at=NOW,
        )
        for sku in ("LA", "LB")
        for key, value in (("sku_cost", 30_000), ("packaging_cost", 1_000))
    ]  # fmt: skip


async def seed_long_window_shop(session: AsyncSession) -> LongWindow:
    """The 90-day shop, materialized, then its late ads rows (the gap days) ingested without a
    rebuild of those days."""
    user = await make_user(session)
    shop = await make_shop(session, user, platform="shopee", shop_name="Long Window Shop")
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
    session.add(affiliate_coverage(shop.id))  # GAP-ttlk-flags-stale
    await session.flush()
    from juli_backend.services.shopee_analytics import materialize

    await materialize.backfill_shop(session, shop.id)
    session.add_all([_ads_row(shop.id, DAYS[i]) for i in sorted(GAP_DAYS)])
    await session.flush()
    return LongWindow(shop.id, lines)


__all__ = [
    "DAYS",
    "END",
    "GAP_DAYS",
    "START",
    "UNKNOWN_COST_DAYS",
    "LongWindow",
    "seed_long_window_shop",
]
