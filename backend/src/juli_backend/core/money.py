"""Money rules for VND and rates -- the one place they are decided (kernel X, R1, D461).

- Amounts that Shopee charges (fee components, ads allocation) and floor prices round to
  whole đồng, half up.
- A discount offered to buyers rounds DOWN to a step (1.000đ) so the seller never offers
  more than the floor allows.
- Percent-point outputs (``*_pct``) round half up to 0.1.
- Two divisions, on purpose: ``safe_div`` is None only for a divisor == 0 (a negative divisor
  divides); ``rate_div`` is None for a missing part or a divisor <= 0 (a rate over nothing or
  over a negative base is no rate). Swapping one for the other changes a number (D453).
- Two coercions of stored / JSON values: ``opt_decimal`` keeps None, ``dec_or_zero`` reads None
  as 0. Both go through ``str`` so a float 0.1 is ``Decimal("0.1")``.

Pure: no database, no business meaning. ``services.shopee_profit.money`` re-exports these.
"""

from __future__ import annotations

from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from typing import Any

ZERO = Decimal(0)
ONE = Decimal(1)
DISCOUNT_STEP = Decimal(1000)
_SIX_PLACES = Decimal("0.000001")


def to_dong(value: Decimal) -> Decimal:
    return value.quantize(ONE, rounding=ROUND_HALF_UP)


def round_down_to(value: Decimal, step: Decimal = DISCOUNT_STEP) -> Decimal:
    if step <= 0:
        raise ValueError("step must be positive")
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def pct_points(rate: Decimal | None, places: str = "0.1") -> Decimal | None:
    if rate is None:
        return None
    return (rate * 100).quantize(Decimal(places), rounding=ROUND_HALF_UP)


def safe_div(numerator: Decimal, denominator: Decimal) -> Decimal | None:
    return None if denominator == 0 else numerator / denominator


def rate_div(numerator: Decimal | None, denominator: Decimal | None) -> Decimal | None:
    """``numerator / denominator``; None when either is None or the denominator is <= 0."""
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return numerator / denominator


def opt_decimal(value: Any) -> Decimal | None:
    """A stored or JSON number as ``Decimal`` (through ``str``); None stays None."""
    return None if value is None else Decimal(str(value))


def opt_decimal_6dp(value: Any) -> Decimal | None:
    """A float-ish number as ``Decimal`` at 6 places (through ``repr(float)``); None stays None."""
    return None if value is None else Decimal(repr(float(value))).quantize(_SIX_PLACES)


def opt_float(value: Decimal | None) -> float | None:
    """A ``Decimal`` as ``float`` for JSON-ready output; None stays None."""
    return None if value is None else float(value)


def dec_or_zero(value: Any) -> Decimal:
    """A stored or JSON number as ``Decimal`` (through ``str``); None reads as 0."""
    return ZERO if value is None else Decimal(str(value))
