"""P98 / ADR-122 d.2-d.3: the stored funnel per source as the one read model of Lượt xem, lượt
nhấp, CTR and CTOR.

``shopee_source_metrics_daily`` (built by :mod:`.materialize`) holds, per day, six source rows
for the shop (``item_id`` NULL) and for each product the item-traffic reader covered. Here they
are summed over a window -- ratios always from the window's sums, never averaged per day -- into
the engine's :class:`FunnelBase`:

- **Shop scope:** the shop rows. A day of the window that has a gold day row but no source rows
  yet (built before migration 126 / the backfill) adds its đơn / GMV / lợi nhuận to the residual
  ``chenh_lech_nguon``, so đơn always add up to Tổng quan.
- **Product scope:** the products' source rows when they cover every day the products sold or were
  seen; otherwise one all-source funnel from ``shopee_product_metrics_daily`` stands in
  (``source_detail="all_sources"``, carried on ``the_san_pham_khac``) and the card says so.
- **CTR = lượt nhấp ÷ lượt xem; CTOR = đơn (WindowTotals) ÷ lượt nhấp**, so Lượt xem × CTR × CTOR =
  Đơn exactly. The residual has orders but never traffic (``FunnelBase.total`` counts it as 0).
- **The totals are the window totals' (F1, 2026-11-25; ``day_totals``).** đơn and GMV of a scope are
  its stored shop / product day rows -- the figures of Tổng quan and the picker's table; the
  source rows only split them. Source rows that add up to less leave the difference on the
  residual; to more are scaled down (a stale source stamp), never shown as extra sales.
- A non-residual source with no traffic rows and no đơn over the whole window, while the scope
  has traffic elsewhere, is a source with nothing in it: its views / clicks are 0, not unknown.
- Ads (``AdShare``) sit on ``the_san_pham_khac`` only; a field Shopee never posted for the scope is
  ``None`` (product rows carry spend and GMV only). Shop scope: a window with a selling day that
  has no ad figures has :data:`ADS_UNKNOWN`, never the other days' sum.

``contribution_rate`` -- the profit of one extra đồng of GMV at today's prices -- is the scope's
contribution before ads ÷ its order-line GMV over the window (the ``profit_per_gmv`` the voucher
evaluator uses, ``shopee_recommendations.evaluate``), ``None`` when a line has no real giá vốn.

:func:`load_rows` reads the window once; :func:`base_from_rows` is pure (tests build rows by
hand); :func:`flow_tables` turns the rows into the flow tables every screen reads.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal, cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.money import ZERO
from juli_backend.facts.anchor import anchor_for
from juli_backend.models.shopee_metrics import (
    RESIDUAL_ITEM,
    ShopeeProductMetricsDaily,
    ShopeeShopMetricsDaily,
    ShopeeSourceMetricsDaily,
)
from juli_backend.models.stock_alert import ShopeeStockHistory
from juli_backend.services.metrics.compute import order_basis_label_vi
from juli_backend.services.metrics.registry import Platform
from juli_backend.services.shopee_analytics.stored import ORDER_TYPE, capped, known_profit
from juli_backend.services.shopee_analytics.unavailable_days import (
    StockRead,
    unavailable_by_item,
)
from juli_backend.services.shopee_analytics.windows import Window, resolve_window
from juli_backend.services.shopee_builder.engine.contract import (
    RESIDUAL,
    SOURCES,
    AdShare,
    FunnelBase,
    Source,
    SourceFunnel,
)
from juli_backend.services.shopee_profit import registry_ratios as rr
from juli_backend.services.shopee_profit.flows import (
    FLOW_LABELS,
    FLOW_ORDER,
    FlowMetrics,
    FlowTable,
    FlowTables,
)
from juli_backend.services.shopee_profit.order_profit import counts_in_sales
from juli_backend.services.stock_alert import stock_basis as sb

if TYPE_CHECKING:
    from juli_backend.services.shopee_analytics.compute import PeriodView

#: the one line every payload that shows CTOR carries (ADR-122 d.2)
#: ETL-G1 gap 6: the đơn's basis named from the registry (a qualifier, the "CTOR" label unchanged)
CTOR_NOTE = f"CTOR = {order_basis_label_vi('ctor')} ÷ lượt nhấp"
BASIS_SOURCES = "source_funnel"
BASIS_FLOWS = "flow_tables"
FALLBACK_NOTE = (
    "Chưa dựng phễu theo nguồn cho kỳ này: lượt xem, lượt nhấp lấy từ bảng lưu lượng như trước."
)
ALL_SOURCES_NOTE = "Sản phẩm chưa có số theo từng nguồn: dùng phễu gộp mọi nguồn."
#: where the all-source funnel of a product sits (the card's source: every driver reaches it)
ALL_SOURCES_KEY: Source = "the_san_pham_khac"
ADS_SOURCE: Source = "the_san_pham_khac"
_ADS_FIELDS = ("views", "clicks", "orders", "gmv", "spend")
#: the shop ran ads in the window but a day with product-card sales has no ad figures: every
#: figure of the overlay is unknown, so Organic and Quảng cáo are "—" (decision #163)
ADS_UNKNOWN = AdShare(None, None, None, None, None)


# -- stored rows -------------------------------------------------------------------------------


@dataclass(frozen=True)
class SourceDay:
    """One ``shopee_source_metrics_daily`` row (``item_id`` None = the shop)."""

    day: date
    item_id: str | None
    source: str
    views: int | None
    clicks: int | None
    orders: int
    gmv: Decimal
    profit: Decimal | None
    ads_views: int | None = None
    ads_clicks: int | None = None
    ads_orders: int | None = None
    ads_gmv: Decimal | None = None
    ads_spend: Decimal | None = None


@dataclass(frozen=True)
class ScopeDay:
    """One gold day row: the shop's (``item_id`` None) or a product's."""

    day: date
    item_id: str | None
    orders: int
    gmv: Decimal
    profit: Decimal | None
    views: int | None = None
    clicks: int | None = None
    ads_spend: Decimal | None = None


@dataclass(frozen=True)
class FunnelRows:
    """A window's stored funnel rows plus the gold day rows they must add up to."""

    window: Window
    sources: tuple[SourceDay, ...] = ()
    shop_days: tuple[ScopeDay, ...] = ()
    product_days: tuple[ScopeDay, ...] = ()
    #: F2: ``{item_id: days the product was out of stock or unlisted}`` (GMT+7 days); empty when
    #: the stock history is unknown. Product scopes of the forecast base leave these days out.
    unavailable: Mapping[str, frozenset[date]] = field(default_factory=dict)

    @property
    def available(self) -> bool:
        """The shop has source rows in this window (else the screens keep today's tables)."""
        return any(r.item_id is None for r in self.sources)

    def covered_days(self) -> int:
        return len({r.day for r in self.sources if r.item_id is None})


