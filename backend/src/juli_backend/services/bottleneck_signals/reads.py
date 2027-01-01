"""ETL-B5: the one read of the stored bottleneck signals for every screen (spec G-1217 v3 §6.4).

Phân tích (TikTok and Shopee), the builder's "Điểm nghẽn" and the exports name a bottleneck from
here, so they all name the same one (A1). Rules:

- **Stored, never recomputed** (G-ONE-CALC). The rows are the engine's output written by the
  chain's ``bottleneck`` step (``jobs/bottleneck_signals``); this module only reads them.
- **The window is the shop's Settings window** (``engine_window``, ETL-B7, default 7; spec rule
  8). A stored value outside 7 / 30 / 90 reads as the default.
- **The end day is the newest JUDGED one** of that window (its ``judged`` marker). An end day
  with rows and no marker is a write that did not finish and is never read.
- **No marker = "not judged"**: an empty result with that state, which the screens show as
  "chưa có phân tích" (restate D684 decision 3). Never a fallback to an old picker.
- **Read once per request** (``core.request_memo``, as the T1 routes do, #2537): two consumers of
  one request share the read.
- **D690 / D853: only a switched-on shop reads it.** The shop's ``bottleneck_engine`` switch
  (an Ops-only shop rule, off by default; ``shop_rules.rules.bottleneck_engine_on``) gates every
  screen: a shop that is not switched on gets state ``off`` (:data:`OFF_SIGNALS`) and its
  screens keep today's picker. The switch is read by the caller's ``SwitchRead`` (the screens
  pass ``bottleneck_engine_on``), once per request (:func:`switched_on`), and nothing else is
  read for an unswitched shop. No switch given = off. It is NOT ``decision_read_switches`` (the
  ETL-R5 cut-over the decisions backfill sets by itself).
- The read service never commits.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.request_memo import memoised
from juli_backend.models.bottleneck_signals import SHOP_ITEM, BottleneckSignal
from juli_backend.repositories.bottleneck_signals import BottleneckSignalsRepo
from juli_backend.services.shop_rules.rules import DEFAULT_ENGINE_WINDOW, ENGINE_WINDOWS, get_rules

State = Literal["judged", "not_judged", "off"]
JUDGED: State = "judged"
NOT_JUDGED: State = "not_judged"
#: D690 / D853: the shop's bottleneck_engine switch is off; its screens keep today's picker
OFF: State = "off"
#: the shop's switch read (``shop_rules.rules.bottleneck_engine_on``), given by the caller
SwitchRead = Callable[[AsyncSession, uuid.UUID], Awaitable[bool]]
#: the engine's funnel steps: the builder's "Điểm nghẽn" names one of these per product
FUNNEL_METRICS: frozenset[str] = frozenset({"views", "ctr", "ctor", "aov"})


def _num(x: Decimal | None) -> float | None:
    return None if x is None else float(x)


@dataclass(frozen=True)
class StoredSignal:
    """One stored signal as the screens read it. ``item_id`` ``None`` = the shop level."""

    rank: int | None
    level: str
    item_id: str | None
    metric: str
    kind: str | None
    path: str | None
    current: float | None
    reference: float | None
    drop_pct: float | None
    delta_gmv: float | None
    delta_profit: float | None
    strategies: list[dict[str, Any]]
    stale: bool | None

    @classmethod
    def of(cls, row: BottleneckSignal) -> StoredSignal:
        return cls(
            rank=row.rank,
            level=row.level,
            item_id=None if row.item_id == SHOP_ITEM else row.item_id,
            metric=row.metric,
            kind=row.kind,
            path=row.path,
            current=_num(row.current),
            reference=_num(row.reference),
            drop_pct=row.drop_pct,
            delta_gmv=_num(row.delta_gmv),
            delta_profit=_num(row.delta_profit),
            strategies=list(row.strategies or []),
            stale=row.stale,
        )

    def as_json(self) -> dict[str, Any]:
        return {
            "rank": self.rank,
            "level": self.level,
            "item_id": self.item_id,
            "metric": self.metric,
            "kind": self.kind,
            "path": self.path,
            "current": self.current,
            "reference": self.reference,
            "drop_pct": self.drop_pct,
            "delta_gmv": self.delta_gmv,
            "delta_profit": self.delta_profit,
            "strategies": self.strategies,
            "stale": self.stale,
        }


@dataclass(frozen=True)
class ShopSignals:
    """The signals of one shop's Settings window on its newest judged end day."""

    state: State
    window_days: int | None
    end_day: date | None = None
    stale: bool | None = None
    signals: tuple[StoredSignal, ...] = field(default_factory=tuple)

    @property
    def top(self) -> StoredSignal | None:
        return self.signals[0] if self.signals else None

    def weakest_metric_by_product(self) -> dict[str, str]:
        """Product id -> the metric of its first-ranked FUNNEL signal (the builder's "Điểm
        nghẽn"); a product with none is absent (no bottleneck named)."""
        out: dict[str, str] = {}
        for s in self.signals:
            if s.item_id and s.metric in FUNNEL_METRICS:
                out.setdefault(s.item_id, s.metric)
        return out

    def as_json(self) -> dict[str, Any]:
        return {**self.state_json(), "signals": [s.as_json() for s in self.signals]}

    def state_json(self) -> dict[str, Any]:
        """The block without the signal list (a screen that names per-row values only)."""
        return {
            "state": self.state,
            "window_days": self.window_days,
            "end_day": None if self.end_day is None else self.end_day.isoformat(),
            "stale": self.stale,
        }


