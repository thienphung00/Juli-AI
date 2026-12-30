"""Card sync: bottleneck signals -> engine cards by key (ETL-B5; spec G-1217-bottleneck-engine v3
§6.1 rules 6 and 9, scenarios S1-S17 of design note §11f).

The caller (``jobs/card_sync``) passes one shop's judged signal day for its Settings window
(:class:`Day`, read from ``bottleneck_signals``) and the judged day before it; this module moves
the shop's ``decision_cards`` through the one writer. One open engine card per key (shop,
platform, level, item, metric); the open-key index binds it (``create_bottleneck_card`` is the
only path that writes an enforced card, D714).

Rules (rule 6, D501 / D502), per run:

- **create**: a signal on a key with no open card -> a new engine card, sent to the seller. No
  cap. Not on stale data (S14); not on a key held by any other open card: a manual or Chat card
  (rule 9) or a card of the old generators (no duplicate on the seller's board).
- **update in place**: an unanswered card (:data:`UNANSWERED`) whose key still has a signal takes
  the day's figures; tagged "nặng hơn" when ΔGMV (Δprofit for a cost signal) grew or the path got
  more severe (b / thin -> a -> critical) (S9, S16). Never a second card.
- **resolved**: an unanswered card whose key is clear on this end day AND on the end day before
  (2 clear days in a row; flicker keeps it open, S3 / S4 / S15) -> ``withdrawn`` reason
  ``resolved``. "Clear" = the day is judged, not stale, and the key has neither a signal nor a
  ``skipped`` row (skipped = not evaluable, never "gone"). A day with no marker is not clear.
- **expired**: one tick of the clock per new, non-stale judged end day while unanswered; at one
  window length -> ``withdrawn`` reason ``expired`` (as the Shopee expiry, S12). A stale day does
  not tick (S14).
- **dismissed / expired / resolved**: the card is no longer open, so the NEXT run creates a new
  card on the key if the signal is still there (D502, no hold-back; S12, S13). Not in the same
  run.
- **running or being measured** (S11): ``approved`` / ``planned`` / ``executed`` (not closed)
  hold their key: no new card, the numbers they were approved on stay, no close or expiry here.
  These are exactly the statuses ``shop_proposals.lifecycle.derive`` reads as approved /
  scheduled / executing / failed / executed / live / measuring / quá hạn; ``measured`` derives to
  "Đã đo" and does not hold the key (``tests/domains/decisions/test_card_sync.py`` checks this).
  ``changes_requested`` is answered too and is left alone.
- **stale** (the marker's ``stale`` true, S14): no new card, the numbers stay (the block's
  ``end_day`` is the last fresh day: "dữ liệu đến ngày"), the clock pauses, nothing resolves.
- **window changed** (S17): an unanswered card made on another window is recomputed on the
  Settings window when its key has a signal there, else ``withdrawn`` reason ``window_changed``;
  an answered card keeps its own plan.
- **shadow** (D690): on a shop whose decisions read switch is not set the caller passes
  ``shadow=True``: the same moves, but every engine card it writes or keeps open carries
  ``meta["engine"]["shadow"] = true`` (``reader.is_shadow``): hidden from the seller's screens
  and Chat, left out of the backfill comparison. Once the shop is switched on, the next run
  writes ``false`` on its open engine cards (``revealed``): the same cards, now visible.
- **S8** (a shop card later explained >= 50 % by product cards): the engine writes no row for an
  explained shop key, so the table cannot tell "explained" from "recovered": the shop card
  closes by the 2-clear-day rule as ``resolved``.

Counts only in what it returns (no money, no item id). Never commits.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.domains.decisions import reader, states, writer
from juli_backend.models.decision_cards import DecisionCard

#: (level, item id or "" for the shop, metric): the D690 key within one shop and platform
Key = tuple[str, str, str]

META_KEY = writer.ENGINE_KEY
UNANSWERED: frozenset[str] = frozenset({states.DRAFT, states.SENT})
RUNNING_STATUSES: frozenset[str] = frozenset({states.APPROVED, states.PLANNED, states.EXECUTED})
REASON_EXPIRED = "expired"
REASON_RESOLVED = "resolved"
REASON_WINDOW = "window_changed"
LABEL_WORSE = "nặng hơn"
KIND = "bottleneck"
#: how severe an engine path is (S9: "(a) becomes critical" is worse); unknown paths rank 0
_SEVERITY: Mapping[str, int] = {"b": 0, "thin_b": 0, "a": 1, "critical": 2}
_SUBJECT: Mapping[str, str] = {states.LEVEL_SHOP: "shop", states.LEVEL_PRODUCT: "item"}


@dataclass(frozen=True)
class Figures:
    """One stored signal's figures (a ``bottleneck_signals`` row; NULL = unknown, never 0)."""

    path: str | None = None
    kind: str | None = None
    rank: int | None = None
    current: Decimal | None = None
    reference: Decimal | None = None
    bound: Decimal | None = None
    sigma: Decimal | None = None
    drop_pct: float | None = None
    delta_gmv: Decimal | None = None
    delta_profit: Decimal | None = None
    share_of_period_gmv: float | None = None
    explained_share: float | None = None
    strategies: tuple[Mapping[str, Any], ...] = ()
    hidden_strategies: tuple[Mapping[str, Any], ...] = ()
    notes: tuple[str, ...] = ()

    def as_json(self) -> dict[str, Any]:
        """JSON for the card's metadata: a Decimal as its exact string."""
        out = asdict(self)
        for name, value in out.items():
            if isinstance(value, Decimal):
                out[name] = str(value)
            elif isinstance(value, tuple):
                out[name] = [dict(v) if isinstance(v, Mapping) else v for v in value]
        return out