def unavailable_from_history(hist: Iterable[Any], window: Window) -> dict[str, frozenset[date]]:
    """Stored stock reads (``ShopeeStockHistory`` rows; ``read_at`` aware or naive UTC, made naive
    UTC by ``stock_basis.naive_utc``) -> the products' unavailable
    days inside ``window``; the day is the GMT+7 one the stock alert uses, and so is the stock
    figure (``stock_basis.basis``: Kho hàng ``available``, else ``sellable``). ``sellable`` alone
    is the "Gói Sẵn Giao Nhanh" prepared stock, 0 for a shop that does not use it."""
    reads = []
    for h in hist:
        read_at = sb.naive_utc(h.read_at)
        day = sb.local_day(read_at)
        if window.start <= day <= window.end:
            stock = sb.basis(h.sellable, h.available)
            reads.append(
                StockRead(h.item_id, h.variation_id or "", day, read_at, stock, h.listing_status)
            )
    return unavailable_by_item(reads)


async def load_rows(session: AsyncSession, shop_id: uuid.UUID, window: Window) -> FunnelRows:
    """The window's source rows, shop day rows and product day rows (three reads)."""
    t = ShopeeSourceMetricsDaily
    src = (
        (
            await session.execute(
                select(t).where(t.shop_id == shop_id, t.day >= window.start, t.day <= window.end)
            )
        )
        .scalars()
        .all()
    )
    s = ShopeeShopMetricsDaily
    shop = (
        (
            await session.execute(
                select(s).where(
                    s.shop_id == shop_id,
                    s.order_type == ORDER_TYPE,
                    s.day >= window.start,
                    s.day <= window.end,
                )
            )
        )
        .scalars()
        .all()
    )
    p = ShopeeProductMetricsDaily
    prod = (
        (
            await session.execute(
                select(p).where(
                    p.shop_id == shop_id,
                    p.order_type == ORDER_TYPE,
                    p.item_id != RESIDUAL_ITEM,
                    p.day >= window.start,
                    p.day <= window.end,
                )
            )
        )
        .scalars()
        .all()
    )
    # P100-A (B.17): a day whose order data never arrived (shop đơn NULL) is "chưa có dữ liệu":
    # its source, shop and product rows stay out of every total and rate of the window
    no_data = {r.day for r in shop if r.orders is None}
    src = [r for r in src if r.day not in no_data]
    shop = [r for r in shop if r.day not in no_data]
    with_data = {r.day: r for r in shop}
    prod = [r for r in prod if r.day in with_data]
    # a product never out-sells its shop on a day (stale pre-P99 period stamps, A.3)
    held = {id(r): capped(r.orders or 0, r.gmv or ZERO, with_data[r.day]) for r in prod}
    h = ShopeeStockHistory
    # read_at is UTC: a GMT+7 day d spans d-1 17:00 .. d 17:00 UTC, so pad by one day each side
    # (the naive bounds below are read as UTC by the column type)
    hist = (
        await session.execute(
            select(
                h.item_id, h.variation_id, h.read_at, h.sellable, h.available, h.listing_status
            ).where(
                h.shop_id == shop_id,
                h.read_at >= datetime.combine(window.start - timedelta(days=1), time.min),
                h.read_at < datetime.combine(window.end + timedelta(days=1), time.min),
            )
        )
    ).all()
    return FunnelRows(
        window,
        tuple(
            SourceDay(
                r.day,
                r.item_id,
                r.source,
                r.views,
                r.clicks,
                r.orders or 0,
                r.gmv or ZERO,
                r.profit,
                r.ads_views,
                r.ads_clicks,
                r.ads_orders,
                r.ads_gmv,
                r.ads_spend,
            )
            for r in src
        ),  # fmt: skip
        tuple(
            ScopeDay(
                r.day,
                None,
                r.orders or 0,
                r.gmv or ZERO,
                None if (r.detail or {}).get("profit_partial") else known_profit(r),
                views=r.views,
            )
            for r in shop
        ),
        tuple(
            ScopeDay(
                r.day,
                r.item_id,
                held[id(r)][0],
                held[id(r)][1],
                r.profit,
                r.views,
                r.clicks,
                r.ads_spend,
            )
            for r in prod
        ),  # fmt: skip
        unavailable_from_history(hist, window),
    )


