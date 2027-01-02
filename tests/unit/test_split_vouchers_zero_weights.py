"""GAP-split-vouchers-zero-weights + GAP-split-vouchers-negative-share (S1 under D684, 2027-01-02):
the ingest voucher split uses shopee_profit.split_amount, the profit layer's own rule (ONE-CALC).
- An order whose lines are all worth 0 (gifts, samples) gets the voucher split equally. Before,
  _shares returned [] and zip(strict=True) raised, failing the whole income post.
- Cents by largest remainder, never negative. Before, the last line took the rounding rest,
  which could be negative (0.03 over 5 equal lines -> -0.01).
- The shares add up to the voucher, so Ưu đãi counts in full at order and shop level."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import select

from juli_backend.models.shopee_profit import ShopeeOrderLine
from juli_backend.services.ingest.income import resplit_order_vouchers, split_order_vouchers
from juli_backend.services.shopee_profit.income import split_amount
from tests.support.shopee_analytics import _line
from tests.unit.test_shopee_file_datasets import _shop
from tests.unit.test_split_vouchers_zero_share import _provenance

DAY = date(2026, 10, 1)


async def _order(session, shop, n: int, count: int, *, deal: int) -> list[ShopeeOrderLine]:
    lines = []
    for line_no in range(count):
        line = _line(shop.id, n, DAY, f"S{line_no}", sku_only=False, deal=deal, original=deal)
        line.line_no, line.source = line_no, "extension"
        lines.append(line)
    session.add_all(lines)
    await session.commit()
    return lines


async def _shares_of(session, lines) -> list[Decimal]:
    got = dict(
        (
            await session.execute(
                select(ShopeeOrderLine.id, ShopeeOrderLine.shop_voucher_share).where(
                    ShopeeOrderLine.id.in_([ln.id for ln in lines])
                )
            )
        ).all()
    )
    return [got[ln.id] for ln in lines]


def _voucher(ref: str, amount: str) -> SimpleNamespace:
    return SimpleNamespace(
        order_ref=ref, order_shop_voucher=Decimal(amount), order_platform_voucher=None
    )


async def test_an_all_zero_value_order_is_split_equally_and_the_post_goes_through(session):
    shop = await _shop(session)
    gifts = await _order(session, shop, 21, 2, deal=0)
    normal = await _order(session, shop, 22, 2, deal=90_000)
    rows = [_voucher(gifts[0].order_ref, "3000"), _voucher(normal[0].order_ref, "2000")]
    filled = await split_order_vouchers(session, rows, _provenance(shop.id))  # before: ValueError
    await session.commit()
    assert filled == 4
    assert await _shares_of(session, gifts) == [Decimal("1500.00"), Decimal("1500.00")]
    assert await _shares_of(session, normal) == [Decimal("1000.00"), Decimal("1000.00")]


async def test_no_line_share_is_negative_and_the_shares_add_up(session):
    shop = await _shop(session)
    lines = await _order(session, shop, 23, 5, deal=90_000)
    await split_order_vouchers(
        session, [_voucher(lines[0].order_ref, "0.03")], _provenance(shop.id)
    )
    await session.commit()
    shares = await _shares_of(session, lines)
    assert min(shares) >= 0  # before: the last line held -0.01
    assert shares == [Decimal("0.01")] * 3 + [Decimal(0)] * 2
    assert sum(shares) == Decimal("0.03")  # Ưu đãi counts in full at order level


async def test_resplit_of_an_all_zero_value_order_does_not_raise(session):
    shop = await _shop(session)
    gifts = await _order(session, shop, 24, 2, deal=0)
    gifts[0].shop_voucher_share = Decimal(3000)
    await session.commit()
    await resplit_order_vouchers(session, shop.id, "shopee", {gifts[0].order_ref})
    await session.commit()
    assert await _shares_of(session, gifts) == [Decimal("1500.00"), Decimal("1500.00")]


def test_ingest_and_the_profit_layer_split_the_same_way():
    # ONE-CALC: the rule the engine uses for the settlement voucher (attach_income/split_income)
    assert split_amount(Decimal(3000), [Decimal(0), Decimal(0)]) == [Decimal(1500)] * 2
    assert (
        split_amount(Decimal("0.03"), [Decimal(1)] * 5) == [Decimal("0.01")] * 3 + [Decimal(0)] * 2
    )
