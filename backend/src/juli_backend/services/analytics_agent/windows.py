"""Comparison windows (J5): date arithmetic lives here, never in a model."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, timedelta

from juli_backend.services.shopee_analytics.windows import resolve_window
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
    #: the current window before `clip_to_freshness` shortened it (None: not shortened)
    asked_cur: tuple[date, date] | None = None
    #: the sale days that moved the baseline back (empty: `prev` is where it was first put)
    moved_days: list[date] = field(default_factory=list)

    @property
    def window_days(self) -> int:
        return (self.cur[1] - self.cur[0]).days + 1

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
# The rolling presets (last N days) are NOT here: like the dashboard (`shopee_analytics.windows.
# resolve_window`) they are N days ending on the newest complete data day, never clipped short.
CALENDAR_PRESETS = frozenset(
    {
        "last_full_week_vs_week_before",
        "this_week_vs_same_days_last_week",
        "yesterday_vs_same_weekday",
        "mtd_vs_same_days_last_month",
        "last_month_vs_month_before",
        "named_month_vs_previous",
    }
)


#: the Vietnamese name of each period (the "more" buttons and the period question share it)
#: "N ngày" for any N other than the 7 / 30 presets: the last N data days against the N before
LAST_N = "last_n_days"
MAX_LAST_N = 10  # "3 hôm nay" .. ten days; 14 and longer ask for a period (the 7 / 30 / 90 presets)
#: B10: the traffic table (`traffic_table`) takes any "N ngày" / "N tháng" up to this many days
MAX_WINDOW_DAYS = 730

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
    """Chat's calendar-preset anchor (not the screens' anchor: ``facts.anchor``).
    as_of = the newest complete calendar day (yesterday, VN). Calendar presets keep it even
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


_LAST_N_RX = folded(r"(?<![\d/])(\d{1,3})\s*(ngày|hôm|days?)\b")
_TWO_MONTHS_RX = folded(
    r"tháng\s*(\d{1,2})\s*(?:/\s*(\d{4})\s*)?(?:và|với|vs|so với|,|-|đến)\s*(?:tháng\s*)?"
    r"(\d{1,2})(?:\s*/\s*(\d{4}))?"
)


def last_n_of(phrase: str | None) -> int | None:
    """N of "3 ngày nay" / "5 hôm qua" / "10 days" (2..90; 7 and 30 are presets, not this)."""
    m = _LAST_N_RX.search(fold(phrase)) if phrase else None
    if m is None:
        return None
    n = int(m.group(1))
    return n if 2 <= n <= MAX_LAST_N and n not in (7, 30) else None


_LONG_DAYS_RX = folded(r"(?<![\d/])(\d{1,3})\s*(ngày|hôm|days?)\b")
_LONG_MONTHS_RX = folded(r"(?<![\d/])(\d{1,2})\s*(tháng|months?)\b")
_DM = r"(\d{1,2})\s*/\s*(\d{1,2})(?:\s*/\s*(\d{4}|\d{2}))?"
_RANGE_RX = folded(r"(?<![\d/])" + _DM + r"\s*(?:–|—|-|đến|tới|to|until)\s*" + _DM + r"(?![\d/])")


def long_days_of(phrase: str | None) -> int | None:
    """N of "90 ngày", "120 days", "3 tháng" (a month = 30 days), 2..`MAX_WINDOW_DAYS`: the
    traffic table's rolling window (the other answers keep `last_n_of` and the presets)."""
    text = fold(phrase) if phrase else ""
    if not text:
        return None
    if m := _LONG_DAYS_RX.search(text):
        n = int(m.group(1))
    elif m := _LONG_MONTHS_RX.search(text):
        n = 30 * int(m.group(1))
    else:
        return None
    return n if 2 <= n <= MAX_WINDOW_DAYS else None


def explicit_range_of(text: str | None, as_of: date) -> tuple[date, date] | None:
    """ "01/10–15/11" or "01/10/2026 đến 15/11/2026": (from, to). A missing year is the year of
    `as_of`, the year before for a start that would lie ahead of it."""
    m = _RANGE_RX.search(fold(text)) if text else None
    if m is None:
        return None
    d1, m1, y1, d2, m2, y2 = m.groups()

    def year(raw: str | None, default: int) -> int:
        return default if not raw else int(raw) + (2000 if len(raw) == 2 else 0)

    try:
        end = date(year(y2, as_of.year), int(m2), int(d2))
        start = date(year(y1, end.year), int(m1), int(d1))
        if not y2 and end > as_of:
            end = end.replace(year=end.year - 1)
            start = date(year(y1, end.year), int(m1), int(d1))
        if not y1 and start > end:
            start = start.replace(year=start.year - 1)
    except ValueError:
        return None
    return (start, end) if start <= end else None


def has_explicit_range(text: str | None) -> bool:
    """The text holds a "dd/mm–dd/mm" range (the year does not matter here)."""
    return explicit_range_of(text, date(2000, 12, 31)) is not None