# -- sums --------------------------------------------------------------------------------------


def _plus(a: Any, b: Any) -> Any:
    if b is None:
        return a
    return b if a is None else a + b


@dataclass
class _Acc:
    """One source of one scope over the window: sums; None = no day had a value.

    P99: ``profit`` sums the days whose profit is known (None only when no day is), and
    ``profit_orders`` their đơn, so one day without giá vốn no longer blanks the window's profit;
    ``profit_days`` / ``days`` count the days with a known profit / with any row."""

    views: int | None = None
    clicks: int | None = None
    orders: int = 0
    gmv: Decimal = ZERO
    profit: Decimal | None = None
    profit_orders: int = 0
    ads: dict[str, Any] = field(default_factory=lambda: dict.fromkeys(_ADS_FIELDS))
    day_set: set[date] = field(default_factory=set)
    profit_day_set: set[date] = field(default_factory=set)

    @property
    def days(self) -> int:
        return len(self.day_set)

    @property
    def profit_days(self) -> int:
        return len(self.profit_day_set)

    def add(self, orders: int, gmv: Decimal, profit: Decimal | None, day: date) -> None:
        self.orders += orders
        self.gmv += gmv
        self.day_set.add(day)
        if profit is not None:
            self.profit = (self.profit or ZERO) + profit
            self.profit_orders += orders
            self.profit_day_set.add(day)

    def add_row(self, r: SourceDay) -> None:
        self.views = _plus(self.views, r.views)
        self.clicks = _plus(self.clicks, r.clicks)
        self.add(r.orders, r.gmv, r.profit, r.day)
        for f, v in zip(
            _ADS_FIELDS,
            (r.ads_views, r.ads_clicks, r.ads_orders, r.ads_gmv, r.ads_spend),
            strict=True,
        ):
            self.ads[f] = _plus(self.ads[f], v)


