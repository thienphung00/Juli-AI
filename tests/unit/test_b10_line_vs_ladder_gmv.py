"""G5 (B9-g11-line-vs-ladder-gmv): which order lines the ladder `line_gmv` adds.

The ladder / stored `line_gmv` adds every line that `counts_in_sales`: all statuses but the three
refund statuses, so a CANCELLED line is in it. An oracle that sums lines of EVERY status therefore
exceeds the ladder by exactly the value of the refund-status lines (a sample shop with none matches
to the đồng). Shopee's cancelled day total (registry `cancelled_gmv`) is its own figure; order
lines are never its fallback (a cancelled line can sit outside Shopee's total).
"""

from __future__ import annotations

from decimal import Decimal as D
from types import SimpleNamespace

from juli_backend.services.metrics.components import resolve_cancelled
from juli_backend.services.shopee_profit.order_profit import (
    REFUND_STATUSES,
    OrderStatus,
    counts_in_product_sales,
    counts_in_sales,
)

LINES = [
    (OrderStatus.DELIVERED, D(100_000)),
    (OrderStatus.CANCELLED, D(50_000)),
    (OrderStatus.RETURNED, D(90_000)),
    (OrderStatus.REFUNDED_ACCEPTED, D(95_000)),
]


def _lines() -> list[SimpleNamespace]:
    return [SimpleNamespace(status=s, order_value=v) for s, v in LINES]


def test_ladder_line_gmv_includes_cancelled_and_excludes_refund_statuses() -> None:
    ladder = sum((ln.order_value for ln in _lines() if counts_in_sales(ln)), D(0))
    every_status = sum((ln.order_value for ln in _lines()), D(0))
    refund_lines = sum((ln.order_value for ln in _lines() if ln.status in REFUND_STATUSES), D(0))
    assert ladder == D(150_000)  # delivered + cancelled
    assert every_status - ladder == refund_lines == D(185_000)


def test_a_product_never_counts_a_cancelled_line() -> None:
    product = sum((ln.order_value for ln in _lines() if counts_in_product_sales(ln)), D(0))
    assert product == D(100_000)


def test_cancelled_is_shopee_day_total_never_the_order_lines() -> None:
    # no total: unknown (Resolved.unknown, shown as a dash), never the 50,000 line sum
    assert resolve_cancelled(None).unknown is True
    got = resolve_cancelled(D(98_000))
    assert got.value == D(98_000) and got.unknown is False
