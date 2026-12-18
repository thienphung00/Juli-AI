"""B10-empty-completed-at-x (Q172, verifier F1) on real Postgres, as ``juli_app``: the order-line
upsert (``writers.upsert_line_values``, SQL ON CONFLICT) fills a stored delivered line's NULL
``completed_at`` from a later Connector post that carries it, a later post without one never
clears it, and at equal rank a newer non-null value replaces the stored one (the newest read
wins; the ranked rule, ``rank_guard.ranked_set``). Synthetic tenants; rows rolled back per tenant
fixture."""

from __future__ import annotations

from datetime import datetime

from tests.integration.test_ingest_two_tenant import shopee_tenants
from tests.integration.test_shopee_precedence_db import _order_line, _query, _write_lines
from tests.support.postgres import requires_postgres

pytestmark = [requires_postgres]

__all__ = ["shopee_tenants"]  # the module fixture, used below

FIRST = datetime(2026, 10, 12, 9, 0)
LATER = datetime(2026, 10, 13, 9, 0)


async def _completed(shop_id, ref: str):
    rows = await _query(
        shop_id,
        "SELECT (completed_at AT TIME ZONE 'Asia/Ho_Chi_Minh') FROM public.order_lines "
        "WHERE order_ref = :r",
        r=ref,
    )
    return rows[0][0]


async def test_a_later_post_fills_an_empty_completion_time(shopee_tenants):
    shop = shopee_tenants[0].shop_id
    ref = "e" * 32
    await _write_lines(shop, "extension", [_order_line(ref)])
    assert await _completed(shop, ref) is None
    await _write_lines(shop, "extension", [_order_line(ref, completed_at=FIRST)])
    assert await _completed(shop, ref) == FIRST


async def test_a_post_without_a_completion_time_never_clears_it(shopee_tenants):
    shop = shopee_tenants[0].shop_id
    ref = "f" * 32
    await _write_lines(shop, "extension", [_order_line(ref, completed_at=FIRST)])
    await _write_lines(shop, "extension", [_order_line(ref)])
    assert await _completed(shop, ref) == FIRST


async def test_at_equal_rank_the_newest_read_wins(shopee_tenants):
    shop = shopee_tenants[0].shop_id
    ref = "9" * 32
    await _write_lines(shop, "extension", [_order_line(ref, completed_at=FIRST)])
    await _write_lines(shop, "extension", [_order_line(ref, completed_at=LATER)])
    assert await _completed(shop, ref) == LATER