@dataclass
class _Scope:
    accs: dict[str, _Acc]
    detail: Literal["per_source", "all_sources"]


def _active(d: ScopeDay) -> bool:
    return bool(d.orders or d.gmv or d.views or d.clicks)


def _item_per_source(rows: FunnelRows, item_id: str) -> bool:
    """The product's source rows cover every day it sold or was seen."""
    covered = {r.day for r in rows.sources if r.item_id == item_id}
    active = {d.day for d in rows.product_days if d.item_id == item_id and _active(d)}
    return active <= covered


def _scope(rows: FunnelRows, item_ids: Sequence[str]) -> _Scope:
    accs: dict[str, _Acc] = {s: _Acc() for s in SOURCES}
    if not item_ids:
        covered = {r.day for r in rows.sources if r.item_id is None}
        for r in rows.sources:
            if r.item_id is None and r.source in accs:
                accs[r.source].add_row(r)
        for d in rows.shop_days:
            if d.day not in covered:
                accs[RESIDUAL].add(d.orders, d.gmv, d.profit, d.day)
        return _Scope(accs, "per_source")
    wanted = set(item_ids)
    if all(_item_per_source(rows, i) for i in wanted):
        pairs = {(r.item_id, r.day) for r in rows.sources if r.item_id in wanted}
        for r in rows.sources:
            if r.item_id in wanted and r.source in accs:
                accs[r.source].add_row(r)
        for d in rows.product_days:
            if d.item_id in wanted and (d.item_id, d.day) not in pairs:
                accs[RESIDUAL].add(d.orders, d.gmv, d.profit, d.day)
        return _Scope(accs, "per_source")
    one = _Acc()
    for d in rows.product_days:
        if d.item_id in wanted:
            one.views = _plus(one.views, d.views)
            one.clicks = _plus(one.clicks, d.clicks)
            one.add(d.orders, d.gmv, d.profit, d.day)
            one.ads["spend"] = _plus(one.ads["spend"], d.ads_spend)
    return _Scope({ALL_SOURCES_KEY: one}, "all_sources")


def _reconciled(
    rows: FunnelRows, item_ids: Sequence[str], sources: tuple[SourceFunnel, ...]
) -> tuple[SourceFunnel, ...]:
    """The sources with đơn and GMV adding up to the scope's own day rows (module docstring)."""
    wanted = set(item_ids)
    held = rows.product_days if wanted else rows.shop_days
    mine = [d for d in held if not wanted or d.item_id in wanted]
    if not mine or all(s.source != RESIDUAL for s in sources):
        return sources  # nothing to add up to, or the all-source funnel (the day rows themselves)
    seen = {(d.item_id, d.day) for d in mine}
    # a source row on a day without a day row has nothing to add up to: it counts as it is
    loose = [
        r
        for r in rows.sources
        if (r.item_id in wanted if wanted else r.item_id is None)
        and r.source in SOURCES
        and (r.item_id, r.day) not in seen
    ]
    out = sources
    for name in ("orders", "gmv"):
        want = sum((Decimal(getattr(d, name)) for d in mine), ZERO)
        want += sum((Decimal(getattr(r, name)) for r in loose), ZERO)
        got = sum((getattr(s, name) for s in out), ZERO)
        if got > want:
            k = want / got
            # the last source takes the division's remainder, so the total is exact
            scaled = [getattr(s, name) * k for s in out]
            top = max(range(len(out)), key=lambda i: scaled[i])
            scaled[top] += want - sum(scaled, ZERO)
            out = tuple(replace(s, **{name: v}) for s, v in zip(out, scaled, strict=True))
        elif got < want:
            out = tuple(
                replace(s, **{name: getattr(s, name) + want - got}) if s.source == RESIDUAL else s
                for s in out
            )
    return out


