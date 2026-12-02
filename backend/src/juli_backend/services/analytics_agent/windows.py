"""Comparison windows (J5): date arithmetic lives here, never in a model."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, timedelta

from juli_backend.services.shopee_kpi.flow_glm import calendar_row

WEEKDAYS = ["thứ Hai", "thứ Ba", "thứ Tư", "thứ Năm", "thứ Sáu", "thứ Bảy", "Chủ nhật"]


@dataclass
class Windows:
    preset: str
    cur: tuple[date, date]
    prev: tuple[date, date] | None
    context: tuple[date, date] | None = None
    same_weekday: list[date] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    #: the window the seller asked to compare with, when it held a sale day and `prev` was moved
    #: to the nearest earlier normal one (a sale week is never the baseline)
    sale_prev: tuple[date, date] | None = None

    def label(self) -> str:
        def f(w: tuple[date, date]) -> str:
            return f"{w[0]:%d/%m}–{w[1]:%d/%m}" if w[0] != w[1] else f"{w[0]:%d/%m}"

        if self.same_weekday:
            wd = WEEKDAYS[self.cur[0].weekday()]
            return f"{f(self.cur)} so với trung bình {len(self.same_weekday)} {wd} trước"
        return f"{f(self.cur)} so với {f(self.prev)}" if self.prev else f(self.cur)


def _prev_month(d: date) -> tuple[date, date]:
    end = d.replace(day=1) - timedelta(days=1)
    return end.replace(day=1), end


def _clamp_day(y: int, m: int, day: int) -> date:
    nxt = date(y + (m == 12), m % 12 + 1, 1)
    return date(y, m, min(day, (nxt - timedelta(days=1)).day))


def is_sale_day(d: date) -> bool:
    """Sale days: double days (11/11, 12/12 ...), the 15th and the 25th: the one calendar of
    `shopee_kpi.flow_glm.calendar_row`."""
    cal = calendar_row(d)
    return bool(cal["double_day"] or cal["day15"] or cal["day25"])


def campaign_days(a: date, b: date) -> list[date]:
    """Sale days in [a, b] (double days, 15th, 25th)."""
    out, d = [], a
    while d <= b:
        if is_sale_day(d):
            out.append(d)
        d += timedelta(days=1)
    return out


# Calendar windows follow today (VN), not the newest data day; the freshness line names the data.
CALENDAR_PRESETS = frozenset(
    {
        "last_full_week_vs_week_before",
        "this_week_vs_same_days_last_week",
        "last_7d_vs_prev_7d",
        "yesterday_vs_same_weekday",
        "last_30d_vs_prev_30d",
        "mtd_vs_same_days_last_month",
        "last_month_vs_month_before",
        "named_month_vs_previous",
    }
)


#: the Vietnamese name of each period (the "more" buttons and the period question share it)
PERIOD_VI = {
    "yesterday_vs_same_weekday": "Hôm qua",
    "this_week_vs_same_days_last_week": "Tuần này",
    "last_full_week_vs_week_before": "Tuần trước",
    "last_7d_vs_prev_7d": "7 ngày qua",
    "last_30d_vs_prev_30d": "30 ngày qua",
    "mtd_vs_same_days_last_month": "Tháng này",
    "last_month_vs_month_before": "Tháng trước",
}
#: the button that hands the period back to the seller's own words (the page focuses the input)
OTHER_PERIOD = "other"
OTHER_PERIOD_VI = "Khoảng khác"
#: owner #113: a question that names no period asks for one, with these buttons
ASK_PERIODS = (
    "last_7d_vs_prev_7d",
    "last_30d_vs_prev_30d",
    "mtd_vs_same_days_last_month",
    "last_month_vs_month_before",
    OTHER_PERIOD,
)

WEEKLY = frozenset(
    {"last_full_week_vs_week_before", "this_week_vs_same_days_last_week", "last_7d_vs_prev_7d"}
)


def sale_days_vi(w: Windows, *, with_sale_prev: bool = False) -> str | None:
    """The sale days inside the windows ON SCREEN (`label()`: the current one and the one it is
    compared with), for the answer's marker line. #137 (9): window membership only -- the sale
    week moved out of the baseline (`sale_prev`) is not on screen, so its days are not named
    unless the answer shows that week too (`with_sale_prev`: then with its own dates)."""
    days = sorted(set(campaign_days(*w.cur)) | (set(campaign_days(*w.prev)) if w.prev else set()))
    parts = [", ".join(f"{d:%d/%m}" for d in days)] if days else []
    if with_sale_prev and w.sale_prev and (sp := campaign_days(*w.sale_prev)):
        a, b = w.sale_prev
        parts.append(f"tuần {a:%d/%m}–{b:%d/%m} có " + ", ".join(f"{d:%d/%m}" for d in sp))
    return "Ngày sale: " + "; ".join(parts) if parts else None


def anchor_for(preset: str, as_of: date, latest: date | None) -> date:
    """as_of = the newest complete calendar day (yesterday, VN). Calendar presets keep it even
    when the data stops earlier; the others never run past the newest complete data day."""
    if preset in CALENDAR_PRESETS or latest is None:
        return as_of
    return min(as_of, latest)


def this_week_empty(as_of: date) -> bool:
    """Today (as_of + 1) is a Monday: this week has no complete day yet."""
    return (as_of + timedelta(days=1)).weekday() == 0


def this_period_empty(preset: str, as_of: date) -> bool:
    """ "Tuần này" on a Monday, "tháng này" on the 1st: no complete day of the period yet."""
    if preset == "this_week_vs_same_days_last_week":
        return this_week_empty(as_of)
    return preset == "mtd_vs_same_days_last_month" and (as_of + timedelta(days=1)).day == 1


def _strip_accents(text: str) -> str:
    nfd = unicodedata.normalize("NFD", text.replace("đ", "d").replace("Đ", "D"))
    return unicodedata.normalize("NFC", "".join(c for c in nfd if unicodedata.category(c) != "Mn"))


def fold(text: str) -> str:
    """Lower case without Vietnamese accents ("Tuần này" -> "tuan nay"): sellers type both."""
    return _strip_accents(text).lower()


def folded(rx: str) -> re.Pattern[str]:
    """A word pattern that matches accented and unaccented text alike (match it on `fold(text)`).
    Only the accents of the pattern go (its escapes such as `\\S` keep their case)."""
    return re.compile(_strip_accents(rx), re.I)


# One phrase -> one window (J2): the model never decides what "last week" means. "This week
# (compared with last week)" is this week: the current period is listed before the previous one.
_PHRASES: tuple[tuple[re.Pattern[str], str], ...] = (
    (folded(r"tuần\s+này|this\s+week"), "this_week_vs_same_days_last_week"),
    (
        folded(r"tuần\s+(trước|vừa rồi|qua)|last\s+(full\s+)?week|previous\s+week"),
        "last_full_week_vs_week_before",
    ),
    (folded(r"hôm\s+qua|yesterday"), "yesterday_vs_same_weekday"),
    (folded(r"tháng\s+này|this\s+month"), "mtd_vs_same_days_last_month"),
    (
        folded(r"tháng\s+trước|last\s+month|previous\s+month"),
        "last_month_vs_month_before",
    ),
    (
        folded(r"(?<!\d)30\s*(ngày|days?)\b"),
        "last_30d_vs_prev_30d",
    ),
    (
        folded(r"(?<!\d)7\s*(ngày|days?)\b"),
        "last_7d_vs_prev_7d",
    ),
)


def window_from_phrase(phrase: str | None) -> str | None:
    """The preset a time phrase names, or None when it names none."""
    for rx, preset in _PHRASES:
        if phrase and rx.search(fold(phrase)):
            return preset
    return None


def build_windows(
    preset: str,
    anchor: date,
    *,
    explicit: tuple[date, date] | None = None,
    named_month: str | None = None,
    sale_aware: bool = False,
) -> Windows:
    a_ = anchor
    if explicit:
        a, b = explicit
        n = (b - a).days + 1
        w = Windows("custom", (a, b), (a - timedelta(days=n), a - timedelta(days=1)))
    elif preset == "yesterday_vs_same_weekday":
        w = Windows(
            preset, (a_, a_), None, same_weekday=[a_ - timedelta(days=7 * k) for k in range(1, 5)]
        )
    elif preset == "last_7d_vs_prev_7d":
        w = Windows(
            preset, (a_ - timedelta(days=6), a_), (a_ - timedelta(days=13), a_ - timedelta(days=7))
        )
    elif preset == "this_week_vs_same_days_last_week":
        today = a_ + timedelta(days=1)
        mon = today - timedelta(days=today.weekday())  # a_ = yesterday
        last_mon = mon - timedelta(days=7)
        w = Windows(preset, (mon, a_), (last_mon, last_mon + (a_ - mon)))
    elif preset == "last_full_week_vs_week_before":
        end = a_ - timedelta(days=(a_.weekday() + 1) % 7) if a_.weekday() != 6 else a_
        w = Windows(
            preset,
            (end - timedelta(days=6), end),
            (end - timedelta(days=13), end - timedelta(days=7)),
        )
    elif preset == "last_30d_vs_prev_30d":
        w = Windows(
            preset,
            (a_ - timedelta(days=29), a_),
            (a_ - timedelta(days=59), a_ - timedelta(days=30)),
        )
    elif preset == "mtd_vs_same_days_last_month":
        pa, pb = _prev_month(a_)
        w = Windows(
            preset,
            (a_.replace(day=1), a_),
            (pa, _clamp_day(pa.year, pa.month, a_.day)),
            context=(pa, pb),
        )
    elif preset == "last_month_vs_month_before":
        lm = _prev_month(a_)
        w = Windows(preset, lm, _prev_month(lm[0]))
    elif preset == "named_month_vs_previous" and named_month:
        y, m = map(int, named_month.split("-"))
        first, last = date(y, m, 1), _clamp_day(y, m, 31)
        pa, pb = _prev_month(first)
        if last <= a_:  # a finished month: the whole month against the whole month before
            w = Windows(preset, (first, last), (pa, pb))
        else:  # not over yet: the same days of the month before, the whole one as context
            w = Windows(
                preset,
                (first, a_),
                (pa, _clamp_day(pa.year, pa.month, a_.day)),
                context=(pa, pb),
            )
    else:
        w = build_windows("last_30d_vs_prev_30d", a_, sale_aware=sale_aware)
        w.flags.append("window_defaulted")
    if sale_aware and preset in WEEKLY and w.prev and not explicit and campaign_days(*w.prev):
        for k in range(1, 6):
            cand = (w.prev[0] - timedelta(days=7 * k), w.prev[1] - timedelta(days=7 * k))
            if not campaign_days(*cand):
                w.sale_prev, w.prev = w.prev, cand
                w.flags.append("baseline_off_sale")
                break
        else:
            w.flags.append("baseline_is_sale")
    lo = w.prev[0] if w.prev else (w.same_weekday[-1] if w.same_weekday else w.cur[0])
    days = campaign_days(lo, w.cur[1])
    if days:
        w.flags.append("contains_campaign_day:" + ",".join(f"{d:%d/%m}" for d in days))
    return w


def clip_to_freshness(w: Windows, latest: date) -> Windows:
    """The window never runs past the newest complete day: a day still being read
    (shop_metrics_daily `complete=false`) is in no sum. The window before keeps the same number
    of days from its own start (never past its own end: a shorter month stays whole), and a
    "yesterday" moved to the newest day compares with that day's own weekday."""
    if w.cur[1] <= latest:
        return w
    w.cur = (min(w.cur[0], latest), latest)
    span = w.cur[1] - w.cur[0]

    def same_days(side: tuple[date, date]) -> tuple[date, date]:
        return side[0], min(side[1], side[0] + span)

    if w.prev:
        w.prev = same_days(w.prev)
    if w.sale_prev:
        w.sale_prev = same_days(w.sale_prev)
    if w.same_weekday:
        w.same_weekday = [latest - timedelta(days=7 * k) for k in range(1, 5)]
    w.flags.append("clipped_to_freshness")
    return w
