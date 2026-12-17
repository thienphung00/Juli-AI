"""Q126: readback text shows the date first, dd/mm/yyyy HH:mm (B10-readback-date-first-x)."""

from datetime import datetime

from juli_backend.services.shopee_recommendations import readback_compare


def test_readback_time_text_is_date_first_dd_mm_yyyy_hh_mm():
    got = readback_compare.compare(
        {"time": (datetime(2027, 3, 1, 9, 30), datetime(2027, 3, 7, 21, 15))},
        {"time": (datetime(2027, 3, 2, 0, 5), None)},
    )
    (diff,) = got["diffs"]
    assert diff["card_value"] == "01/03/2027 09:30 – 07/03/2027 21:15"
    assert diff["seen_value"] == "02/03/2027 00:05 – ?"


def test_no_time_part_comes_before_the_date():
    assert readback_compare._fmt_time((datetime(2027, 12, 31, 23, 59), None)).startswith(
        "31/12/2027 23:59"
    )