def _ads(acc: _Acc) -> AdShare | None:
    if all(acc.ads[f] is None for f in _ADS_FIELDS):
        return None
    a = acc.ads
    return AdShare(
        *(None if a[f] is None else Decimal(a[f]) for f in _ADS_FIELDS)  # views .. spend
    )


def _selling_card_rows(rows: FunnelRows) -> list[SourceDay | None]:
    """One entry per shop day with product-card sales (Thẻ sản phẩm + residual, or a day with
    sales and no source row yet): the card row that carries the day's ads overlay, if any."""
    shop = [r for r in rows.sources if r.item_id is None]
    card = {r.day: r for r in shop if r.source == ADS_SOURCE}
    sold = {r.day for r in shop if r.source in (ADS_SOURCE, RESIDUAL) and (r.orders or r.gmv)}
    covered = {r.day for r in shop}
    sold |= {d.day for d in rows.shop_days if d.day not in covered and (d.orders or d.gmv)}
    return [card.get(day) for day in sorted(sold)]


def _whole_window_ads(
    rows: FunnelRows, sources: tuple[SourceFunnel, ...]
) -> tuple[SourceFunnel, ...]:
    """The shop's ads overlay only where it speaks for the window: a selling day without ad GMV
    or đơn makes the whole overlay :data:`ADS_UNKNOWN`; a count one selling day lacks is None
    (never the other days' sum). A window with no ad figure at all stays without an overlay."""
    sold = _selling_card_rows(rows)

    def whole(share: AdShare) -> AdShare:
        have = [r for r in sold if r is not None]
        if len(have) < len(sold) or any(r.ads_gmv is None or r.ads_orders is None for r in have):
            return ADS_UNKNOWN
        return AdShare(
            None if any(r.ads_views is None for r in have) else share.views,
            None if any(r.ads_clicks is None for r in have) else share.clicks,
            share.orders,
            share.gmv,
            None if any(r.ads_spend is None for r in have) else share.spend,
        )

    return tuple(s if s.ads is None else replace(s, ads=whole(s.ads)) for s in sources)


def _days(scope: _Scope) -> tuple[int, int]:
    """(days with a known profit, days with any row) over the scope's sources."""
    known: set[date] = set()
    seen: set[date] = set()
    for a in scope.accs.values():
        known |= a.profit_day_set
        seen |= a.day_set
    return len(known), len(seen)


def _sources(scope: _Scope) -> tuple[SourceFunnel, ...]:
    has_traffic = any(a.views is not None for k, a in scope.accs.items() if k != RESIDUAL)
    # a source without a known day adds 0 to a scope that has one; with no known day at all the
    # scope's profit stays unknown. A source with no rows is 0, as before.
    any_known = any(a.profit is not None for a in scope.accs.values())
    out: list[SourceFunnel] = []
    for key, a in scope.accs.items():
        profit = a.profit
        if profit is None and (any_known or not a.days):
            profit = ZERO
        views, clicks = a.views, a.clicks
        if key == RESIDUAL:
            views = clicks = None
        elif has_traffic and views is None and clicks is None and a.orders == 0 and a.gmv == 0:
            views = clicks = 0  # a source with nothing in it, not an unknown one
        out.append(
            SourceFunnel(
                source=cast(Source, key),
                views=None if views is None else Decimal(views),
                clicks=None if clicks is None else Decimal(clicks),
                orders=Decimal(a.orders),
                gmv=a.gmv,
                profit=profit,
                ads=_ads(a) if key == ADS_SOURCE else None,
                profit_orders=Decimal(a.profit_orders),
            )
        )
    return tuple(out)


