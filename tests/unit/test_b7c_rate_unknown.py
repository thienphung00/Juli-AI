"""Batch 7 C2 (b6-gap-rate-below-step, b6-gap-evaluate-contribution-zero,
b6-gap-decomposition-aov). Synthetic figures only."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from juli_backend.services.shopee_profit import settled_fee_rates as sfr

FIRST = date(2026, 10, 20)


def _rows(n, fixed, base=100_000):
    return [
        (
            FIRST + timedelta(days=i),
            {sfr.FEE_FIXED: Decimal(base) * Decimal(fixed), sfr.FEE_PAYMENT: Decimal(0)},
            Decimal(base),
        )
        for i in range(n)
    ]


def test_a_rate_below_half_a_step_is_kept_not_rounded_to_a_fee_of_zero():
    # 0.2 % is under half of the 0.5-point step: the step rounding gave 0 and no rate at all
    got = sfr.learn(_rows(6, "0.002"))
    assert got.rates[sfr.FEE_FIXED] == Decimal("0.0020")
    assert got.stamp.startswith(f"{sfr.FEE_FIXED}=0.0020")


def test_a_rate_above_the_step_is_still_rounded_to_the_step():
    assert sfr.learn(_rows(6, "0.0123")).rates[sfr.FEE_FIXED] == Decimal("0.0100")


def test_a_code_the_shop_is_never_charged_has_no_rate():
    got = sfr.learn(_rows(6, "0"))
    assert sfr.FEE_FIXED not in got.rates and sfr.FEE_PAYMENT not in got.rates


def test_a_product_with_no_known_contribution_has_no_lost_profit_not_zero():
    from types import SimpleNamespace

    from juli_backend.services.shopee_recommendations.evaluate import hide_lost_profit

    window = Decimal(7)
    assert hide_lost_profit(SimpleNamespace(contribution=None), window) is None
    assert hide_lost_profit(SimpleNamespace(contribution=Decimal(700)), window) == Decimal(100)
    assert hide_lost_profit(None, window) == Decimal(0)  # no sale at all: nothing lost


def test_cancel_rate_with_only_some_days_stating_cancelled_uses_the_partial_total_days():
    from types import SimpleNamespace

    from juli_backend.services.shopee_analytics.loaders import cancel_rate_of

    def row(day, kind, orders, **extra):
        return SimpleNamespace(
            segment="all", day=date(2026, 11, day), order_type=kind, orders=orders, gmv=1,
            clicks=1, extra=extra,
        )  # fmt: skip

    rows = [
        row(1, "placed", 100),
        row(1, "confirmed", 90, cancelled_orders=4),
        row(2, "placed", 100),
        row(2, "confirmed", 70),  # this day states no cancelled total
    ]
    # the partial total (4 cancelled, the one day that states it) over that day's 100 placed;
    # the old rule mixed in 1 - 160/200 = 0.2
    assert cancel_rate_of(rows) == Decimal("0.04")
    assert cancel_rate_of(rows[2:]) == Decimal("0.3")  # no day states it: the flagged fallback