@dataclass(frozen=True)
class Day:
    """One judged (shop, window, end day): its signals by key and its skipped keys."""

    end_day: date
    stale: bool = False
    signals: Mapping[Key, Figures] = field(default_factory=dict)
    skipped: frozenset[Key] = frozenset()

    def clear(self, key: Key) -> bool:
        return not self.stale and key not in self.signals and key not in self.skipped


@dataclass
class SyncCounts:
    """What one run did, counts only (logged; no figure, no item id)."""

    window_days: int = 0
    created: int = 0
    updated: int = 0
    resolved: int = 0
    expired: int = 0
    window_changed: int = 0
    skipped_running: int = 0
    skipped_stale: int = 0
    skipped_manual: int = 0
    not_judged: int = 0
    #: 1 = the run wrote hidden (shadow) cards: the shop's read switch is not set (D690)
    shadow: int = 0
    #: open shadow cards made visible in this run (the shop was switched on since)
    revealed: int = 0

    def as_json(self) -> dict[str, int]:
        return asdict(self)


def key_of(card: DecisionCard) -> Key:
    return card.level, card.item_id or "", card.metric or ""


def _is_engine(card: DecisionCard) -> bool:
    return bool(card.key_enforced) and card.origin == states.ENGINE


def _amount(figures: Mapping[str, Any]) -> Decimal | None:
    raw = figures.get("delta_gmv")
    if raw is None:
        raw = figures.get("delta_profit")
    return None if raw is None else Decimal(str(raw))


def is_worse(old: Mapping[str, Any], new: Figures) -> bool:
    """S9: ΔGMV (Δprofit for a cost signal) grew, or the path got more severe."""
    before, after = _amount(old), _amount(new.as_json())
    if before is not None and after is not None and after > before:
        return True
    return _SEVERITY.get(new.path or "", 0) > _SEVERITY.get(str(old.get("path") or ""), 0)


