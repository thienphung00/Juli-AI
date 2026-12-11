"""The base a %GIẢM is taken off (B10-hotfix-pct-current-price-x, TD-07).

A leaf module on purpose: the evaluator, the builder's translate / variations and the builder
service all read it, and the builder already imports the evaluator.
"""

from __future__ import annotations

from typing import TypeVar

T = TypeVar("T")

#: Q97 + owner 07/12 (TD-07): %GIẢM of Flash Sale Của Shop and Chương Trình Của Shop is taken off
#: the CURRENT selling price (a running programme included), never Giá gốc. Shopee's own
#: programmes (program_registration) keep Giá gốc (not asked).
CURRENT_PRICE_KINDS = frozenset({"product_discount", "flash_sale"})
#: off the current price any whole percent lowers what buyers pay today
MIN_DISCOUNT_PCT = 1


def discount_base(kind: str, current: T | None, listed: T | None) -> T | None:
    """THE base a %GIẢM is taken off: the current selling price for ``CURRENT_PRICE_KINDS``
    (``None`` when unknown: never a list-price stand-in), else Giá gốc."""
    return current if kind in CURRENT_PRICE_KINDS else listed
