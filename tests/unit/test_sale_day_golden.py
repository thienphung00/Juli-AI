"""R1.S3 (D453, D487 Q-A): the sale-day golden table, 2025-2027, Shopee.

Written and run on the code BEFORE the sale calendar moved to ``facts/calendar.py``: the reference
rule below is what Chat (``analytics_agent.windows.is_sale_day``) and stock alert
(``stock_alert.forecast.is_sale_day``, with its one spill day) returned for every day. After the
move the old entry points and the facts reader must still return exactly this."""

from __future__ import annotations

from datetime import date, timedelta

from juli_backend.domains.stock_alert.services import forecast
from juli_backend.services.analytics_agent import windows

FIRST, LAST = date(2025, 1, 1), date(2027, 12, 31)


def _days() -> list[date]:
    return [FIRST + timedelta(days=i) for i in range((LAST - FIRST).days + 1)]


def _chat_reference(d: date) -> bool:
    """The rule before R1: double day (day == month), the 15th, the 25th."""
    return d.day == d.month or d.day in (15, 25)


def _stock_reference(d: date) -> bool:
    """Chat's rule plus the day after each sale day (``spill_days = 1``)."""
    return _chat_reference(d) or _chat_reference(d - timedelta(days=1))


def test_sale_day_golden_table_matches_old_chat_and_stock_alert() -> None:
    days = _days()
    chat = [d for d in days if windows.is_sale_day(d)]
    stock = [d for d in days if forecast.is_sale_day(d)]
    assert chat == [d for d in days if _chat_reference(d)]
    assert stock == [d for d in days if _stock_reference(d)]
    # 12 double days + 24 (15th, 25th) a year; stock alert adds the day after each
    assert (len(days), len(chat), len(stock)) == (1095, 108, 216)
    assert windows.campaign_days(FIRST, LAST) == chat


def test_facts_reader_and_seeded_rows_match_the_golden_table() -> None:
    """After R1-S1: the facts reader (base rules, then the seeded rows) and the diagnosis
    timeline return the same Shopee days; stock alert's spill day stays its own."""
    from juli_backend.facts import calendar
    from juli_backend.services.shop_diagnosis import timeline

    days = _days()
    golden = [d for d in days if _chat_reference(d)]
    calendar.reset()
    try:
        assert [d for d in days if calendar.is_sale_day("shopee", d)] == golden
        assert [d for d in days if timeline.is_sale_day(d)] == golden
        seeded = calendar.CalendarSnapshot(
            s for year in (2025, 2026, 2027) for s in calendar.base_spans("shopee", year)
        )
        calendar.install(seeded)
        assert [d for d in days if calendar.is_sale_day("shopee", d)] == golden
        assert [d for d in days if windows.is_sale_day(d)] == golden
        assert [d for d in days if forecast.is_sale_day(d)] == [
            d for d in days if _stock_reference(d)
        ]
    finally:
        calendar.reset()
