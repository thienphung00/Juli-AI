"""R1-S4 (D484 Q2): the diagnosis report marks the one calendar's sale days.

Before R1 the diagnosis timeline marked only the double day (day == month); since R1 it reads
``facts/calendar.py`` like Chat, so the 15th and the 25th are marked too. Days are marked, never
dropped (d.2): only the ``sale_days`` list changes, no number."""

from __future__ import annotations

from datetime import date, timedelta

from juli_backend.facts import calendar
from juli_backend.services.shop_diagnosis import timeline


def _window(end: date, days: int) -> list[date]:
    return [end - timedelta(days=i) for i in range(days - 1, -1, -1)]


def test_diagnosis_sale_days() -> None:
    calendar.reset()
    days = _window(date(2026, 10, 6), 29)
    before = [d for d in days if d.day == d.month]
    after = timeline.sale_days(days)
    assert before == [date(2026, 9, 9)]
    assert after == [date(2026, 9, 9), date(2026, 9, 15), date(2026, 9, 25)]
    assert sorted(set(after) - set(before)) == [d for d in days if d.day in (15, 25)]
    assert after == calendar.sale_days("shopee", days[0], days[-1])
