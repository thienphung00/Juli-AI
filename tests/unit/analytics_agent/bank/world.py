"""The bank's shop: `seed_reco_shop` (three products, two weeks of orders, traffic, ads, a group
campaign, vouchers, the seller's costs) plus what Chat cases need beside it: a stock-out and an
unlisting in the stock history, one open draft card, and the Connector's voucher-list settings
(two vouchers). Every figure is invented. Seeded once per session into a SQLite file; the bank
only reads it."""

from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from juli_backend.models.platform_data import PlatformPromotion
from juli_backend.models.sc_advisor import ScKeywordSnapshot
from juli_backend.models.shop_proposals import ShopProposal
from juli_backend.models.shopee_metrics import (
    ShopeeProductMetricsDaily,
    ShopeeShopMetricsDaily,
    ShopeeSourceMetricsDaily,
)
from juli_backend.models.stock_alert import ShopeeStockHistory
from tests.support.shopee_analytics import CUR_END, CUR_START
from tests.support.shopee_reco import seed_reco_shop

SQLITE_MAP = {"schema_translate_map": {"ops": None, "bronze": None, "gold": None, "silver": None}}


def extras(sid: uuid.UUID) -> list[Any]:
    now = datetime.now(UTC).replace(tzinfo=None)
    out: list[Any] = [
        ShopeeStockHistory(
            shop_id=sid,
            item_id="1001",
            variation_id="",
            read_at=datetime(2026, 10, 5, 10),
            available=0,
            sellable=0,
            listing_status="normal",
        ),
        ShopeeStockHistory(
            shop_id=sid,
            item_id="1002",
            variation_id="",
            read_at=datetime(2026, 10, 6, 10),
            available=5,
            sellable=5,
            listing_status="unlisted",
        ),
        ShopProposal(
            shop_id=sid,
            platform="shopee",
            cycle="c1",
            kind="price",
            subject_type="item",
            item_id="1001",
            subject_label="Synthetic",
            change_before={},
            change_after={"x": 1},
            reason="synthetic",
            status="draft",
            code="JC-2610-0001",
            created_at=now,
            updated_at=now,
        ),
    ]
    for vid, name, amount in ((11, "SYN Giảm 5k", 5_000), (12, "SYN Giảm 10k", 10_000)):
        out.append(
            PlatformPromotion(
                shop_id=sid,
                platform="shopee",
                promo_type="voucher",
                program_name=name,
                starts_at=datetime.combine(CUR_START, datetime.min.time()),
                ends_at=datetime.combine(CUR_END, datetime.min.time()),
                ordinal=0,
                period_start=CUR_END,
                period_end=CUR_END,
                order_type="none",
                extra={"voucher_id": vid, "discount_amount": amount, "min_spend": 50_000},
                source="connector",
                source_rank=1,
                source_version="syn-1",
                captured_at=datetime.combine(CUR_END, datetime.min.time()),
                updated_at=now,
            )
        )
    out += keyword_rows(sid)
    return out


LONG_START = date(2026, 6, 1)
LONG_END = date(2026, 10, 7)
#: the long world: item 1002 has no traffic rows on these days (missing, not 0)
LONG_GAP = (date(2026, 8, 10), date(2026, 8, 14))