class _Run:
    def __init__(
        self,
        session: AsyncSession,
        shop_id: uuid.UUID,
        *,
        platform: str,
        window_days: int,
        today: Day,
        previous: Day | None,
        now: datetime,
        shadow: bool,
    ) -> None:
        self.session, self.shop_id, self.platform = session, shop_id, platform
        self.window, self.today, self.previous, self.now = window_days, today, previous, now
        self.shadow = shadow
        self.counts = SyncCounts(window_days=window_days, shadow=int(shadow))

    async def card(self, card: DecisionCard) -> bool:
        """Move one open engine card; True when it closed in this run."""
        key = key_of(card)
        signal = self.today.signals.get(key)
        block = dict((card.meta or {}).get(META_KEY) or {})
        if reader.is_shadow(card) is not self.shadow:
            block[reader.SHADOW] = self.shadow
            await self._refresh(card, block)
            if not self.shadow:
                self.counts.revealed += 1
        if card.status not in UNANSWERED:
            if signal is not None:
                self.counts.skipped_running += 1
            return False
        if self.today.stale:
            self.counts.skipped_stale += 1
            if not block.get("stale"):
                await self._refresh(card, {**block, "stale": True})
            return False
        if block.get("window_days") != self.window:
            if signal is None:
                return await self._close(card, REASON_WINDOW, "window_changed")
            block = self._figures(block, signal, compare=False)
            block["window_days"] = self.window
            self.counts.updated += 1
        elif signal is not None:
            block = self._figures(block, signal, compare=True)
            self.counts.updated += 1
        elif self._clear_twice(key):
            return await self._close(card, REASON_RESOLVED, "resolved")
        block["stale"] = False
        block = self._tick(block)
        await self._refresh(card, block)
        if int(block["unanswered_days"]) >= self.window:
            return await self._close(card, REASON_EXPIRED, "expired")
        return False

    def _figures(self, block: dict[str, Any], signal: Figures, *, compare: bool) -> dict[str, Any]:
        """The day's figures on the card. "Worse" compares with the previous END DAY's figures
        (``prior_figures``), so a rerun of the same end day (TikTok runs about hourly, a late
        correction) keeps the tag it got that day."""
        today = self.today.end_day.isoformat()
        prior = (
            block.get("prior_figures") if block.get("end_day") == today else block.get("figures")
        )
        worse = compare and prior is not None and is_worse(prior, signal)
        return {
            **block,
            "figures": signal.as_json(),
            "prior_figures": prior,
            "end_day": today,
            "worse": worse,
            "label": LABEL_WORSE if worse else None,
        }

    def _clear_twice(self, key: Key) -> bool:
        previous = self.previous
        return (
            self.today.clear(key)
            and previous is not None
            and (self.today.end_day - previous.end_day).days == 1
            and previous.clear(key)
        )

    def _tick(self, block: dict[str, Any]) -> dict[str, Any]:
        """One clock tick per new fresh end day (a rerun of the same end day does not tick)."""
        counted = block.get("clock_end_day")
        if counted is None or date.fromisoformat(str(counted)) < self.today.end_day:
            block["unanswered_days"] = int(block.get("unanswered_days") or 0) + 1
            block["clock_end_day"] = self.today.end_day.isoformat()
        return block

    async def _refresh(self, card: DecisionCard, block: Mapping[str, Any]) -> None:
        await writer.refresh_bottleneck_card(
            self.session, self.shop_id, card.id, block=block, now=self.now
        )

    async def _close(self, card: DecisionCard, reason: str, counter: str) -> bool:
        await writer.move_bottleneck_card(
            self.session, self.shop_id, card.id, "withdraw", now=self.now, reason_code=reason
        )
        setattr(self.counts, counter, getattr(self.counts, counter) + 1)
        return True

    async def create(self, key: Key, signal: Figures) -> None:
        level, item_id, metric = key
        block = {
            "window_days": self.window,
            "figures": signal.as_json(),
            "end_day": self.today.end_day.isoformat(),
            "created_end_day": self.today.end_day.isoformat(),
            "clock_end_day": self.today.end_day.isoformat(),
            "unanswered_days": 0,
            "worse": False,
            "label": None,
            "stale": False,
            reader.SHADOW: self.shadow,
        }
        card_id = uuid.uuid4()
        await writer.create_bottleneck_card(
            self.session,
            writer.NewCard(
                id=card_id,
                shop_id=self.shop_id,
                cycle=f"{KIND}:{self.today.end_day.isoformat()}",
                kind=KIND,
                subject_type=_SUBJECT[level],
                item_id=item_id or None,
                subject_label="Toàn shop" if level == states.LEVEL_SHOP else f"Sản phẩm {item_id}",
                change_after={
                    "metric": metric,
                    "strategies": [dict(s) for s in signal.strategies],
                },
                reason=f"Điểm nghẽn: {metric}",
                metric=metric,
                origin=None,
                now=self.now,
                priority=signal.rank or 0,
                title=f"Điểm nghẽn {metric}",
                meta={META_KEY: block},
            ),
        )
        await self.session.flush()
        await writer.move_bottleneck_card(self.session, self.shop_id, card_id, "send", now=self.now)
        self.counts.created += 1


def _rank(item: tuple[Key, Figures]) -> tuple[int, Key]:
    rank = item[1].rank
    return (rank if rank is not None else 1 << 30, item[0])


async def sync(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    platform: str,
    window_days: int,
    today: Day | None,
    previous: Day | None,
    now: datetime,
    shadow: bool,
) -> SyncCounts:
    """One run of card sync for one shop (no commit). ``today`` None = the end day was not
    judged: nothing moves and the clock does not tick. ``shadow`` = the shop's read switch is not
    set: the cards are written hidden (D690)."""
    if today is None:
        return SyncCounts(window_days=window_days, not_judged=1, shadow=int(shadow))
    run = _Run(
        session,
        shop_id,
        platform=platform,
        window_days=window_days,
        today=today,
        previous=previous,
        now=now,
        shadow=shadow,
    )
    held: set[Key] = set()
    engine: dict[Key, DecisionCard] = {}
    for card in await reader.open_keyed_cards(session, shop_id, platform):
        if _is_engine(card):
            engine[key_of(card)] = card
        else:
            held.add(key_of(card))
    closed = {key for key, card in engine.items() if await run.card(card)}
    for key, signal in sorted(today.signals.items(), key=_rank):
        if key in engine or key in closed:
            continue
        if key in held:
            run.counts.skipped_manual += 1
        elif today.stale:
            run.counts.skipped_stale += 1
        else:
            await run.create(key, signal)
    return run.counts


__all__ = [
    "KIND",
    "LABEL_WORSE",
    "META_KEY",
    "REASON_EXPIRED",
    "REASON_RESOLVED",
    "REASON_WINDOW",
    "RUNNING_STATUSES",
    "UNANSWERED",
    "Day",
    "Figures",
    "Key",
    "SyncCounts",
    "is_worse",
    "key_of",
    "sync",
]
