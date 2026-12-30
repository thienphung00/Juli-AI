"""Written allocation rules (doc §6, §7) as pure functions.

- :func:`channel_partition` splits **shop GMV** into non-overlapping channels: affiliate first,
  ads capped at gmv − affiliate, organic the remainder (≥ 0). An order both affiliate- and
  ads-attributed counts as affiliate (owner 2026-11-15). The arithmetic is the registry's
  ``channel_gmv_*`` formulas, run by :mod:`.compute`. :func:`channel_day` is that rule on one
  day (GMV and đơn, plus the named overlap): the channel-split materializer's one calculation.
- :func:`shop_lines` builds the labelled "Cả shop" lines that close Σ product to the shop:
  ads with no product stay "Quảng cáo chưa gán sản phẩm" (no hidden spread). What the three
  named lines do not explain is carried by a fourth, labelled remainder line (never hidden).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from juli_backend.services.metrics.components import Components
from juli_backend.services.metrics.compute import raw_value
from juli_backend.services.metrics.registry import CHANNEL_ADS_GMV, CHANNEL_ADS_ORDERS
from juli_backend.services.shopee_profit.money import ZERO

CHANNELS = ("affiliate", "ads", "organic")


def channel_partition(
    gmv: Decimal | None, affiliate_gmv: Decimal | None, ads_gmv: Decimal | None
) -> dict[str, Decimal | None]:
    """``{"affiliate", "ads", "organic"}`` GMV adding up to ``gmv``; ``None`` where unknown."""
    comps: Components = {"gmv": gmv, "affiliate_gmv": affiliate_gmv, "ads_gmv_confirmed": ads_gmv}
    out: dict[str, Decimal | None] = {}
    for ch in CHANNELS:
        value = raw_value(f"channel_gmv_{ch}", comps)
        out[ch] = value if isinstance(value, Decimal) else None
    return out


def channel_overlap(
    gmv: Decimal | None, affiliate_gmv: Decimal | None, ads_gmv: Decimal | None
) -> Decimal | None:
    """What :func:`channel_partition` drops (registry ``channel_overlap_gmv``); ``None`` when any
    figure is unknown."""
    comps: Components = {"gmv": gmv, "affiliate_gmv": affiliate_gmv, CHANNEL_ADS_GMV: ads_gmv}
    value = raw_value("channel_overlap_gmv", comps)
    return value if isinstance(value, Decimal) else None


@dataclass(frozen=True)
class ChannelDay:
    """One day's (or one product day's) channels (v10 §6.7 rule 2): ``gmv`` / ``orders`` per
    channel partition the day's total (affiliate first, Quảng cáo capped, Organic the rest), and
    ``overlap_*`` is what the cap took off Quảng cáo: the platform figure = capped + overlap.
    ``None`` = unknown (the ads figure, or the day's total, is missing)."""

    gmv: Mapping[str, Decimal | None]
    orders: Mapping[str, Decimal | None]
    overlap_gmv: Decimal | None
    overlap_orders: Decimal | None


def channel_day(components: Components) -> ChannelDay:
    """The registry's channel rule on one day's components: ``gmv`` / ``orders`` (the day's
    total), ``affiliate_gmv`` / ``affiliate_orders`` (the flagged lines, D696 rule 9) and the ads
    figure named by :data:`CHANNEL_ADS_GMV` / :data:`CHANNEL_ADS_ORDERS` (Q276). The channel
    split materializer writes it per day; every surface sums those days."""
    c = dict(components)
    gmv = channel_partition(c.get("gmv"), c.get("affiliate_gmv"), c.get(CHANNEL_ADS_GMV))
    orders = channel_partition(
        c.get("orders"), c.get("affiliate_orders"), c.get(CHANNEL_ADS_ORDERS)
    )
    over_o = raw_value("channel_overlap_orders", c)
    return ChannelDay(
        gmv,
        orders,
        channel_overlap(c.get("gmv"), c.get("affiliate_gmv"), c.get(CHANNEL_ADS_GMV)),
        over_o if isinstance(over_o, Decimal) else None,
    )


def channel_overlap_by_day(
    days: Mapping[date, tuple[Decimal | None, Decimal | None, Decimal | None]],
) -> dict[date, Decimal | None]:
    """Per day ``(gmv, ads_gmv, affiliate_gmv)`` -> that day's overlap (never negative)."""
    return {d: channel_overlap(g, aff, ads) for d, (g, ads, aff) in days.items()}


@dataclass(frozen=True)
class ShopLine:
    key: str
    label_vi: str
    #: effect on profit (no ROI, no margin on these lines)
    profit: Decimal | None
    gmv: Decimal | None = None
    orders: Decimal | None = None


@dataclass(frozen=True)
class ShopLines:
    lines: tuple[ShopLine, ...]
    products_profit: Decimal | None
    shop_profit: Decimal | None
    #: shop profit − (Σ product profit + the three named lines); 0 when the inputs share one
    #: basis. The same amount is the ``rounding_allocation`` line, so the lines add up exactly.
    gap: Decimal | None

    @property
    def residual(self) -> Decimal | None:
        """Shop profit − (Σ product profit + every line); 0 whenever the inputs are known."""
        return _minus(
            self.shop_profit, _total([self.products_profit, *(x.profit for x in self.lines)])
        )


def _total(values: Sequence[Decimal | None]) -> Decimal | None:
    if any(v is None for v in values):
        return None
    return sum((v for v in values if v is not None), ZERO)


def _minus(a: Decimal | None, b: Decimal | None) -> Decimal | None:
    return None if a is None or b is None else a - b


def shop_lines(shop: Components, products: Sequence[Mapping[str, Decimal | None]]) -> ShopLines:
    """The product sheet's last block: lines that add Σ product up to the shop.

    ``shop`` carries ``profit``, ``ads_spend``, ``other_marketing``, ``gmv``, ``orders``;
    each product carries ``profit`` (after its own allocated ads), ``ads_spend``,
    ``line_gmv``, ``line_orders``.
    """
    product_ads = _total([p.get("ads_spend") for p in products])
    unassigned = _minus(shop.get("ads_spend"), product_ads)
    other = shop.get("other_marketing")
    lines = (
        ShopLine(
            "ads_unassigned",
            "Quảng cáo chưa gán sản phẩm",
            None if unassigned is None else -unassigned,
        ),
        ShopLine("other_marketing", "Chi phí marketing khác", None if other is None else -other),
        ShopLine(
            "basis_gap",
            "Chênh lệch cơ sở",
            ZERO,
            gmv=_minus(shop.get("gmv"), _total([p.get("line_gmv") for p in products])),
            orders=_minus(shop.get("orders"), _total([p.get("line_orders") for p in products])),
        ),
    )
    products_profit = _total([p.get("profit") for p in products])
    explained = _total([products_profit, *(line.profit for line in lines)])
    gap = _minus(shop.get("profit"), explained)
    return ShopLines(
        lines=(*lines, ShopLine("rounding_allocation", "Chênh lệch làm tròn / phân bổ", gap)),
        products_profit=products_profit,
        shop_profit=shop.get("profit"),
        gap=gap,
    )
