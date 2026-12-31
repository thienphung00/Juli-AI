"""Engine input and output values (plain frozen dataclasses; no I/O).

Every sum is ``Decimal | None``: ``None`` is "unknown" and is never read as 0 (spec §6.5).
Ratios are never fields; ``values.metric`` computes them from the sums through the registry.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Literal

Platform = Literal["shopee", "tiktok"]
Level = Literal["shop", "product"]
WindowDays = Literal[7, 30, 90]
Num = Decimal | None
StrategyLevel = Literal["S", "P"]
Write = Literal["W", "W*", "R"]


@dataclass(frozen=True)
class PeriodSums:
    """The additive figures of one window (a day range) of one item or of the shop."""

    views: Num = None
    clicks: Num = None
    orders: Num = None
    gmv: Num = None
    ads_spend: Num = None
    ads_gmv_direct: Num = None
    affiliate_commission: Num = None
    #: ETL-B3: the affiliate channel's GMV and orders (channel tables, never order lines)
    affiliate_gmv: Num = None
    affiliate_orders: Num = None
    offers_cost: Num = None  # promo + voucher + combo cost (registry ``cost_offers``)
    net_revenue: Num = None
    net_revenue_known: Num = None
    contribution: Num = None  # before ads (registry ``contribution``)
    profit: Num = None
    #: last day of this window; set it on baseline windows so an overlap with the current
    #: window is caught (``baseline_overlaps_window``). ``None`` = not checked.
    end_day: date | None = None


@dataclass(frozen=True)
class SkuPrice:
    """ETL-B3 (D688 2): one SKU's price after discounts and floor price, from the existing floor
    rule (``shopee_recommendations``, handed in by the caller), and its units sold in the window
    (``None`` = unknown). A current-state input, never a window sum."""

    sku: str
    price: Decimal
    floor: Decimal
    units: Decimal | None


@dataclass(frozen=True)
class WorstDay:
    """ETL-B5 t5 (D846): one funnel metric's worst day in the current window, as the caller's one
    batched read returns it (egress S1: one row per item and metric, never every day): the day
    whose removal raises the window value the most (ties: the earliest), its funnel sums, and the
    window's stated sums and day count over the days with order data (the engine checks them
    against the stored window, edge 5, and needs 3 days, edge 2)."""

    metric: str
    day: date
    #: the day's ``views``, ``clicks``, ``orders``, ``gmv`` (``None`` = not stated that day)
    sums: PeriodSums
    #: the window's stated sums of the same fields (a day not stating a field adds nothing)
    window: PeriodSums
    #: the window's days with order data
    days: int


@dataclass(frozen=True)
class ItemSeries:
    """One item (``item_id`` ``None`` = the shop row): its window and its baseline windows.

    Contract for the callers (B2 / B18): ``baseline_windows`` are rolling windows of the SAME
    length as the engine window (7, 30 or 90 days), stepped by 7 days, newest last, together
    covering 84 days for windows 7 and 30 and 180 days for 90, and ending before the current
    window starts (no overlap). A window with an unknown field is passed as is (``None``): it
    leaves the baseline and the spread of that metric and does not by itself make the item thin.
    """

    item_id: str | None
    window: PeriodSums
    baseline_windows: tuple[PeriodSums, ...] = ()
    #: ETL-B3: the product's SKUs with a price and a floor (current window only); ``None`` = not
    #: read or no SKU has both (unknown)
    sku_prices: tuple[SkuPrice, ...] | None = None
    #: ETL-B5 t5 (D846): per funnel metric, the current window's worst day (:class:`WorstDay`),
    #: read only for a product whose rule 1 reaches (a); it removes that day (``dips``), never
    #: replaces the stored window. ``None`` = not read; ``()`` = read, no row: the (a) check does
    #: not apply (edge 5)
    worst_days: tuple[WorstDay, ...] | None = None


@dataclass(frozen=True)
class MinCounts:
    views: int = 350
    clicks: int = 140
    orders: int = 7

    def scaled(self, window_days: int) -> MinCounts:
        f = window_days / 7
        return MinCounts(int(self.views * f), int(self.clicks * f), int(self.orders * f))


@dataclass(frozen=True)
class EngineParams:
    """The owner's constants (D507, D499, ADR-106); nothing else is a threshold."""

    z: float = 1.28
    materiality: float = 0.01
    shop_explained_cut: float = 0.5
    min_windows: int = 6
    similar_value_share: float = 0.10
    min_counts: MinCounts = field(default_factory=MinCounts)


@dataclass(frozen=True)
class EngineInput:
    platform: Platform
    window_days: WindowDays
    end_day: date
    shop: ItemSeries
    products: tuple[ItemSeries, ...] = ()
    params: EngineParams = field(default_factory=EngineParams)


@dataclass(frozen=True)
class CardKey:
    level: Level
    item_id: str | None
    metric: str


@dataclass(frozen=True)
class Strategy:
    name: str
    level: StrategyLevel
    write: Write
    trade_off: tuple[str, ...]


@dataclass(frozen=True)
class HiddenStrategy:
    strategy: Strategy
    reason: str


@dataclass(frozen=True)
class Signal:
    key: CardKey
    # critical | a | b | thin_b | shop_card | shop_redirect | ads_break_even | ads_drift
    # | cost_drift
    path: str
    kind: Literal["funnel", "cost"]
    current: float
    reference: float
    bound: float | None  # the floor (funnel) or ceiling (cost) it was judged against
    sigma: float | None
    drop_pct: float
    delta_gmv: float | None
    delta_profit: float | None
    share_of_period_gmv: float | None
    explained_share: float | None = None
    notes: tuple[str, ...] = ()
    strategies: tuple[Strategy, ...] = ()
    hidden_strategies: tuple[HiddenStrategy, ...] = ()
    rank_value: float = 0.0


@dataclass(frozen=True)
class Skipped:
    key: CardKey
    reason: str  # insufficient_history | below_min_counts | unknown_input


@dataclass(frozen=True)
class EngineResult:
    """ONE ranked list by ΔGMV (owner Q230); a cost signal enters as Δprofit ÷ profit per GMV."""

    signals: tuple[Signal, ...]
    skipped: tuple[Skipped, ...]
    #: ETL-B5 t5: (a) candidates whose single-day check could not run (no or mismatching worst-day
    #: sums): kept as before. A count only, logged by the caller
    a_leave_one_out_unavailable: int = 0

    @property
    def funnel_signals(self) -> tuple[Signal, ...]:
        return tuple(s for s in self.signals if s.kind == "funnel")

    @property
    def cost_signals(self) -> tuple[Signal, ...]:
        return tuple(s for s in self.signals if s.kind == "cost")
