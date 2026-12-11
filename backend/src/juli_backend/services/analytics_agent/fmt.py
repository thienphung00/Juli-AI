"""Number formats and direction data for every value shown to the seller (E7).

Owner #126/#127: comma thousands, period decimals. Money 8,728,160 đ, margin 42.8 %, rates
3.07 %, ROAS 3.41. Direction is data (up / down / flat) for the UI to colour; the text carries
the arrow. This is the Chat / screen formatter only: Excel exports, emails and the Connector
keep their own formats.
"""

from __future__ import annotations

from typing import Any

MONEY = {
    "gmv",
    "aov",
    "profit",
    "ads_spend",
    "ads_gmv",
    "net_revenue",
    "cost",
    "cost_total",
    "cost_offers",
}
RATE2 = {"ctr", "ctor"}
#: one missing number (owner #110 rule 7): a dash, never "0" and never a sentence in a tile
NODATA = "—"
#: owner #110 rule 4: a change measured on a thin base reads this, never a % of a near-empty base
THIN_BASE_VI = "Kỳ trước chưa đủ dữ liệu"
#: a count before under this is thin (đơn, lượt xem ...)
THIN_COUNT = 5
#: an amount that grew more than this many times over its base is measured on a thin base
THIN_RATIO = 5.0
COUNT_METRICS = {"orders", "units", "views", "clicks"}


def integer(v: float) -> str:
    """8728160 -> "8,728,160"; a negative keeps a real minus (U+2212)."""
    r = round(v)
    return ("\u2212" if r < 0 else "") + f"{abs(r):,}"


def decimal(v: float, places: int) -> str:
    """1234.5 -> "1,234.5"; a negative keeps a real minus unless it rounds to zero."""
    body = f"{abs(v):,.{places}f}"
    return ("\u2212" if v < 0 and body.strip("0.,") else "") + body


def value(metric: str, v: float | None) -> str:
    """One metric value in the app's format. Fractions for rates; None = no data, never 0."""
    if v is None:
        return NODATA
    if metric in RATE2:
        return decimal(100 * v, 2) + " %"
    if metric in (
        "margin",
        "margin_gross",
        "margin_contribution",
        "cost_ratio",
    ):  # a share, shown as % (never "0")
        return decimal(100 * v, 1) + " %"
    if metric in ("roas", "roas_break_even"):
        return decimal(v, 2)
    if metric in MONEY:
        return integer(v) + " đ"
    return integer(v)


def count(v: float | None) -> str:
    """#137 (2): a count the maths keeps in decimals (orders attributed to a campaign, orders a
    voucher needs) shows one decimal ("17.5"), a whole count none ("17"). None = "—"."""
    if v is None:
        return NODATA
    return integer(v) if abs(v - round(v)) < 0.05 else decimal(v, 1)


def short_money(v: float | None) -> str:
    """A voucher's amounts as sellers say them: 10000 -> "10k", 7500 -> "7.5k", 150000 -> "150k"."""
    if v is None:
        return NODATA
    k = float(v) / 1000
    return (integer(k) if abs(k - round(k)) < 0.05 else decimal(k, 1)) + "k"


POINT_METRICS = {"ctr", "ctor", "margin", "margin_gross", "margin_contribution", "cost_ratio"}


def delta(metric: str, now: float | None, before: float | None) -> dict[str, str]:
    """`{dir, text_vi}`. A ratio in % (margin, CTR, CTOR, cost / revenue) changes in percentage
    points; an amount or count in % only when the base is positive, else as the amount itself
    (a % of a negative base reads as nonsense), and never on a thin base (a count under
    `THIN_COUNT`, an amount that grew over `THIN_RATIO` times): `THIN_BASE_VI`. dir is flat when
    nothing can be said or changed."""
    if now is None or before is None:
        return {"dir": "flat", "text_vi": "–"}
    diff = now - before
    if metric in POINT_METRICS:
        places = 2 if metric in RATE2 else 1
        if abs(100 * diff) < 0.5 * 10**-places:
            return {"dir": "flat", "text_vi": "–"}
        arrow = "▲ " if diff > 0 else "▼ "
        return {
            "dir": "up" if diff > 0 else "down",
            "text_vi": arrow + decimal(100 * abs(diff), places) + " điểm %",
        }
    if before == 0 or diff == 0:
        return {"dir": "flat", "text_vi": "–"}
    up = diff > 0
    arrow = "▲ " if up else "▼ "
    if before < 0:
        return {"dir": "up" if up else "down", "text_vi": arrow + value(metric, abs(diff))}
    if (metric in COUNT_METRICS and before < THIN_COUNT) or now > THIN_RATIO * before:
        return {"dir": "flat", "text_vi": THIN_BASE_VI}
    rel = abs(diff) / before
    if rel < 0.0005:
        return {"dir": "flat", "text_vi": "–"}
    return {"dir": "up" if up else "down", "text_vi": arrow + decimal(100 * rel, 1) + " %"}


def day(d: Any) -> str:
    return f"{d:%d/%m}"
