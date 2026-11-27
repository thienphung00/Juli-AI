"""Screen-text number format for backend-built strings a demo screen renders (owner #126/#127).

Services build some seller-facing strings in the old Vietnamese format ("15.000đ", "6,0%",
"8%"). Screens show the new one ("15,000 đ", "6.0 %", "8 %"): comma thousands, period
decimals, a space before the unit, a real minus. ``screen_text`` rewrites only a number that
carries a unit (``đ``, ``₫``, ``%``), so ids, SKUs, dates and product sizes are never touched.

The same values written to Excel, e-mails or the Connector never go through here: the
response middleware (``api/screen_text_middleware.py``) covers JSON answers of the demo and
ops screens only, and skips name / label fields (programme names the Connector types into
Shopee keep their format).
"""

from __future__ import annotations

import re
from typing import Any

MINUS = "−"

# sign, digits (dot thousands or plain), optional comma decimals, optional space, unit.
_TOKEN = re.compile(
    r"(?<![\w.,])(?P<sign>[-−]?)(?P<int>\d{1,3}(?:\.\d{3})+|\d+)(?:,(?P<dec>\d+))?"
    r"(?P<gap>\s?)(?P<unit>đ|₫|%)(?![^\W\d_])"
)
_SKIP_KEYS = ("label", "name")


def _convert(m: re.Match[str]) -> str:
    whole, dec, unit = m.group("int"), m.group("dec"), m.group("unit")
    if dec is not None and unit != "%":
        return m.group(0)  # "1,234 đ" is already the new format
    if dec is not None and len(dec) > 2:
        return m.group(0)  # "1,250 %" is a thousands group, not a decimal
    if "." in whole:
        whole = whole.replace(".", ",")
    elif dec is None and len(whole) > 3:
        whole = f"{int(whole):,}"
    number = f"{whole}.{dec}" if dec is not None else whole
    sign = MINUS if m.group("sign") else ""
    return f"{sign}{number} {unit}"


def screen_text(text: str) -> str:
    """One string in the screen format; text without a number-with-unit comes back as is."""
    return _TOKEN.sub(_convert, text)


def screen_json(value: Any, key: str | None = None) -> Any:
    """``screen_text`` on every string of a JSON value, except name / label fields."""
    if isinstance(value, str):
        if key is not None and key.lower().endswith(_SKIP_KEYS):
            return value
        return screen_text(value)
    if isinstance(value, list):
        return [screen_json(v, key) for v in value]
    if isinstance(value, dict):
        return {k: screen_json(v, k) for k, v in value.items()}
    return value
