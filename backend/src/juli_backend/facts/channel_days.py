"""The stored channel days (GAP-channel-split-daily-writer, v10 §6.7 rule 2): ONE read path.

``shop_channel_metrics_daily`` (migration 140) holds, per shop day, the Organic / Quảng cáo / TTLK
cells the channel-split materializer wrote with the registry's channel rule
(``metrics.allocation.channel_day``): TTLK = the flagged affiliate lines, Quảng cáo = the ads
figure capped at what TTLK leaves (``capped_gmv`` = the overlap the cap took off), Organic = the
rest. A known zero is a row; an unknown cell (no ads figure that day) is no row.

:func:`cells_by_day` folds the stored rows into days (the read itself is
``shopee_analytics.channel_split.load_channel_days``: facts never import models);
:func:`window_of` sums them. A day with a stored shop row but no cell of a channel makes that
channel unknown for the window (missing is never 0). No formula here: the cells are the
materializer's, this module only adds days.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

CHANNELS: tuple[str, ...] = ("organic", "ads", "affiliate")
ZERO = Decimal(0)


@dataclass(frozen=True)
class ChannelCells:
    """One day (or a window) of the shop's channels. ``gmv`` / ``orders`` per channel add up to
    the shop total with ``ads`` the CAPPED part; ``overlap_gmv`` is what the cap took off
    Quảng cáo. ``None`` = unknown. ``old_rule`` (a window): a data day of it was built by an
    older rule than the channel cells' (no cell yet), so no channel figure of it is current."""

    gmv: Mapping[str, Decimal | None]
    orders: Mapping[str, Decimal | None]
    overlap_gmv: Decimal | None
    ads_spend: Decimal | None
    affiliate_commission: Decimal | None
    old_rule: bool = False
    #: GAP-ttlk-flags-stale: a day (or a window with a day) whose TTLK flags are not in yet (after
    #: the shop's per-order affiliate report coverage, or commission with no such report): TTLK
    #: and Organic are unknown and so is the overlap line; Quảng cáo stays the ads report's.
    affiliate_unknown: bool = False


def _plus(a: Decimal | None, b: Decimal | None) -> Decimal | None:
    return None if a is None or b is None else a + b


def window_of(days: Mapping[date, ChannelCells], data_days: Iterable[date]) -> ChannelCells:
    """The sum of ``data_days`` (the days with a stored shop row): a channel one of them lacks is
    unknown for the whole window; days outside ``data_days`` are not data days (no row, not 0)."""
    gmv: dict[str, Decimal | None] = dict.fromkeys(CHANNELS, ZERO)
    orders: dict[str, Decimal | None] = dict.fromkeys(CHANNELS, ZERO)
    overlap: Decimal | None = ZERO
    spend: Decimal | None = ZERO
    commission: Decimal | None = ZERO
    affiliate_unknown = False
    for day in data_days:
        cells = days.get(day)
        if cells is not None and cells.affiliate_unknown:
            affiliate_unknown = True
        if cells is None:
            gmv = dict.fromkeys(CHANNELS)
            orders = dict.fromkeys(CHANNELS)
            overlap = spend = commission = None
            continue
        for ch in CHANNELS:
            gmv[ch] = _plus(gmv[ch], cells.gmv.get(ch))
            orders[ch] = _plus(orders[ch], cells.orders.get(ch))
        overlap = _plus(overlap, cells.overlap_gmv)
        spend = _plus(spend, cells.ads_spend)
        commission = _plus(commission, cells.affiliate_commission)
    return ChannelCells(
        gmv, orders, overlap, spend, commission, affiliate_unknown=affiliate_unknown
    )


def cells_by_day(rows: Iterable[Any]) -> dict[date, ChannelCells]:
    """Pure: stored channel rows (``day``, ``channel``, ``gmv``, ``orders``, ``capped_gmv``,
    ``ads_spend``, ``affiliate_commission``) folded into each day's cells. A day with a TTLK cell
    but no Organic / Quảng cáo cell (its ads figure was unknown) has those two ``None``."""
    by_day: dict[date, list[Any]] = defaultdict(list)
    for r in rows:
        by_day[r.day].append(r)
    out: dict[date, ChannelCells] = {}
    for day, cells in by_day.items():
        gmv: dict[str, Decimal | None] = dict.fromkeys(CHANNELS)
        orders: dict[str, Decimal | None] = dict.fromkeys(CHANNELS)
        overlap: Decimal | None = None
        spend: Decimal | None = None
        commission: Decimal | None = None
        for c in cells:
            gmv[c.channel] = (gmv[c.channel] or ZERO) + c.gmv
            orders[c.channel] = (orders[c.channel] or ZERO) + Decimal(c.orders)
            if c.channel == "ads":
                overlap = (overlap or ZERO) + (c.capped_gmv or ZERO)
                spend = c.ads_spend if spend is None else _plus(spend, c.ads_spend)
            if c.channel == "affiliate":
                commission = c.affiliate_commission
        out[day] = ChannelCells(gmv, orders, overlap, spend, commission)
    return out


__all__ = [
    "CHANNELS",
    "ChannelCells",
    "cells_by_day",
    "window_of",
]
