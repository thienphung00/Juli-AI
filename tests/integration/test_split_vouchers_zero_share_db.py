"""GAP-split-vouchers-zero-share-bump on Postgres: a voucher share that rounds to 0 leaves the line
(value and updated_at) untouched; the non-zero share is written with the stamp."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.services.ingest.income import split_order_vouchers
from tests.integration.test_blind_bumps_change_time_db import (
    DAY,
    OLD,
    SECOND,
    _age,
    _n,
    _provenance,
    _read,
    _run,
)
from tests.integration.test_ingest_two_tenant import juli_app_session
from tests.support.postgres import requires_postgres
from tests.support.shopee_analytics import _line

pytestmark = [requires_postgres]


async def _order(shop_id, owner_engine, *, deal: int = 90_000):
    n = _n()
    lines = []
    for line_no in (0, 1):
        line = _line(shop_id, n, DAY, f"S{line_no}", sku_only=False, deal=deal, original=deal)
        line.line_no, line.source = line_no, "extension"
        lines.append(line)
    async with juli_app_session() as session:
        async with with_shop_scope(session, shop_id):
            session.add_all(lines)
        await session.commit()
    for line in lines:
        _age(owner_engine, line.id)
    return lines


async def test_a_zero_share_keeps_the_line_on_postgres(shopee_tenants, owner_engine):
    a, _b = shopee_tenants
    first, last = await _order(a.shop_id, owner_engine)
    row = SimpleNamespace(
        order_ref=first.order_ref, order_shop_voucher=Decimal("0.01"), order_platform_voucher=None
    )
    prov = _provenance(a.shop_id, SECOND)
    await _run(a.shop_id, lambda s: split_order_vouchers(s, [row], prov))
    # largest-remainder cents: the tie cent goes to the earlier line, the last share is 0
    assert await _read(a.shop_id, first.id, "shop_voucher_share") == Decimal("0.01")
    assert await _read(a.shop_id, first.id, "updated_at") != OLD
    assert await _read(a.shop_id, last.id, "shop_voucher_share") == Decimal(0)
    assert await _read(a.shop_id, last.id, "updated_at") == OLD


async def test_an_all_zero_value_order_is_split_equally_on_postgres(shopee_tenants, owner_engine):
    # GAP-split-vouchers-zero-weights: before, zip(strict=True) raised and the post failed
    a, _b = shopee_tenants
    first, last = await _order(a.shop_id, owner_engine, deal=0)
    row = SimpleNamespace(
        order_ref=first.order_ref, order_shop_voucher=Decimal(3000), order_platform_voucher=None
    )
    prov = _provenance(a.shop_id, SECOND)
    await _run(a.shop_id, lambda s: split_order_vouchers(s, [row], prov))
    assert await _read(a.shop_id, first.id, "shop_voucher_share") == Decimal(1500)
    assert await _read(a.shop_id, last.id, "shop_voucher_share") == Decimal(1500)