#: the answer for a shop that is not switched on (no window, no signals)
OFF_SIGNALS = ShopSignals(OFF, None)


async def switched_on(session: AsyncSession, shop_id: uuid.UUID, switch: SwitchRead | None) -> bool:
    """D690 / D853: the shop reads the signals (its ``bottleneck_engine`` switch is on), looked
    up once per request; ``None`` (no switch given) is off."""
    if switch is None:
        return False
    return await memoised(("bottleneck_signals.switch", shop_id), lambda: switch(session, shop_id))


async def screen_signals(
    session: AsyncSession,
    shop_id: uuid.UUID,
    switch: SwitchRead | None,
    *,
    item_id: str | None = None,
) -> ShopSignals:
    """What a screen shows: :func:`read_signals` for a switched-on shop, else
    :data:`OFF_SIGNALS` with no further read (D690)."""
    if not await switched_on(session, shop_id, switch):
        return OFF_SIGNALS
    return await read_signals(session, shop_id, item_id=item_id)


async def settings_window(session: AsyncSession, shop_id: uuid.UUID) -> int:
    """The shop's Settings window in days (ETL-B7), the default when unset or invalid."""
    value = (await get_rules(session, shop_id)).engine_window.value
    if isinstance(value, int) and value in ENGINE_WINDOWS:
        return value
    return DEFAULT_ENGINE_WINDOW


async def _read(
    session: AsyncSession,
    shop_id: uuid.UUID,
    window_days: int | None,
    level: str | None,
    item_id: str | None,
) -> ShopSignals:
    window = window_days or await settings_window(session, shop_id)
    repo = BottleneckSignalsRepo(session)
    marker = await repo.latest_judged(shop_id, window)
    if marker is None:
        return ShopSignals(NOT_JUDGED, window)
    rows = await repo.signals(shop_id, window, marker.end_day, level=level, item_id=item_id)
    return ShopSignals(
        JUDGED, window, marker.end_day, marker.stale, tuple(StoredSignal.of(r) for r in rows)
    )


async def read_signals(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    window_days: int | None = None,
    level: str | None = None,
    item_id: str | None = None,
) -> ShopSignals:
    """The ranked signals of ``shop_id`` (its Settings window unless ``window_days`` is given) on
    the newest judged end day, optionally one level / item; "not judged" without a marker."""
    key = ("bottleneck_signals.read", shop_id, window_days, level, item_id)
    return await memoised(key, lambda: _read(session, shop_id, window_days, level, item_id))


__all__ = [
    "FUNNEL_METRICS",
    "JUDGED",
    "NOT_JUDGED",
    "OFF",
    "OFF_SIGNALS",
    "ShopSignals",
    "StoredSignal",
    "SwitchRead",
    "read_signals",
    "screen_signals",
    "settings_window",
    "switched_on",
]
