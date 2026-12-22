"""SAPI-R2 Q204: voucher rule B (owner 2026-11-24) treats source ``api`` like ``extension``.

Shopee's order detail names no buyer voucher per line, so an API line post states 0 for it, just
as the Connector's does; the voucher arrives with the order's income. So:

- an API line post's 0 never clears a voucher the income split stored (it outranks the Connector,
  and a plain ranked write would replace the split with 0);
- the API income post splits ``order_shop_voucher`` / ``order_platform_voucher`` onto the
  order's lines that still hold 0 (Connector or API lines), by line value;
- a file import's value is still never touched.

Synthetic orders only.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from juli_backend.services.ingest.rate_limit import InMemoryRateGate, set_ingest_rate_gate
from tests.unit.test_ingest_order_discounts_1124a import (
    _income,
    _ingest,
    _line,
    _lines,
    _lines_body,
)
from tests.unit.test_shopee_file_datasets import _shop


@pytest.fixture(autouse=True)
def generous_gate():
    set_ingest_rate_gate(InMemoryRateGate())
    yield
    set_ingest_rate_gate(None)


API = {"source": "api", "source_version": "shopee-api-1"}


def _api(body: dict[str, Any], captured_at: str = "2026-11-03T03:00:00.000Z") -> dict[str, Any]:
    return body | API | {"captured_at": captured_at}


async def test_the_api_income_splits_the_vouchers_onto_api_lines_holding_0(session):
    shop = await _shop(session)
    await _ingest(
        session, shop, "order_lines", _api(_lines_body([_line(0, 60_000), _line(1, 40_000)]))
    )
    await _ingest(
        session, shop, "order_income", _api(_income(buyer_shop=5_000, buyer_platform=3_000))
    )
    first, second = await _lines(session, shop)
    assert (first.source, second.source) == ("api", "api")
    assert (first.shop_voucher_share, second.shop_voucher_share) == (Decimal(3_000), Decimal(2_000))
    assert (first.platform_voucher_share, second.platform_voucher_share) == (
        Decimal(1_800),
        Decimal(1_200),
    )


async def test_rank_a_later_api_line_0_keeps_the_connector_split_voucher(session):
    """Connector lines, Connector income (split), then the API's line post (rank 4 over 3) with
    its 0: the split stays, the line's provenance follows the API."""
    shop = await _shop(session)
    await _ingest(session, shop, "order_lines", _lines_body([_line(0, 50_000)]))
    await _ingest(session, shop, "order_income", _income(buyer_shop=9_000, buyer_platform=4_000))
    await _ingest(
        session,
        shop,
        "order_lines",
        # a real change (an identical body is the gateway's duplicate and never reaches a writer)
        _api(_lines_body([_line(0, 50_000, original_price=55_000)]), "2026-11-04T03:00:00.000Z"),
    )
    (line,) = await _lines(session, shop)
    assert (line.source, line.original_price) == ("api", Decimal(55_000))
    assert (line.shop_voucher_share, line.platform_voucher_share) == (
        Decimal(9_000),
        Decimal(4_000),
    )


async def test_rank_an_api_line_re_read_keeps_the_api_split_voucher(session):
    shop = await _shop(session)
    await _ingest(session, shop, "order_lines", _api(_lines_body([_line(0, 50_000)])))
    await _ingest(session, shop, "order_income", _api(_income(buyer_shop=9_000)))
    await _ingest(
        session,
        shop,
        "order_lines",
        _api(_lines_body([_line(0, 50_000, original_price=55_000)]), "2026-11-05T03:00:00.000Z"),
    )
    (line,) = await _lines(session, shop)
    assert (line.original_price, line.shop_voucher_share) == (Decimal(55_000), Decimal(9_000))


async def test_a_non_zero_api_line_value_still_follows_the_ranked_rule(session):
    shop = await _shop(session)
    await _ingest(session, shop, "order_lines", _lines_body([_line(0, 50_000)]))
    await _ingest(session, shop, "order_income", _income(buyer_shop=9_000))
    await _ingest(
        session,
        shop,
        "order_lines",
        _api(_lines_body([_line(0, 50_000, shop_voucher_share=8_000)]), "2026-11-04T03:00:00Z"),
    )
    (line,) = await _lines(session, shop)
    assert line.shop_voucher_share == Decimal(8_000)


async def test_the_api_income_never_touches_a_file_line(session):
    shop = await _shop(session)
    file_lines = _lines_body(
        [_line(0, 50_000, shop_voucher_share=7_000)],
        source="file",
        source_version="seller-centre-xlsx-1",
    )
    await _ingest(session, shop, "order_lines", file_lines)
    await _ingest(
        session, shop, "order_income", _api(_income(buyer_shop=9_000, buyer_platform=4_000))
    )
    (line,) = await _lines(session, shop)
    assert (line.shop_voucher_share, line.platform_voucher_share) == (Decimal(7_000), Decimal(0))
