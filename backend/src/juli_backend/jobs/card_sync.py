"""ETL-B5: one shop's card sync run, the unit of the chain's ``card_sync`` step (spec
G-1217-bottleneck-engine v3 §6.3: Card sync after Signals).

It reads, and the decisions domain moves the cards (``domains/decisions/card_sync``):

- the window: the shop's Settings window (``shop_rules`` ``engine_window``, 7 until set; rule 8);
- the end day: the one the ``bottleneck`` step just wrote for that window (``ctx["bottleneck"]``);
  none written (no stored window, or the window failed) = nothing judged: nothing moves;
- that end day's rows and the end day before's (``BottleneckSignalsRepo.rows``; the writer keeps
  every end day, D500), each as a judged :class:`card_sync.Day` or ``None`` when it has no
  ``judged`` marker (not judged is never "clear");
- ``stale``: the marker's flag. Shopee's is the newest-complete-day rule
  (``bottleneck_signals.STALE_TAIL_DAYS``: complete day 2+ days before yesterday);
  TikTok's is NULL (not checked) and reads as not stale.

The switch is per shop (D690, D853): the caller passes whether the owner's ``bottleneck_engine``
shop rule is on (read once by the chain; NOT the ETL-R5 ``decisions.reader.mirrored``). Off = the
cards are written hidden (shadow, ``shadow`` count 1): off the seller's screens and Chat, and left
out of the decisions backfill's per-status comparison, so the R5 cut-over can still be set
(``decisions.backfill._switch``).
No commit here: the step commits.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.domains.decisions import facade as decisions
from juli_backend.models.bottleneck_signals import (
    STATUS_JUDGED,
    STATUS_SIGNAL,
    STATUS_SKIPPED,
    BottleneckSignal,
)
from juli_backend.repositories.bottleneck_signals import BottleneckSignalsRepo
from juli_backend.services.shop_rules import rules as shop_rules

Day = decisions.card_sync.Day
Figures = decisions.card_sync.Figures
SyncCounts = decisions.card_sync.SyncCounts


def _figures(row: BottleneckSignal) -> Figures:
    return Figures(
        path=row.path,
        kind=row.kind,
        rank=row.rank,
        current=row.current,
        reference=row.reference,
        bound=row.bound,
        sigma=row.sigma,
        drop_pct=row.drop_pct,
        delta_gmv=row.delta_gmv,
        delta_profit=row.delta_profit,
        share_of_period_gmv=row.share_of_period_gmv,
        explained_share=row.explained_share,
        strategies=tuple(row.strategies or ()),
        hidden_strategies=tuple(row.hidden_strategies or ()),
        notes=tuple(row.notes or ()),
    )


def day_of(end_day: date, rows: Sequence[BottleneckSignal]) -> Day | None:
    """The judged day of one (shop, window, end day)'s rows; ``None`` without a marker."""
    marker = next((r for r in rows if r.status == STATUS_JUDGED), None)
    if marker is None:
        return None
    return Day(
        end_day=end_day,
        stale=marker.stale is True,  # NULL (not checked, TikTok) reads as not stale
        signals={_key(r): _figures(r) for r in rows if r.status == STATUS_SIGNAL},
        skipped=frozenset(_key(r) for r in rows if r.status == STATUS_SKIPPED),
    )


def _key(row: BottleneckSignal) -> tuple[str, str, str]:
    return row.level, row.item_id, row.metric


async def judged_day(
    repo: BottleneckSignalsRepo, shop_id: uuid.UUID, window_days: int, end_day: date
) -> Day | None:
    return day_of(end_day, await repo.rows(shop_id, window_days, end_day))


def written_end_day(written: Mapping[str, Any], window_days: int) -> date | None:
    """The end day the ``bottleneck`` step wrote for this window in this run, if any."""
    got = written.get(str(window_days))
    if not isinstance(got, Mapping) or not got.get("end_day"):
        return None
    return date.fromisoformat(str(got["end_day"]))


async def run_shop(
    session: AsyncSession,
    shop_id: uuid.UUID,
    platform: str,
    *,
    written: Mapping[str, Any],
    now: datetime,
    switched: bool,
) -> SyncCounts:
    """One shop's card sync on the end day the ``bottleneck`` step wrote (no commit; in the
    shop's scope). ``switched``: the owner's engine switch is on (visible cards), else shadow."""
    rules = await shop_rules.get_rules(session, shop_id)
    window = int(rules.engine_window.value or shop_rules.DEFAULT_ENGINE_WINDOW)
    end_day = written_end_day(written, window)
    if end_day is None:
        return SyncCounts(window_days=window, not_judged=1, shadow=int(not switched))
    repo = BottleneckSignalsRepo(session)
    return await decisions.card_sync.sync(
        session,
        shop_id,
        platform=platform,
        window_days=window,
        today=await judged_day(repo, shop_id, window, end_day),
        previous=await judged_day(repo, shop_id, window, end_day - timedelta(days=1)),
        now=now,
        shadow=not switched,
    )


__all__ = ["day_of", "judged_day", "run_shop", "written_end_day"]
