"""R4: a beat job that reads a table runs after the job that writes it, on the VN day.

The check "V4 read before write" (scripts/arch/extract.py) flags a reader whose last VN run of
the day is earlier than the first VN run of a writer of a table it reads. These two pairs were
fixed by moving the writer's beat; the times are read from the real beat schedule and converted
with the app's own timezone, never copied here.
"""

from __future__ import annotations

from datetime import timedelta
from zoneinfo import ZoneInfo

from juli_backend.workers.celery_app import celery_app

#: Vietnam has no daylight saving: UTC+7 all year
VN_OFFSET = timedelta(hours=7)


def _vn_minutes(entry_name: str) -> list[int]:
    """The VN minutes-of-day of every run of a beat entry (sorted)."""
    schedule = celery_app.conf.beat_schedule[entry_name]["schedule"]
    tz = celery_app.conf.timezone
    assert ZoneInfo(tz).utcoffset(None) == timedelta(0)  # the crontab is read as UTC
    minutes = {
        ((hour * 60 + minute) + int(VN_OFFSET.total_seconds() // 60)) % (24 * 60)
        for hour in schedule.hour
        for minute in schedule.minute
    }
    return sorted(minutes)


def test_card_change_verification_writes_card_events_before_the_catchup_reads_them():
    writer_first = _vn_minutes("card-change-verification")[0]
    reader_last = _vn_minutes("shop-chain-catchup")[-1]
    assert writer_first <= reader_last


def test_sale_calendar_check_writes_the_calendar_before_the_stock_alert_reads_it():
    writer_first = _vn_minutes("sale-calendar-check")[0]
    reader_last = _vn_minutes("stock-alert-daily")[-1]
    assert writer_first <= reader_last


def test_card_change_verification_still_runs_four_times_a_day():
    assert len(_vn_minutes("card-change-verification")) == 4