def base_from_rows(
    rows: FunnelRows,
    shop_id: str,
    *,
    item_ids: Sequence[str] = (),
    contribution_rate: Decimal | None = None,
    day_totals: bool = False,
) -> FunnelBase:
    """``day_totals`` (Shopee: hiện tại, the picker, the plan): đơn and GMV add up to the
    scope's own day rows (module docstring). Never for TikTok: Tab cửa hàng
    overlaps its other sources.

    The window's :class:`FunnelBase` for the shop (``item_ids`` empty) or those products.
    Pure. A scope without traffic rows keeps views / clicks ``None`` ("chưa có dữ liệu")."""
    scope = _scope(rows, item_ids)
    profit_days, days = _days(scope)
    if rows.shop_days:  # P100-A (A.7): the window's days with order data, the same for any scope
        days = len({d.day for d in rows.shop_days})
    sources = _sources(scope)
    if not item_ids:  # a product's ads come from the ads report: no row there is no ad
        sources = _whole_window_ads(rows, sources)
    return FunnelBase(
        shop_id=shop_id,
        scope="products" if item_ids else "shop",
        item_ids=tuple(item_ids),
        window_start=rows.window.start,
        window_end=rows.window.end,
        sources=_reconciled(rows, item_ids, sources) if day_totals else sources,
        contribution_rate=contribution_rate,
        source_detail=scope.detail,
        profit_days=profit_days,
        days=days,
    )


def views_coverage(rows: FunnelRows, *, platform: str) -> tuple[int, int] | None:
    """(counted days that state views, counted days) of the window; None without shop source rows
    (the screens then keep the traffic table). A counted day is a day with a shop day row (else a
    day with shop source rows). It lacks views when its shop-level views are absent (S1 guard,
    batch-0102), so a source without views by design (Tiếp thị liên kết) never counts.

    TikTok: the shop day's views decide alone; a day with shop views but no A-34 per-source
    breakdown keeps W3.1 #28 (each source is the sum over the days that have it).
    Shopee: the shop views AND a non-residual shop source stating views: a day without a
    traffic upload can carry shop views spread from the products' period flows
    (``materialize`` when ``traffic.basis == "none"``), which are not the day's traffic."""
    shop = [r for r in rows.sources if r.item_id is None]
    if not shop:
        return None
    by_source = {r.day for r in shop if r.source != RESIDUAL and r.views is not None}
    if not rows.shop_days:
        counted = {r.day for r in shop}
        return len(by_source & counted), len(counted)
    counted = {d.day for d in rows.shop_days}
    stated = {d.day for d in rows.shop_days if d.views is not None}
    if platform != Platform.tiktok:
        stated &= by_source
    return len(stated & counted), len(counted)


def views_coverage_json(rows: FunnelRows, *, platform: str) -> dict[str, Any] | None:
    """The answer's ``views_coverage`` (data, no caption; the shape of ``cancelled_coverage``)."""
    cov = views_coverage(rows, platform=platform)
    if cov is None:
        return None
    return {"days_with": cov[0], "days": cov[1], "share": cov[0] / cov[1] if cov[1] else 1.0}


def on_views_coverage(base: FunnelBase, rows: FunnelRows, *, platform: str) -> FunnelBase:
    """The screens' rule (ruling B, ads-overlay form): a shop window with a counted day without
    views has NO views, clicks, CTR or CTOR -- unknown, never the other days' partial sum. Every
    source's views / clicks and the ads overlay's go ``None``; đơn, GMV and the rest stay. The
    engine's windows do not call this (they judge the newest complete day). Product scopes keep
    their own rows (their sparse days are a separate gap). A window where NO day states views keeps
    today's reading (no traffic at all: already unknown, the TikTok breakdown-missing rule)."""
    cov = views_coverage(rows, platform=platform)
    if base.scope != "shop" or cov is None or cov[0] == 0 or cov[0] >= cov[1]:
        return base  # no day states views: the traffic is already unknown (W3.1 "no breakdown")
    sources = tuple(
        replace(
            s,
            views=None,
            clicks=None,
            ads=None if s.ads is None else replace(s.ads, views=None, clicks=None),
        )
        for s in base.sources
    )
    return replace(base, sources=sources, views_known=False)