def window_from_phrase(phrase: str | None) -> str | None:
    """The preset a time phrase names, or None when it names none."""
    for rx, preset in _PHRASES:
        if phrase and rx.search(fold(phrase)):
            return preset
    return LAST_N if last_n_of(phrase) else None


def named_months_of(text: str | None, as_of: date) -> list[str]:
    """Two months a phrase compares ("tháng 10 và tháng 11"): ["2026-10", "2026-11"], oldest
    first; a month still ahead of `as_of` is the year before. [] when it names fewer than two."""
    m = _TWO_MONTHS_RX.search(fold(text)) if text else None
    if m is None:
        return []
    out: list[tuple[int, int]] = []
    for mon, yr in ((m.group(1), m.group(2)), (m.group(3), m.group(4))):
        k = int(mon)
        if not 1 <= k <= 12:
            return []
        y = int(yr) if yr else as_of.year - (1 if date(as_of.year, k, 1) > as_of else 0)
        out.append((y, k))
    if out[0] == out[1]:
        return []
    out.sort()
    return [f"{y}-{k:02d}" for y, k in out]


def split_months(named_month: str | None) -> list[tuple[int, int]]:
    """ "2026-11" or "2026-10,2026-11" -> [(y, m), ...], oldest first (bad text: [])."""
    out: list[tuple[int, int]] = []
    try:
        for part in str(named_month or "").split(","):
            if part.strip():
                y, m = (int(x) for x in part.strip().split("-"))
                date(y, m, 1)
                out.append((y, m))
    except ValueError:
        return []
    return sorted(out)[:2]


def build_windows(
    preset: str,
    anchor: date,
    *,
    explicit: tuple[date, date] | None = None,
    named_month: str | None = None,
    sale_aware: bool = False,
    n_days: int | None = None,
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
    elif preset in ("last_7d_vs_prev_7d", "last_30d_vs_prev_30d", LAST_N) and (
        preset != LAST_N or n_days
    ):
        # the one rolling rule of the dashboard: N days ending on the anchor (the newest complete
        # data day), the N before them
        kind = {"last_7d_vs_prev_7d": "7d", "last_30d_vs_prev_30d": "30d"}.get(preset)
        cur = resolve_window(kind, as_of=a_) if kind else None
        if cur is None:
            n = max(1, min(int(n_days or 1), MAX_WINDOW_DAYS))
            cur_t = (a_ - timedelta(days=n - 1), a_)
            span = n
        else:
            cur_t, span = (cur.start, cur.end), cur.days
        w = Windows(
            preset,
            cur_t,
            (cur_t[0] - timedelta(days=span), cur_t[0] - timedelta(days=1)),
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
    elif preset == "named_month_vs_previous" and (months := split_months(named_month)):
        y, m = months[-1]  # the later month is the current one
        first, last = date(y, m, 1), _clamp_day(y, m, 31)
        if len(months) == 2:  # "month A against month B": the earlier one is the baseline
            pa, pb = date(*months[0], 1), _clamp_day(*months[0], 31)
        else:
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
                w.moved_days = campaign_days(cand[1] + timedelta(days=1), w.prev[1])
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
    w.asked_cur = w.cur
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


def _dm(d: date) -> str:
    return f"{d:%d/%m}"


def window_notes_vi(w: Windows, latest: date | None = None, as_of: date | None = None) -> list[str]:
    """The honest lines of an answer (code, not a model): the real day count when the window was
    cut to the newest data day, where the baseline went when a sale moved it, and the day the
    data ends when that is older than yesterday. [] when the window is what it says."""
    out: list[str] = []
    if w.asked_cur and w.asked_cur != w.cur:
        n = w.window_days
        out.append(f"Kỳ này chỉ có {n} ngày vì số liệu mới đến hết {_dm(w.cur[1])}.")
    if w.sale_prev and w.prev and w.moved_days:
        days = ", ".join(_dm(d) for d in w.moved_days)
        label = f"{_dm(w.prev[0])}–{_dm(w.prev[1])}" if w.prev[0] != w.prev[1] else _dm(w.prev[0])
        out.append(f"Kỳ trước đã dời sang {label} vì {days} là ngày khuyến mãi.")
    if latest and as_of and latest < as_of and not (w.asked_cur and w.asked_cur != w.cur):
        out.append("Chưa có số liệu của các ngày sau đó.")
    return out


def window_meta(w: Windows, latest: date | None = None) -> dict[str, object]:
    """Keys for the page (meta event): the real day count, whether and where the baseline moved,
    and the day the data ends."""
    moved = bool(w.sale_prev and w.moved_days)
    out: dict[str, object] = {
        "window_days": w.window_days,
        "baseline_moved": moved,
        "data_through": latest.isoformat() if latest else None,
    }
    if moved and w.sale_prev and w.prev:
        out["baseline_from"] = [w.sale_prev[0].isoformat(), w.sale_prev[1].isoformat()]
        out["baseline_to"] = [w.prev[0].isoformat(), w.prev[1].isoformat()]
    return out
