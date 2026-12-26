"""Strategies per signal with trade-off tags and W / W* / R per platform.

Data from ``platform-matrix-v3.md`` §3 (26 rows: Shopee 16 W / 5 W* / 5 R; TikTok 1 W / 15 W* /
10 R). Trade-off tags: margin_down, cost_up, views_down, ctor_down, ctr_down, roas_down,
ad_orders_down, effort_up, stock_draw. Rule 4 conflict map: ``CONFLICTS``.
"""

from __future__ import annotations

from dataclasses import dataclass

from .inputs import Platform, Strategy, StrategyLevel, Write


# (signal, name, level S|P, shopee write, tiktok write, trade-off tags)
@dataclass(frozen=True)
class Row:
    signal: str
    name: str
    level: StrategyLevel
    shopee: Write
    tiktok: Write
    trade_off: tuple[str, ...]


_RAW: tuple[tuple[str, str, StrategyLevel, Write, Write, tuple[str, ...]], ...] = (
    ("views", "Raise the budget of a paying campaign", "S", "W", "W*", ("cost_up", "roas_down")),
    ("views", "New ads campaign", "S", "W*", "W*", ("cost_up",)),
    ("views", "Affiliate Target Campaign with samples", "P", "W*", "R", ("cost_up",)),
    ("ctr", "Title / keywords", "P", "W", "W", ("views_down",)),
    ("ctr", "Cover image", "P", "R", "R", ("ctr_down",)),
    ("ctr", "Cover video", "P", "R", "R", ("effort_up",)),
    ("ctor", "Product discount", "P", "W", "W*", ("margin_down",)),
    ("ctor", "Flash sale", "P", "W", "W*", ("margin_down", "stock_draw")),
    ("ctor", "Selling price down", "P", "W", "W*", ("margin_down",)),
    ("ctor", "Vouchers (min spend / thank-you / follower)", "S", "W", "W*", ("margin_down",)),
    ("ctor", "Gift with purchase", "P", "W", "R", ("cost_up",)),
    ("ctor", "Shipping discount", "S", "W*", "W*", ("cost_up",)),
    ("ctor", "Affiliate Open Campaign", "P", "W", "R", ("cost_up",)),
    ("ctor", "First line of the description", "P", "R", "R", ()),
    ("ctor", "Platform programme / Mega sale", "S", "R", "R", ("margin_down",)),
    ("aov", "Combo tiers / Buy More Save More", "P", "W", "W*", ("margin_down",)),
    ("aov", "Add-on deal", "P", "W", "R", ("margin_down",)),
    ("aov", "Multi-pack variations", "P", "W", "W*", ("ctor_down",)),
    ("aov", "Minimum-spend voucher", "S", "W", "W*", ("margin_down",)),
    ("aov", "New multi-pack listing", "P", "R", "R", ("views_down",)),
    (
        "ads_cost",
        "Set / raise the ROAS target; lower the budget",
        "S",
        "W",
        "W*",
        ("views_down", "ad_orders_down"),
    ),
    ("ads_cost", "Pause a campaign", "P", "W*", "W*", ("views_down",)),
    (
        "ads_cost",
        "Remove a product from a campaign",
        "P",
        "W*",
        "W*",
        ("views_down", "ad_orders_down"),
    ),
    ("affiliate_cost", "Lower the commission (shop or product)", "S", "W", "R", ("views_down",)),
    ("discount_cost", "Smaller / end a voucher", "S", "W", "W*", ("ctor_down",)),
    ("discount_cost", "Shrink / end a discount; price up", "P", "W", "W*", ("ctor_down",)),
)

_ROWS: tuple[Row, ...] = tuple(Row(*r) for r in _RAW)

#: engine metric -> catalog signal
SIGNAL_OF_METRIC = {
    "views": "views",
    "ctr": "ctr",
    "ctor": "ctor",
    "aov": "aov",
    "ads_ratio": "ads_cost",
    "ads_roas": "ads_cost",
    "margin": "discount_cost",
    # ETL-B3 (design note §6.2): Shop / Product · Affiliate, Shop · Discount, Product · Discount
    "affiliate_ratio": "affiliate_cost",
    "affiliate_rate": "affiliate_cost",
    "offers_ratio": "discount_cost",
    "price_floor": "discount_cost",
}

#: rule 4: a trade-off tag worsens an open signal on the same product with one of these metrics
CONFLICTS: dict[str, frozenset[str]] = {
    "margin_down": frozenset({"margin", "ads_ratio", "ads_roas", "affiliate_rate", "price_floor"}),
    # D697: a cost-adding strategy also worsens an open below-floor signal
    "cost_up": frozenset({"margin", "ads_ratio", "ads_roas", "affiliate_rate", "price_floor"}),
    "views_down": frozenset({"views"}),
    "ctor_down": frozenset({"ctor"}),
    "ctr_down": frozenset({"ctr"}),
    "roas_down": frozenset({"ads_roas"}),
    "ad_orders_down": frozenset({"ads_roas"}),
}


def strategies_for(
    metric: str, platform: Platform, *, shop_only: bool = False
) -> tuple[Strategy, ...]:
    signal = SIGNAL_OF_METRIC[metric]
    out = []
    for row in _ROWS:
        if row.signal != signal or (shop_only and row.level != "S"):
            continue
        write: Write = getattr(row, platform)  # the row has one field per Platform value
        out.append(Strategy(row.name, row.level, write, row.trade_off))
    return tuple(out)


def has_shop_level_strategy(metric: str) -> bool:
    signal = SIGNAL_OF_METRIC[metric]
    return any(row.signal == signal and row.level == "S" for row in _ROWS)


def all_rows() -> tuple[Row, ...]:
    return _ROWS
