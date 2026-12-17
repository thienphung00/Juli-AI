"""Old path of the kernel money rules (R1, D484 Q1): a shim, same objects as ``core.money``.

New code imports ``juli_backend.core.money``; ``tests/unit/test_core_money.py`` blocks new
importers of this path (ratchet) until the shims are removed after Wave C.
"""

from __future__ import annotations

from juli_backend.core.money import (
    DISCOUNT_STEP,
    ONE,
    ZERO,
    dec_or_zero,
    opt_decimal,
    pct_points,
    rate_div,
    round_down_to,
    safe_div,
    to_dong,
)

__all__ = [
    "DISCOUNT_STEP",
    "ONE",
    "ZERO",
    "dec_or_zero",
    "opt_decimal",
    "pct_points",
    "rate_div",
    "round_down_to",
    "safe_div",
    "to_dong",
]