def known_total(base: FunnelBase, name: Literal["views", "clicks"]) -> Decimal | None:
    """Views / clicks of the scope: the sources that report them (the residual never does);
    None when none does. Equals ``base.total(name)`` whenever every source reports."""
    values = [
        getattr(s, name)
        for s in base.sources
        if s.source != RESIDUAL and getattr(s, name) is not None
    ]
    return sum(values, ZERO) if values else None


@dataclass(frozen=True)
class FunnelNumbers:
    """Lượt xem, lượt nhấp, CTR and CTOR of one scope, CTOR on the given đơn (WindowTotals)."""

    views: Decimal | None
    clicks: Decimal | None
    orders: Decimal | None
    basis: str
    note: str | None = None

    @property
    def ctr(self) -> Decimal | None:
        if self.views is None or self.clicks is None or self.views <= 0:
            return None
        return rr.ctr(self.clicks, self.views)

    @property
    def ctor(self) -> Decimal | None:
        if self.clicks is None or self.orders is None or self.clicks <= 0:
            return None
        return rr.ctor(self.orders, self.clicks)


def numbers(base: FunnelBase, orders: int | Decimal | None) -> FunnelNumbers:
    """The base's traffic with CTOR on ``orders`` (WindowTotals đơn of the same scope)."""
    return FunnelNumbers(
        known_total(base, "views"),
        known_total(base, "clicks"),
        None if orders is None else Decimal(orders),
        BASIS_SOURCES,
        ALL_SOURCES_NOTE if base.source_detail == "all_sources" else None,
    )


# -- contribution rate -------------------------------------------------------------------------


def _covered(view: PeriodView, item_ids: Iterable[str]) -> list[tuple[Any, Any]]:
    """The scope's lines inside the profit base whose every cost is known (a real giá vốn)."""
    wanted = set(item_ids)
    return [
        (ln, pb)
        for ln, pb in view.pairs
        if pb.excluded_reason is None
        and (not wanted or ln.product_id in wanted)
        and pb.organic_contribution is not None
        and view.costs.line_is_real(ln)
    ]


def contribution_rate(view: PeriodView, item_ids: Iterable[str] = ()) -> Decimal | None:
    """Decision #42 / #44: Lợi nhuận đóng góp (before ads AND affiliate) per đồng of order-line
    GMV, over the scope's covered lines (every cost known, a real giá vốn; the window's prices).
    The rate measured on the covered lines stands for every order of the scope (P9 / D6: scaled
    over the days with costs, never a sum of the covered days divided by every day). ``None``
    without a covered line. A refund line's cost counts; its GMV does not (not a sale)."""
    lines = _covered(view, item_ids)
    gmv = sum((ln.order_value for ln, _ in lines if counts_in_sales(ln)), ZERO)
    if gmv <= 0:
        return None
    return sum((pb.organic_contribution or ZERO for _, pb in lines), ZERO) / gmv


def on_contribution(base: FunnelBase, rate: Decimal | None) -> FunnelBase:
    """Decision #42: the card basis. Every source's profit = Lợi nhuận đóng góp = ``rate`` x its
    GMV (before ads and affiliate), standing on all its orders (``profit_orders`` = đơn), so
    extra orders, the AOV effect and break-even all use ONE rate (``contribution_rate``). The
    stored day profit (after ads) is no longer the card basis. ``rate`` None = profit unknown."""
    sources = tuple(
        replace(
            s,
            profit=None if rate is None else rate * s.gmv,
            profit_orders=s.orders,
        )
        for s in base.sources
    )
    return replace(
        base,
        sources=sources,
        contribution_rate=rate,
        profit_days=base.days if rate is not None else 0,
    )


# -- the screens' flow tables ------------------------------------------------------------------


