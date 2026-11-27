"""PROTOTYPE number format for framed answers (owner #125 Q3c): comma thousands, period decimals.

"1,188,134 đ", "10.9 %", ROAS "3.99". Missing is "—", never 0.
"""

from __future__ import annotations

from datetime import date
from typing import Any

NODATA = "—"


def _num(v: Any) -> float | None:
    return None if v is None else float(v)


def money(v: Any) -> str:
    x = _num(v)
    return NODATA if x is None else f"{round(x):,} đ"


def signed_money(v: Any) -> str:
    x = _num(v)
    if x is None:
        return NODATA
    r = round(x)
    return f"{'+' if r > 0 else '−' if r < 0 else ''}{abs(r):,} đ"


def pct(v: Any, places: int = 1) -> str:
    x = _num(v)
    return NODATA if x is None else f"{x:,.{places}f} %"


def ratio(v: Any) -> str:
    x = _num(v)
    return NODATA if x is None else f"{x:,.2f}"


def count(v: Any, places: int = 0) -> str:
    x = _num(v)
    if x is None:
        return NODATA
    return f"{round(x):,}" if places == 0 else f"{x:,.{places}f}"


def day(d: date) -> str:
    return f"{d:%d/%m}"


def window(a: date, b: date) -> str:
    return f"{day(a)}–{day(b)}"
