"""GAP-updated-at-blind-bumps on Postgres: the affiliate order-line update and the combo parent
status move compare values (IS DISTINCT FROM) before moving ``order_lines.updated_at``.
Each test ages its line to OLD with the owner engine: "kept" means still OLD."""

from __future__ import annotations

import random
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import select, text, update

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.models.shopee_profit import ShopeeOrderLine
from juli_backend.services.ingest.combo_parent import _move_status
from juli_backend.services.ingest.writers import write_affiliate_lines
from tests.integration.test_ingest_two_tenant import juli_app_session
from tests.support.postgres import requires_postgres
from tests.support.shopee_analytics import _line
from tests.unit.test_p96_kol_affiliate_lines import _report

pytestmark = [requires_postgres]

OLD = datetime(2026, 1, 1, 0, 0)  # naive UTC; no write stamps this
FIRST = datetime(2026, 11, 6, 9, 0)
SECOND = datetime(2026, 11, 7, 9, 0)
DAY = date(2026, 10, 1)


def _n() -> int:
    """An order number no other test in the run uses (order_ref = its 32-hex form)."""
    return random.randrange(10**6, 10**9)


def _provenance(shop_id, stamp: datetime) -> dict:
    return {
        "shop_id": shop_id, "platform": "shopee", "source": "extension", "source_rank": 2,
        "source_version": "0.3.54", "raw_payload_id": None, "updated_at": stamp,
    }  # fmt: skip


async def _stored(shop_id, n: int, owner_engine, **over) -> ShopeeOrderLine:
    line = _line(shop_id, n, DAY, "1001", sku_only=False, **over)
    async with juli_app_session() as session:
        async with with_shop_scope(session, shop_id):
            session.add(line)
        await session.commit()
    _age(owner_engine, line.id)
    return line


def _age(owner_engine, line_id) -> None:
    t = ShopeeOrderLine.__table__
    with owner_engine.begin() as conn:
        conn.execute(text("SET LOCAL TIME ZONE 'UTC'"))
        conn.execute(update(t).where(t.c.id == line_id).values(updated_at=OLD))


async def _read(shop_id, line_id, column: str):
    t = ShopeeOrderLine.__table__
    async with juli_app_session() as session:
        async with with_shop_scope(session, shop_id):
            got = await session.scalar(select(t.c[column]).where(t.c.id == line_id))
    if isinstance(got, datetime) and got.tzinfo:
        return got.astimezone(UTC).replace(tzinfo=None)
    return got


async def _run(shop_id, write) -> None:
    async with juli_app_session() as session:
        async with with_shop_scope(session, shop_id):
            await write(session)
        await session.commit()


async def test_an_identical_affiliate_report_keeps_the_change_time(shopee_tenants, owner_engine):
    a, _b = shopee_tenants
    n = _n()
    line = await _stored(a.shop_id, n, owner_engine)
    prov1, prov2 = _provenance(a.shop_id, FIRST), _provenance(a.shop_id, SECOND)
    await _run(a.shop_id, lambda s: write_affiliate_lines(s, [_report(n)], None, prov1))
    assert await _read(a.shop_id, line.id, "updated_at") != OLD  # a real first change
    _age(owner_engine, line.id)
    await _run(a.shop_id, lambda s: write_affiliate_lines(s, [_report(n)], None, prov2))
    assert await _read(a.shop_id, line.id, "updated_at") == OLD


async def test_a_changed_affiliate_commission_moves_the_change_time(shopee_tenants, owner_engine):
    a, _b = shopee_tenants
    n = _n()
    line = await _stored(a.shop_id, n, owner_engine)
    prov1, prov2 = _provenance(a.shop_id, FIRST), _provenance(a.shop_id, SECOND)
    await _run(a.shop_id, lambda s: write_affiliate_lines(s, [_report(n)], None, prov1))
    _age(owner_engine, line.id)
    changed = _report(n, cost=Decimal(6_000))
    await _run(a.shop_id, lambda s: write_affiliate_lines(s, [changed], None, prov2))
    assert await _read(a.shop_id, line.id, "updated_at") != OLD
    assert await _read(a.shop_id, line.id, "commission") == Decimal(6_000)


def _posted(status: str, line: ShopeeOrderLine) -> SimpleNamespace:
    return SimpleNamespace(status=status, paid_at=line.paid_at, completed_at=line.completed_at)


async def test_an_identical_combo_status_read_keeps_the_change_time(shopee_tenants, owner_engine):
    a, _b = shopee_tenants
    line = await _stored(a.shop_id, _n(), owner_engine, status="delivered", promo_kind="bundle")
    prov = _provenance(a.shop_id, SECOND)
    posted = [_posted("delivered", line)]
    await _run(a.shop_id, lambda s: _move_status(s, posted, [line], {}, prov))
    assert await _read(a.shop_id, line.id, "updated_at") == OLD


async def test_a_new_combo_status_moves_the_change_time(shopee_tenants, owner_engine):
    a, _b = shopee_tenants
    line = await _stored(a.shop_id, _n(), owner_engine, status="in_transit", promo_kind="bundle")
    prov = _provenance(a.shop_id, SECOND)
    posted = [_posted("delivered", line)]
    await _run(a.shop_id, lambda s: _move_status(s, posted, [line], {}, prov))
    assert await _read(a.shop_id, line.id, "updated_at") != OLD
    assert await _read(a.shop_id, line.id, "status") == "delivered"
