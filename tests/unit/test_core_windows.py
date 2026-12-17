"""Kernel calendar window (R1.K5, K8): results pinned before and after the move.

Run green on the unchanged code first (``shopee_analytics.windows`` and the Ops ``DateRange``),
then the kernel ``Window`` had to give the same days, JSON and errors (D453 behaviour freeze).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

import pytest
from fastapi import HTTPException

from juli_backend.core import windows as kernel
from juli_backend.services.ops import shopee_dashboards as dash
from juli_backend.services.shopee_analytics import windows as old_windows

#: Untyped handle on ``resolve_window`` for the bad-argument rows (``as_of=None``, ``**kwargs``).
resolve_any: Callable[..., kernel.Window] = kernel.resolve_window

AS_OF = date(2026, 10, 28)


@pytest.mark.parametrize(
    ("kind", "month", "as_of", "start", "end"),
    [
        ("7d", None, AS_OF, date(2026, 10, 22), AS_OF),
        ("30d", None, AS_OF, date(2026, 9, 29), AS_OF),
        ("90d", None, AS_OF, date(2026, 7, 31), AS_OF),
        ("month", "2024-02", AS_OF, date(2024, 2, 1), date(2024, 2, 29)),  # leap February
        ("month", "2026-02", AS_OF, date(2026, 2, 1), date(2026, 2, 28)),
        ("month", "2026-10", AS_OF, date(2026, 10, 1), AS_OF),  # current month cut at as_of
        ("month", "2026-10", date(2026, 10, 31), date(2026, 10, 1), date(2026, 10, 31)),
        ("month", "2026-11", AS_OF, date(2026, 11, 1), date(2026, 11, 30)),  # after as_of
    ],
)
def test_core_windows_same_results(
    kind: str, month: str | None, as_of: date, start: date, end: date
) -> None:
    window = kernel.resolve_window(kind, as_of=as_of, month=month)
    assert (window.start, window.end) == (start, end)
    assert window.days == (end - start).days + 1


def test_core_windows_custom_ignores_as_of_and_caps_at_max_days() -> None:
    first = date(2026, 1, 1)
    window = resolve_any("custom", as_of=None, start=first, end=date(2027, 2, 4))
    assert kernel.MAX_WINDOW_DAYS == 400
    assert window.days == 400
    with pytest.raises(kernel.InvalidWindow, match="range is longer than 400 days"):
        kernel.resolve_window("custom", as_of=AS_OF, start=first, end=date(2027, 2, 5))


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        (
            {"kind": "custom", "start": date(2026, 10, 2), "end": date(2026, 10, 1)},
            "from must not be after to",
        ),
        ({"kind": "custom", "start": date(2026, 10, 2)}, "custom needs from and to"),
        ({"kind": "month"}, "month needs YYYY-MM"),
        ({"kind": "month", "month": "2026-13"}, "month must be YYYY-MM"),
        ({"kind": "month", "month": "abc"}, "month must be YYYY-MM"),
        ({"kind": "14d"}, "unknown period '14d'"),
    ],
)
def test_core_windows_same_errors(kwargs: dict[str, object], message: str) -> None:
    with pytest.raises(kernel.InvalidWindow) as caught:
        resolve_any(as_of=AS_OF, **kwargs)
    assert str(caught.value).startswith(message)


def test_core_window_methods_unchanged() -> None:
    window = kernel.Window(date(2026, 10, 22), AS_OF)
    assert window.previous() == kernel.Window(date(2026, 10, 15), date(2026, 10, 21))
    assert window.json() == {"from": "2026-10-22", "to": "2026-10-28", "days": 7}
    assert window.contains(AS_OF) and not window.contains(date(2026, 10, 21))
    assert window.overlap_days(date(2026, 10, 1), date(2026, 10, 23)) == 2
    assert window.overlap_days(date(2026, 11, 1), date(2026, 11, 3)) == 0


@pytest.mark.parametrize(
    ("start", "end", "latest", "expected"),
    [
        (None, None, AS_OF, (date(2026, 9, 29), AS_OF)),  # 30 days ending on the newest day
        (None, date(2026, 10, 10), None, (date(2026, 9, 11), date(2026, 10, 10))),
        (date(2026, 10, 1), None, AS_OF, (date(2026, 10, 1), AS_OF)),
    ],
)
def test_ops_range_same_results(
    start: date | None, end: date | None, latest: date | None, expected: tuple[date, date]
) -> None:
    window = dash.resolve_range(start, end, latest)
    assert (window.start, window.end) == expected
    assert isinstance(window, kernel.Window)
    assert dash.range_json(window) == {
        "from": expected[0].isoformat(),
        "to": expected[1].isoformat(),
    }


@pytest.mark.parametrize(
    ("start", "end", "message"),
    [
        (date(2026, 10, 2), date(2026, 10, 1), "from must not be after to"),
        (date(2025, 1, 1), date(2026, 10, 1), "range is longer than 400 days"),
    ],
)
def test_ops_range_routes_answer_the_same_422(start: date, end: date, message: str) -> None:
    from juli_backend.api.routes import demo_shopee_pages, ops_shopee_dashboards

    # one helper for both routes (R1.K8)
    assert demo_shopee_pages.window_or_422 is ops_shopee_dashboards.window_or_422
    with pytest.raises(HTTPException) as caught:
        ops_shopee_dashboards.window_or_422(start, end, None)
    assert caught.value.status_code == 422
    assert caught.value.detail == {"code": "invalid_range", "message": message}


def test_ops_range_is_the_kernel_window() -> None:
    assert dash.DateRange is kernel.Window
    assert dash.InvalidRange is kernel.InvalidWindow
    assert dash.MAX_RANGE_DAYS == kernel.MAX_WINDOW_DAYS == 400


def test_window_shim_is_same_object() -> None:
    names = ("Window", "InvalidWindow", "resolve_window", "MAX_WINDOW_DAYS", "PERIOD_KINDS")
    for name in names:
        assert getattr(old_windows, name) is getattr(kernel, name), name
