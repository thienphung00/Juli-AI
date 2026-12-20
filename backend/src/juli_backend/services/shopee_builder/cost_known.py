"""U1 (owner 2026-11-17): ONE answer to "does this listing have a real giá vốn?", read by the
product picker ("có giá vốn" / "thiếu giá vốn") and by the result ("Chưa có giá vốn trong Thông số
shop"), so the two never disagree. The profit engine decides: a listing is costed when every SKU
on its order lines was costed from a real rule, not from the assumed fallback."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol

from juli_backend.services.shopee_profit.order_profit import OrderLine


class _Costs(Protocol):
    def cogs_is_real(self, key: str) -> bool: ...


class _LineCosts(Protocol):
    def line_is_real(self, line: OrderLine) -> bool: ...


def skus_costed(costs: _Costs, skus: Iterable[str]) -> bool | None:
    """True / False for a listing with order lines; None when it has none (the seller's rules
    for its variations then decide)."""
    keys = list(skus)
    if not keys:
        return None
    return all(costs.cogs_is_real(s) for s in keys)


def lines_costed(costs: _LineCosts, lines: Iterable[OrderLine]) -> bool | None:
    """:func:`skus_costed` per order LINE (ETL-G3, owner 2026-12-20): a pack-unknown line is
    assumed even when its SKU's cost is real, so its listing is not costed."""
    got = list(lines)
    if not got:
        return None
    return all(costs.line_is_real(ln) for ln in got)
