"""Stored-period choice for the Shopee screens (the shared anchor lives in ``juli_backend.facts``).

The calendar window itself (``Window``, ``InvalidWindow``, ``resolve_window``,
``MAX_WINDOW_DAYS``, ``PERIOD_KINDS``) lives in the kernel ``juli_backend.core.windows`` (R1,
D461); the names below are the same objects, kept at this old path as a shim (D484 Q1).
``tests/unit/test_core_windows.py`` blocks new importers of them here.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from juli_backend.core.windows import (
    MAX_WINDOW_DAYS,
    PERIOD_KINDS,
    InvalidWindow,
    PeriodKind,
    Window,
    resolve_window,
)

# the anchor lives in the facts library (R1.F5, D484 Q1); these are the same objects
from juli_backend.facts.anchor import ANCHOR_LAG_TOLERANCE_DAYS, Anchor, choose_anchor

__all__ = [
    "ANCHOR_LAG_TOLERANCE_DAYS",
    "MAX_WINDOW_DAYS",
    "PERIOD_KINDS",
    "Anchor",
    "InvalidWindow",
    "PeriodChoice",
    "PeriodKind",
    "Window",
    "choose_anchor",
    "choose_periods",
    "resolve_window",
]


@dataclass(frozen=True)
class PeriodChoice:
    """Which stored period rows stand in for a window (periods overlap and are never added
    blindly). ``basis``: ``exact`` (same dates), ``contained`` (non-overlapping periods inside
    the window), ``approx`` (the one period overlapping the most, at least half the window),
    ``none``."""

    periods: tuple[tuple[date, date], ...]
    basis: str
    covered_days: int

    def json(self) -> dict[str, object]:
        return {
            "basis": self.basis,
            "periods": [{"from": a.isoformat(), "to": b.isoformat()} for a, b in self.periods],
            "covered_days": self.covered_days,
        }


def choose_periods(window: Window, available: set[tuple[date, date]]) -> PeriodChoice:
    if (window.start, window.end) in available:
        return PeriodChoice(((window.start, window.end),), "exact", window.days)
    inside = sorted(
        (p for p in available if window.start <= p[0] and p[1] <= window.end),
        key=lambda p: (-((p[1] - p[0]).days), p[0]),
    )
    picked: list[tuple[date, date]] = []
    for start, end in inside:
        if all(end < a or start > b for a, b in picked):
            picked.append((start, end))
    if picked:
        picked.sort()
        return PeriodChoice(tuple(picked), "contained", sum((b - a).days + 1 for a, b in picked))
    best = max(
        available,
        key=lambda p: (window.overlap_days(*p), -abs((p[1] - window.end).days)),
        default=None,
    )
    if best is not None and window.overlap_days(*best) * 2 >= window.days:
        return PeriodChoice((best,), "approx", window.overlap_days(*best))
    return PeriodChoice((), "none", 0)