def long_history(sid: uuid.UUID) -> list[Any]:
    """The `long` world (B10 traffic table): the shop's days from `LONG_START` up to the day the
    seeded fortnight starts (shop totals + two products' orders), and per-product traffic rows
    for items 1001 and 1002 on every day to `LONG_END` (invented, deterministic figures)."""
    first_seeded = date(2026, 9, 24)
    out: list[Any] = []
    for i in range((LONG_END - LONG_START).days + 1):
        day = LONG_START + timedelta(days=i)
        if day < first_seeded:
            out.append(
                ShopeeShopMetricsDaily(
                    shop_id=sid,
                    day=day,
                    order_type="confirmed",
                    gmv=275_000,
                    orders=5,
                    units=5,
                    views=1000 + i % 7,
                    product_clicks=60 + i % 3,
                    complete=True,
                    sources={},
                    detail={},
                )
            )
            for item, orders in (("1001", 2 + i % 2), ("1002", 1)):
                out.append(
                    ShopeeProductMetricsDaily(
                        shop_id=sid,
                        day=day,
                        order_type="confirmed",
                        item_id=item,
                        gmv=100_000 * orders,
                        orders=orders,
                        units=orders,
                        source="order_lines",
                    )
                )
        for item, views, clicks in (("1001", 600 + i % 5, 30 + i % 3), ("1002", 300, 12)):
            if item == "1002" and LONG_GAP[0] <= day <= LONG_GAP[1]:
                continue
            out.append(
                ShopeeSourceMetricsDaily(
                    shop_id=sid,
                    day=day,
                    item_id=item,
                    source="the_san_pham_khac",
                    views=views,
                    clicks=clicks,
                    orders=0,
                    gmv=0,
                )
            )
    return out


#: SCA-U2: the shop's Top Từ Khóa: two categories in the newest read week, and an older week
#: (other keywords, other counts) that Chat must never show
KEYWORD_WEEKS = (
    (date(2026, 9, 28), date(2026, 9, 29), (("100", "Thời trang nữ", (("áo cũ", 111),)),)),
    (
        date(2026, 10, 5),
        date(2026, 10, 6),
        (
            (
                "100",
                "Thời trang nữ",
                (("áo thun", 12000), ("váy xoè", 9100), ("quần ống rộng", 640)),
            ),
            ("200", "Đồ gia dụng", (("nồi chiên", 8000), ("hộp cơm", 4500))),
        ),
    ),
)


def keyword_rows(sid: uuid.UUID) -> list[Any]:
    out: list[Any] = []
    for week, read_on, cats in KEYWORD_WEEKS:
        for cat_id, cat_name, words in cats:
            for rank, (keyword, count) in enumerate(words, start=1):
                out.append(
                    ScKeywordSnapshot(
                        shop_id=sid,
                        l1_cat_id=cat_id,
                        l1_cat_name=cat_name,
                        rank=rank,
                        keyword=keyword,
                        search_cnt=count,
                        read_on=read_on,
                        read_week=week,
                        collected_at=datetime.combine(read_on, datetime.min.time()),
                    )
                )
    return out


async def seed_into(session: AsyncSession) -> uuid.UUID:
    seeded = await seed_reco_shop(session)
    session.add_all(extras(seeded.shop_id))
    await session.flush()
    return seeded.shop_id


def build_sqlite(path: Path, *, tiktok: bool = False, long: bool = False) -> uuid.UUID:
    """Create every table in a SQLite file and seed the bank's shop; returns its id. `tiktok`
    is the TikTok variant: the same days, with the ads spend UNKNOWN (NULL, not 0) everywhere,
    as a TikTok shop without an ads scope has it. `long`: the same shop with months of earlier
    history and per-product traffic rows (B10: any-window traffic table)."""
    from juli_backend.database.database import Base

    async def go() -> uuid.UUID:
        eng = create_async_engine(f"sqlite+aiosqlite:///{path}", execution_options=SQLITE_MAP)
        async with eng.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(eng, expire_on_commit=False)() as s:
            sid = await seed_into(s)
            if long:
                s.add_all(long_history(sid))
                await s.flush()
            if tiktok:
                for sql in (
                    "update shop_metrics_daily set ads_spend = null, ads_gmv = null",
                    "update product_metrics_daily set ads_spend = null, ads_gmv = null",
                ):
                    await s.execute(text(sql))
            await s.commit()
        await eng.dispose()
        return sid

    return asyncio.run(go())


@asynccontextmanager
async def sqlite_factory(path: Path):
    """A read session factory over the seeded file (one engine per test)."""
    eng = create_async_engine(
        f"sqlite+aiosqlite:///{path}", execution_options=SQLITE_MAP, poolclass=NullPool
    )
    mk = async_sessionmaker(eng, expire_on_commit=False)

    @asynccontextmanager
    async def factory():
        async with mk() as s:
            yield s

    try:
        yield factory
    finally:
        await eng.dispose()