def _table(scope: _Scope, raw: FlowTable | None) -> FlowTable:
    """The scope's five flows plus the residual (only when non-zero), as the screens show them;
    the ads overlay stays the raw table's."""
    rows: list[FlowMetrics] = []
    for f in FLOW_ORDER:
        a = scope.accs.get(f.value, _Acc())
        old = raw.row(f.value) if raw is not None else None
        rows.append(
            FlowMetrics(
                f.value,
                FLOW_LABELS[f],
                a.views,
                a.clicks,
                a.orders,
                a.gmv,
                old.ads if old is not None else None,
            )
        )
    res = scope.accs[RESIDUAL]
    if res.orders or res.gmv:
        rows.append(FlowMetrics(RESIDUAL, FLOW_LABELS[RESIDUAL], None, None, res.orders, res.gmv))
    return FlowTable(tuple(rows), sum((r.gmv for r in rows), ZERO), sum(r.orders for r in rows))


def flow_tables(rows: FunnelRows, raw: FlowTables | None) -> FlowTables | None:
    """The screens' flow tables from the stored funnel: the shop table, and each product whose
    source rows cover its window (other products keep their traffic-table rows). ``raw`` (today's
    tables) is returned unchanged when the shop has no source rows in the window."""
    if raw is None or not rows.available:
        return raw
    shop = _table(_scope(rows, ()), raw.shop)
    products = dict(raw.products)
    for item in sorted({r.item_id for r in rows.sources if r.item_id is not None}):
        scope = _scope(rows, (item,))
        if scope.detail == "per_source":
            products[item] = _table(scope, raw.products.get(item))
    return FlowTables(shop, products)


def apply_to_view(view: PeriodView, rows: FunnelRows) -> PeriodView:
    """Make ``view`` read the stored funnel: its flow tables and WindowTotals traffic (the screens'
    path only; the rebuild reads the raw tables)."""
    view.data.funnel = rows
    view.flows = flow_tables(rows, view.flows)
    view._metrics = None
    return view


def basis_json(rows: FunnelRows | None) -> dict[str, Any]:
    """The ``funnel`` block of a payload: where Lượt xem / CTR / CTOR come from."""
    ok = rows is not None and rows.available
    out: dict[str, Any] = {
        "basis": BASIS_SOURCES if ok else BASIS_FLOWS,
        "ctor_note": CTOR_NOTE,
        "note": None if ok else FALLBACK_NOTE,
    }
    if rows is not None:
        out["days_with_sources"] = rows.covered_days()
        out["window_days"] = rows.window.days
    return out


# -- entry points ------------------------------------------------------------------------------


async def anchor_window(session: AsyncSession, shop_id: uuid.UUID) -> Window | None:
    """The last 30 complete days ending at the Tổng quan anchor (None without Shopee data)."""
    anchor = await anchor_for(session, shop_id)
    return None if anchor is None else resolve_window("30d", as_of=anchor.day)


async def load_funnel_base(
    session: AsyncSession,
    shop_id: uuid.UUID,
    *,
    item_ids: Sequence[str] = (),
    window: Window,
    view: PeriodView | None = None,
) -> FunnelBase:
    """The "before" of an option (ADR-122 d.2) for the shop or ``item_ids`` over ``window``
    (normally :func:`anchor_window`). ``view`` = the same window's view when the caller has one
    (for ``contribution_rate``); otherwise it is loaded."""
    rows = await load_rows(session, shop_id, window)
    if view is None or view.window != window:
        from juli_backend.services.shopee_analytics import loaders, service

        ctx = await loaders.load_context(session, shop_id)
        ctx = replace(ctx, rules=ctx.rules.for_month(f"{window.end:%Y-%m}"))
        view = await service.load_view(session, shop_id, ctx, window)
    return base_from_rows(
        rows,
        str(shop_id),
        item_ids=tuple(item_ids),
        contribution_rate=contribution_rate(view, item_ids),
    )


__all__ = [
    "ADS_UNKNOWN",
    "ALL_SOURCES_NOTE",
    "CTOR_NOTE",
    "FALLBACK_NOTE",
    "FunnelNumbers",
    "FunnelRows",
    "ScopeDay",
    "SourceDay",
    "anchor_window",
    "apply_to_view",
    "base_from_rows",
    "basis_json",
    "contribution_rate",
    "flow_tables",
    "known_total",
    "load_funnel_base",
    "load_rows",
    "numbers",
    "on_contribution",
    "on_views_coverage",
    "views_coverage",
    "views_coverage_json",
]
