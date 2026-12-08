"""The fee rates a platform charged a shop's own settled orders, learned for the orders that have
no settlement yet (B6-2): the same idea as the Shopee learned rates in
``shopee_analytics/fee_table.py`` (newest rows weigh most, minimum rows, window), for a platform
whose settlements carry the fee columns but whose fee schedule Juli does not hold (TikTok).

``rate(code) = sum(w * fee) / sum(w * base)`` over the shop's settled orders of the newest
:data:`FEE_LEARN_DAYS`, ``base`` = the order's lines' fee base (``buyer_paid``), an order's weight
halving every :data:`FEE_ITEM_HALF_LIFE_DAYS`. A code with fewer than :data:`FEE_LEARN_MIN_ROWS`
usable orders has no rate. No rate at all = :attr:`SettledFeeRates.empty`: the fee of an unsettled
order is unknown (never a constant, never another platform's formula). Every number lives in
``services/metrics/registry.py``; no shop and no platform is named here.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.shopee_profit import ShopeeOrderIncome, ShopeeOrderLine
from juli_backend.services.metrics.registry import (
    FEE_ITEM_HALF_LIFE_DAYS,
    FEE_ITEM_RATE_STEP,
    FEE_LEARN_DAYS,
    FEE_LEARN_MIN_ROWS,
)
from juli_backend.services.shopee_profit.income import (
    FEE_FIXED,
    FEE_OTHER,
    FEE_PAYMENT,
    FEE_SERVICE,
)
from juli_backend.services.shopee_profit.order_profit import OrderStatus

#: the settlement fee columns a rate is learned for, in the order they are shown: every column the
#: settled profit charges as ``fees`` (B6-12: ``fee_other`` too, so estimate and settled agree).
#: Affiliate commission is per order (an affiliate order only), never a shop-wide rate; ad spend
#: taken from revenue (``fee_nttd``) is ads, not a fee.
LEARNED_CODES = (FEE_FIXED, FEE_SERVICE, FEE_PAYMENT, FEE_OTHER)
#: newest settlements read per shop
LEARN_ROWS = 3000
#: a learned schedule applies to every order (the version starts before any order)
#: platforms whose orders carry the platform's own settlement fees (no Shopee seed)
SETTLEMENT_ONLY_PLATFORMS = frozenset({"tiktok"})
EPOCH = date(2000, 1, 1)
#: one settled order: (order day, {fee code: amount the seller bore or None}, fee base)
SettledOrder = tuple[date | None, Mapping[str, Decimal | None], Decimal | None]


@dataclass(frozen=True)
class SettledFeeRates:
    rates: Mapping[str, Decimal] = field(default_factory=dict)

    @property
    def empty(self) -> bool:
        return not self.rates

    @property
    def stamp(self) -> str:
        """The text a stored day carries for the estimate it used; another text = stale day."""
        if not self.rates:
            return "none"
        return ";".join(
            f"{code}={self.rates[code]}" for code in LEARNED_CODES if code in self.rates
        )

    def components(self) -> tuple[dict[str, Any], ...]:
        """The ``platform_fee_formulas.components`` shape: one percentage component per rate, on
        the buyer-paid base the rate was learned on."""
        return tuple(
            {"code": code, "kind": "pct", "base": "buyer_paid", "rate": str(self.rates[code])}
            for code in LEARNED_CODES
            if code in self.rates
        )


def _weight(newest: date, day: date) -> Decimal:
    return Decimal(repr(0.5 ** ((newest - day).days / FEE_ITEM_HALF_LIFE_DAYS)))


def learn(orders: Iterable[SettledOrder]) -> SettledFeeRates:
    """The shop's rates from its settled orders (see the module docstring)."""
    dated = [(d, fees, b) for d, fees, b in orders if d is not None and b is not None and b > 0]
    if not dated:
        return SettledFeeRates()
    newest = max(d for d, _, _ in dated if d is not None)
    start = newest - timedelta(days=FEE_LEARN_DAYS)
    rates: dict[str, Decimal] = {}
    for code in LEARNED_CODES:
        used = [
            (d, fee, b)
            for d, fees, b in dated
            if d is not None and d >= start and (fee := fees.get(code)) is not None and fee >= 0
        ]
        if len(used) < FEE_LEARN_MIN_ROWS:
            continue
        fee_sum = base_sum = Decimal(0)
        for d, fee, b in used:
            w = _weight(newest, d)
            fee_sum += w * fee
            base_sum += w * b
        if base_sum <= 0:
            continue
        # F5: rounded to Shopee's item-rate step (0.5 points), so a new settlement moves the
        # stamp (and rebuilds the stored days) only when a rate really moves
        raw = fee_sum / base_sum
        steps = (raw / FEE_ITEM_RATE_STEP).quantize(Decimal(1), rounding=ROUND_HALF_UP)
        rate = (steps * FEE_ITEM_RATE_STEP).quantize(Decimal("0.0001"))
        if rate == 0:
            # batch 7 C2: a rate below half a step (up to 0.25 point) rounded to 0 and the fee was
            # charged 0. Shopee falls back to its seed there; TikTok has no seed, its own learned
            # rate is the stand-in, kept at the stored precision
            rate = raw.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        if Decimal(0) < rate < 1:
            rates[code] = rate
    return SettledFeeRates(rates)


async def load(session: AsyncSession, shop_id: uuid.UUID, platform: str) -> SettledFeeRates:
    """:func:`learn` over the shop's newest settled orders of ``platform`` (its own rows only)."""
    from juli_backend.services.shopee_analytics.loaders import item_fee_base

    line, inc = ShopeeOrderLine, ShopeeOrderIncome
    base = (
        select(line.order_ref, func.sum(item_fee_base(line)).label("base"))
        .where(
            line.shop_id == shop_id,
            line.platform == platform,
            # F4: only the lines that carry fees are in the base (no cancelled / returned line)
            line.status == OrderStatus.DELIVERED.value,
        )
        .group_by(line.order_ref)
        .subquery()
    )
    stmt = (
        select(
            inc.ordered_on,
            inc.fee_fixed,
            inc.fee_service,
            inc.fee_payment,
            inc.fee_other,
            base.c.base,
        )
        .join(base, base.c.order_ref == inc.order_ref)
        .where(inc.shop_id == shop_id, inc.platform == platform)
        .order_by(inc.ordered_on.desc().nulls_last())
        .limit(LEARN_ROWS)
    )
    rows = (await session.execute(stmt)).all()
    return learn(
        (r[0], {FEE_FIXED: r[1], FEE_SERVICE: r[2], FEE_PAYMENT: r[3], FEE_OTHER: r[4]}, r[5])
        for r in rows
    )
