"""The metric registry: one id, one formula, one rounding rule per number Juli shows.

Design: ``docs/architecture/metric-registry.md`` (draft 2, owner decisions §11). A change to a
formula here is a change to every screen, export and agent tool that shows the metric, so it
bumps :data:`DERIVATION_VERSION`.

Formulas are data, not Python: an expression is either a bare id (a component of
:mod:`.components` when one exists by that id, else another metric) or a tuple whose first
element is an operator:

==============  ==================================================================
``("sum", *e)``     Σ of the operands
``("sub", a, *b)``  a − Σ b
``("mul", a, b)``   a × b
``("div", a, b)``   a ÷ b; ``None`` when b is 0 or ``None``
``("min", a, b)``   the smaller operand
``("clamp0", a)``   max(a, 0)
``("const", "n")``  a decimal constant (string, so it stays exact)
``("param", name)`` a shop rule with a registry default (:data:`PARAMS`)
``("date_offset", a)``  ``as_of`` + ⌊a⌋ days (a date, for ``runs_out_on``)
``("helper", name)``    not a formula: a named pure helper in :mod:`.compute` computes it
==============  ==================================================================

Every operand that is ``None`` makes the result ``None`` (missing is not zero, rule 3).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import ROUND_CEILING, Decimal
from enum import StrEnum
from types import MappingProxyType
from typing import Any

from juli_backend.services.metrics.copy_vi import COPY_VI

DERIVATION_VERSION = "2026-12-23.1"

#: an expression: a bare id, or ``(operator, *operands)``
Expr = str | tuple[Any, ...]

OPERATORS = frozenset(
    {"sum", "sub", "mul", "div", "min", "clamp0", "const", "param", "date_offset", "helper"}
)
#: operators that keep a formula a sum of summable parts
LINEAR_OPERATORS = frozenset({"sum", "sub"})


class Unit(StrEnum):
    vnd = "vnd"
    items = "count"
    ratio = "ratio"
    pct_points = "pct_points"
    days = "days"
    x = "x"
    date = "date"
    status = "status"


class Rounding(StrEnum):
    """Rules of ``services/shopee_profit/money.py``: đồng half up, % 0.1, x 0.1."""

    dong = "dong"
    whole = "whole"
    units_ceil = "units_ceil"
    one_decimal = "one_decimal"
    pct_0_1 = "pct_0_1"
    x_0_1 = "x_0_1"
    ratio_0_001 = "ratio_0_001"
    days_floor = "days_floor"
    none = "none"


class Window(StrEnum):
    #: the last complete day of the platform's shop totals, and the days before it
    anchor_day = "anchor_day"
    #: the same length before the window
    previous = "previous"
    #: the calendar month ("vs tháng trước")
    month = "month"


class Comparison(StrEnum):
    """What every KPI is compared with (§5 Comparisons); not metrics."""

    prev = "prev"
    month_prev = "month_prev"
    target = "target"


class Level(StrEnum):
    shop = "shop"
    product = "product"
    sku = "sku"
    channel = "channel"
    kol = "kol"
    business = "business"


class Basis(StrEnum):
    platform = "platform"
    juli = "juli"
    estimated = "estimated"


class NoneRule(StrEnum):
    #: any missing operand makes the metric ``None``
    propagate = "propagate"
    #: as ``propagate``, and the value carries its cost coverage; ``partial`` below 100 %
    coverage = "coverage"


class OrderBasis(StrEnum):
    #: has a payment time (contract 14)
    confirmed = "confirmed"
    #: Shopee's placed-order basis (ads reports)
    placed = "placed"
    #: confirmed lines whose cost is known (``known_cost_profit``)
    known_cost = "known_cost"
    none = "none"


class Platform(StrEnum):
    shopee = "shopee"
    tiktok = "tiktok"


#: The platform's name as a screen says it (one place; page builders still write "Shopee")
PLATFORM_NAMES: Mapping[Platform, str] = MappingProxyType(
    {Platform.shopee: "Shopee", Platform.tiktok: "TikTok Shop"}
)


@dataclass(frozen=True)
class SourceSpec:
    """Where a platform's number comes from: the dataset, its order basis and its field."""

    dataset: str
    order_basis: OrderBasis
    field: str | None = None
    note: str = ""
    #: platforms that have this source at all; an unavailable source is "—" (``None``), never 0
    available_on: frozenset[Platform] = frozenset(Platform)


@dataclass(frozen=True)
class MetricDef:
    id: str
    label_vi: str
    unit: Unit
    rounding: Rounding
    formula: Expr
    components: tuple[str, ...]
    summable: bool
    window: Window
    levels: tuple[Level, ...]
    sources: Mapping[Platform, SourceSpec]
    basis: Basis
    none_rule: NoneRule = NoneRule.propagate
    #: the metric whose value is this metric's ``coverage`` (cost-dependent metrics)
    coverage: str | None = None
    note: str = ""
    # -- Vietnamese copy (D580): filled from ``copy_vi.COPY_VI`` when METRICS is built --------
    #: the short chip / column label
    short_vi: str = ""
    #: words a seller or Chat uses for the metric
    aliases_vi: tuple[str, ...] = ()
    #: the formula in plain Vietnamese
    formula_text: str = ""


# -- fee constants (owner #310/#312: no fee, rate or learning rule outside this file) --------
#: phi xu ly giao dich, non-Mall from 01/05/2026: share of the order base + shipping
FEE_TRANSACTION_RATE = Decimal("0.06")
#: phi ha tang per order (orders created from 01/07/2025), in dong
FEE_INFRASTRUCTURE_VND = Decimal(3000)
#: phi co dinh rate when neither a category nor a name hint is known (median of the seed)
FEE_DEFAULT_FIXED_RATE = Decimal("0.105")
#: the code-level seed: client shop B's categories from the 23/05/2026 non-Mall table (VAT incl.)
FEE_SEED_EFFECTIVE_FROM = date(2026, 5, 23)
FEE_SEED_VERSION = "shopee-non-mall-2026-05-23"
_HOME = "Nhà cửa & Đời sống"
_KITCHEN = (_HOME, "Dụng cụ nhà bếp")
_CARE = (_HOME, "Dụng cụ chăm sóc nhà cửa")
#: (category path L1 > L2 > L3 as Seller Centre prints it, phi co dinh rate)
FEE_SEED_CATEGORY_RATES: tuple[tuple[tuple[str, ...], Decimal], ...] = (
    ((*_KITCHEN, "Tạp dề & găng tay nấu nướng"), Decimal("0.15")),
    ((*_CARE, "Túi nilon & túi rác"), Decimal("0.10")),
    ((*_CARE, "Phụ kiện giặt là"), Decimal("0.105")),
    ((*_CARE, "Chất tẩy rửa"), Decimal("0.105")),
    ((*_CARE, "Miếng bọt biển, miếng chà vệ sinh"), Decimal("0.10")),
    ((*_KITCHEN, "Giấy bạc / Màng bọc thực phẩm"), Decimal("0.16")),
)
#: (accent-stripped lower-case name words, index into FEE_SEED_CATEGORY_RATES); first hit wins
FEE_NAME_HINTS: tuple[tuple[tuple[str, ...], int], ...] = (
    (("gang tay",), 0),
    (("tui rac", "tui bio", "tu huy sinh hoc"), 1),
    (("vien giat", "hae"), 2),
    (("nuoc rua chen", "nuoc tay", "tay dau mo", "nuoc lau"), 3),
    (("xo muop", "mieng cha", "bot bien"), 4),
    (("mang nhom", "giay bac", "mang boc"), 5),
)
#: learned fee lines (phi dich vu, PiShip, per-item phi co dinh): the newest this many days
FEE_LEARN_DAYS = 90
#: fewest settled orders a shop-level line (phi dich vu, PiShip) is learned from
FEE_LEARN_MIN_ROWS = 5
#: share of those orders that must carry the line for the shop to count as enrolled
FEE_ENROLLED_SHARE = Decimal("0.5")
#: fewest settled single-item orders an item's phi co dinh rate is learned from; fewer = not
#: learned (the seed / name hint / default applies)
FEE_ITEM_MIN_ORDERS = 10
#: an order's weight in the item rate halves every this many days (rates change: newest rows win)
FEE_ITEM_HALF_LIFE_DAYS = 7
#: a learned item rate is rounded to this step (Shopee publishes rates in half points)
FEE_ITEM_RATE_STEP = Decimal("0.005")

#: Ưu đãi of a Connector line (owner #316): the list price comes from the catalogue snapshot as of
#: the order; a snapshot captured more than this many days before the order gives none (unknown,
#: never a 0 discount)
OFFER_PRICE_STALE_DAYS = 3

#: cost of goods assumed when a SKU has no imported cost: this share of the list price
COGS_FALLBACK_SHARE = Decimal(1) / Decimal(3)

#: shop rules a formula may read, with the registry default (owner decision 3)
PARAMS: Mapping[str, Decimal] = MappingProxyType(
    {"lead_time_days": Decimal(7), "cover_days": Decimal(14)}
)


def refs(expr: Expr) -> Iterator[str]:
    """The ids an expression reads directly (components or metrics), in order."""
    if isinstance(expr, str):
        yield expr
        return
    op, *args = expr
    if op in ("const", "param", "helper"):
        return
    for arg in args:
        yield from refs(arg)


def ops(expr: Expr) -> Iterator[str]:
    """Every operator an expression uses."""
    if isinstance(expr, str):
        return
    op, *args = expr
    yield op
    if op in ("const", "param", "helper"):
        return
    for arg in args:
        yield from ops(arg)


# -- formula constructors (they only build tuples) -------------------------------------------


def s(*e: Expr) -> Expr:
    return ("sum", *e)


def sub(a: Expr, *b: Expr) -> Expr:
    return ("sub", a, *b)


def mul(a: Expr, b: Expr) -> Expr:
    return ("mul", a, b)


def div(a: Expr, b: Expr) -> Expr:
    return ("div", a, b)


def lo(a: Expr, b: Expr) -> Expr:
    return ("min", a, b)


def clamp0(a: Expr) -> Expr:
    return ("clamp0", a)


def const(n: str) -> Expr:
    return ("const", n)


def param(name: str) -> Expr:
    return ("param", name)


# -- sources ---------------------------------------------------------------------------------

_SC = OrderBasis.confirmed

#: Q276 (S1, 2026-12-26; v10 Q16 still open): the ONE named input the channel Quảng cáo figure reads
#: on every surface (tiles, funnel, table, export, Chat): the ads report, placed basis. The
#: owner's answer to Q16 changes these two names only.
CHANNEL_ADS_GMV = "ads_gmv_platform"
CHANNEL_ADS_ORDERS = "ads_orders_platform"
DERIVED = SourceSpec("derived", OrderBasis.none, None, "computed from its components")


def _src(dataset: str, basis: OrderBasis, fld: str | None = None, note: str = "") -> SourceSpec:
    return SourceSpec(dataset, basis, fld, note)


def _derived(basis: OrderBasis) -> SourceSpec:
    """ETL-G1 gap 6 (Q217): a derived metric that declares the order basis of the đơn it counts
    (the source line stays "derived", so no screen source label moves)."""
    return replace(DERIVED, order_basis=basis)


#: B3 slice B: the per-campaign-day source of ``ads_spend`` / ``ads_spend_product``: the campaigns'
#: spend reconciled to the day's ONE total (``ads_days.resolve_ad_days``), the remainder under
#: ``campaign_ad_days.UNATTRIBUTED``. Not part of the generated contract.
AD_SPEND_CAMPAIGN_SOURCE = MappingProxyType(
    {
        "ads_spend": "shopee_analytics.campaign_ad_days.reconcile (via measure.load_campaign_days)",
        "ads_spend_product": "shopee_analytics.loaders.load_product_ads_input (day_factors)",
    }
)

_SHOPEE_ONLY = frozenset({Platform.shopee})
_BOTH = frozenset(Platform)

#: Traffic sources (the funnel splits of ``views`` / ``clicks`` / ``ads_*``). TikTok (W3 decision
#: #7, A-34): Thẻ sản phẩm, Video, LIVE (Organic) and Tiếp thị liên kết (TTLK) are the shop total;
#: Tab cửa hàng (``trang_shop``) is its own row, excluded from every sum (:func:`counts_in_total`),
#: with no orders / CTOR / AOV (:data:`SOURCE_METRIC_GAPS`). Quảng cáo is "—" until the Business
#: API scope exists (:data:`SOURCE_REASONS`). W3.1: ``chenh_lech_nguon`` is on TikTok too: the
#: day's total of a day without stored A-34 blocks, which has no source breakdown.
TRAFFIC_SOURCES: Mapping[str, SourceSpec] = MappingProxyType(
    {
        "the_san_pham_khac": SourceSpec(
            "traffic_overview", OrderBasis.none, "views", "product card", _BOTH
        ),
        "trang_shop": SourceSpec("traffic_overview", OrderBasis.none, "views", "shop page", _BOTH),
        "live": SourceSpec("traffic_overview", OrderBasis.none, "views", "LIVE", _BOTH),
        "video": SourceSpec("traffic_overview", OrderBasis.none, "views", "video", _BOTH),
        "lien_ket": SourceSpec("traffic_overview", OrderBasis.none, "views", "affiliate", _BOTH),
        "ads": SourceSpec("traffic_overview", OrderBasis.none, "ads_views", "ads", _SHOPEE_ONLY),
        "chenh_lech_nguon": SourceSpec(
            "traffic_overview", OrderBasis.none, "views", "source residual", _BOTH
        ),
    }
)

#: Reason codes of a "—" (a ``None`` value, never 0); the screens map a code to its words.
REASON_ADS_SCOPE_MISSING = "ads_scope_missing"
REASON_SOURCE_NOT_ON_PLATFORM = "source_not_on_platform"
#: W3.1 (decision #28 Q2): a source of a TikTok window whose days have no stored A-34 blocks
REASON_SOURCE_BREAKDOWN_MISSING = "source_breakdown_missing"
REASON_TAB_REPORTS_NO_ORDERS = "tab_reports_no_orders"

#: (platform, source) -> why the whole source is "—" there
SOURCE_REASONS: Mapping[tuple[Platform, str], str] = MappingProxyType(
    {
        (Platform.tiktok, "ads"): REASON_ADS_SCOPE_MISSING,
    }
)

#: (platform, source) -> metric ids that are "—" inside an available source, with the reason
SOURCE_METRIC_GAPS: Mapping[tuple[Platform, str], tuple[frozenset[str], str]] = MappingProxyType(
    {
        (Platform.tiktok, "trang_shop"): (
            frozenset({"orders", "ctor", "aov"}),
            REASON_TAB_REPORTS_NO_ORDERS,
        )
    }
)

#: (platform, source) -> the source is shown but never added into the shop total
SOURCES_OUTSIDE_TOTAL: frozenset[tuple[Platform, str]] = frozenset(
    {(Platform.tiktok, "trang_shop")}
)


def source_available(platform: Platform, source: str) -> bool:
    """Is ``source`` a traffic split on ``platform``? An unknown source raises ``KeyError``."""
    return platform in TRAFFIC_SOURCES[source].available_on


def counts_in_total(platform: Platform, source: str) -> bool:
    """Is ``source`` added into ``platform``'s shop total? Tab cửa hàng on TikTok is not."""
    return source_available(platform, source) and (platform, source) not in SOURCES_OUTSIDE_TOTAL


def source_reason(platform: Platform, source: str) -> str | None:
    """The reason code when the whole source is "—" on ``platform``, else ``None``."""
    if source_available(platform, source):
        return None
    return SOURCE_REASONS.get((platform, source), REASON_SOURCE_NOT_ON_PLATFORM)


def metric_reason(platform: Platform, source: str, metric_id: str) -> str | None:
    """The reason code when ``metric_id`` is "—" for ``source`` on ``platform``, else ``None``
    (the value is then whatever the data says, possibly missing for a data reason)."""
    whole = source_reason(platform, source)
    if whole is not None:
        return whole
    gap = SOURCE_METRIC_GAPS.get((platform, source))
    return gap[1] if gap is not None and metric_id in gap[0] else None


SHOP_LEVELS = (Level.shop, Level.product, Level.sku)
SHOP_PRODUCT = (Level.shop, Level.product)
CHANNEL = (Level.channel,)


@dataclass
class _Builder:
    defs: dict[str, MetricDef] = field(default_factory=dict)

    def add(
        self,
        id: str,
        label_vi: str,
        unit: Unit,
        rounding: Rounding,
        formula: Expr,
        *,
        summable: bool,
        levels: tuple[Level, ...] = SHOP_LEVELS,
        shopee: SourceSpec = DERIVED,
        basis: Basis = Basis.juli,
        known: bool = False,
        note: str = "",
    ) -> None:
        """``known``: a cost-dependent metric (on known-cost orders, carries coverage)."""
        if id in self.defs:
            raise ValueError(f"duplicate metric id {id}")
        self.defs[id] = MetricDef(
            id=id,
            label_vi=label_vi,
            unit=unit,
            rounding=rounding,
            formula=formula,
            components=tuple(dict.fromkeys(refs(formula))),
            summable=summable,
            window=Window.anchor_day,
            levels=levels,
            sources=MappingProxyType({Platform.shopee: shopee}),
            basis=basis,
            none_rule=NoneRule.coverage if known else NoneRule.propagate,
            coverage="cost_coverage" if known else None,
            note=note,
        )


def _build() -> dict[str, MetricDef]:
    b = _Builder()
    V, C, PP, X, R = Unit.vnd, Unit.items, Unit.pct_points, Unit.x, Unit.ratio
    D, P1, X1 = Rounding.dong, Rounding.pct_0_1, Rounding.x_0_1

    # Volume (platform-reported headline, T8)
    b.add(
        "gmv",
        "GMV",
        V,
        D,
        "gmv",
        summable=True,
        basis=Basis.platform,
        shopee=_src("shop_overview", _SC, "gmv", "Seller Centre shop totals"),
    )
    b.add(
        "orders",
        "Đơn hàng",
        C,
        Rounding.whole,
        "orders",
        summable=True,
        basis=Basis.platform,
        shopee=_src("shop_overview", _SC, "orders"),
    )
    b.add(
        "units",
        "Sản phẩm bán",
        C,
        Rounding.whole,
        "units",
        summable=True,
        basis=Basis.platform,
        shopee=_src("shop_overview", _SC, "units"),
    )
    b.add(
        "aov",
        "AOV",
        V,
        D,
        div("gmv", "orders"),
        summable=False,
        basis=Basis.platform,
        shopee=_derived(_SC),
    )
    b.add(
        "net_revenue",
        "Doanh thu thực",
        V,
        D,
        "net_revenue",
        summable=True,
        shopee=_src("order_lines", _SC, "buyer_paid", "deal×qty − seller voucher − combo − VAT"),
    )

    # Order outcomes of the shop total (batch-1204 T2, owner #314 / #316): contract-10 OrderStatus
    # meanings. ONE cancelled formula: Shopee's own day totals (shop_overview extra
    # cancelled_sales / cancelled_orders); no total = unknown, never a line guess
    # (components.resolve_cancelled). in_transit = confirmed, not delivered, inside đơn and GMV,
    # no fee, no profit; the refund statuses are not sales.
    totals_note = "Shopee day totals only; no total = unknown (a dash), never a line-based guess"
    b.add(
        "cancelled_gmv",
        "Đơn hủy",
        V,
        D,
        "cancelled_gmv",
        summable=True,
        levels=(Level.shop,),
        basis=Basis.platform,
        shopee=_src("shop_overview", _SC, "extra.cancelled_sales", totals_note),
    )
    b.add(
        "cancelled_orders",
        "Số đơn hủy",
        C,
        Rounding.whole,
        "cancelled_orders",
        summable=True,
        levels=(Level.shop,),
        basis=Basis.platform,
        shopee=_src("shop_overview", _SC, "extra.cancelled_orders", totals_note),
    )
    b.add(
        "refund_gmv",
        "Đơn hoàn tiền / trả hàng",
        V,
        D,
        "returned_gmv",
        summable=True,
        levels=(Level.shop,),
        basis=Basis.platform,
        shopee=_src("shop_overview", _SC, "extra.returned_sales", "dash until the totals arrive"),
    )
    b.add(
        "refund_orders",
        "Số đơn hoàn tiền / trả hàng",
        C,
        Rounding.whole,
        "returned_orders",
        summable=True,
        levels=(Level.shop,),
        basis=Basis.platform,
        shopee=_src("shop_overview", _SC, "extra.returned_orders", "dash until the totals arrive"),
    )
    b.add(
        "in_transit_gmv",
        "Đơn đang giao",
        V,
        D,
        "in_transit_gmv",
        summable=True,
        levels=(Level.shop,),
        shopee=_src(
            "order_lines", _SC, "in_transit_gmv", "confirmed, not delivered: no outcome yet"
        ),
    )
    b.add(
        "in_transit_orders",
        "Số đơn đang giao",
        C,
        Rounding.whole,
        "in_transit_orders",
        summable=True,
        levels=(Level.shop,),
        shopee=_src("order_lines", _SC, "in_transit_orders"),
    )
    b.add(
        "unknown_status_gmv",
        "Đơn chưa rõ trạng thái",
        V,
        D,
        "unknown_status_gmv",
        summable=True,
        levels=(Level.shop,),
        shopee=_src(
            "order_lines", _SC, "unknown_status_gmv", "status no rule maps: in GMV, no outcome"
        ),
    )
    b.add(
        "delivered_revenue",
        "Doanh thu đơn thành công",
        V,
        D,
        sub("gmv", "cancelled_gmv", "in_transit_gmv", "refund_gmv", "unknown_status_gmv"),
        summable=True,
        levels=(Level.shop,),
        note="GMV - cancelled - in transit - refunds - unknown status (the delivered orders' "
        "share of the shop GMV; an unknown-status order is never counted delivered)",
    )
    b.add(
        "payout",
        "Thực nhận từ Shopee",
        V,
        D,
        "payout",
        summable=True,
        levels=(Level.shop,),
        basis=Basis.platform,
        shopee=_src("order_income", _SC, "payout", "orders with an income row"),
    )

    # Profit ladder (decision #44): Doanh thu thực -> Lợi nhuận gộp -> Lợi nhuận đóng góp (the card
    # basis, before ads and affiliate) -> Lợi nhuận ròng; three margins, all ÷ doanh thu thực
    b.add(
        "cost_coverage",
        "Độ phủ giá vốn",
        R,
        Rounding.ratio_0_001,
        div("cogs_known_gmv", "line_gmv"),
        summable=False,
        shopee=_src("order_lines", _SC, "cogs_coverage", "known-cost GMV ÷ line GMV"),
    )
    b.add(
        "gross_profit",
        "Lợi nhuận gộp",
        V,
        D,
        sub("net_revenue_known", "cogs", "packaging"),
        summable=True,
        known=True,
    )
    b.add(
        "contribution",
        "Lợi nhuận đóng góp",
        V,
        D,
        sub("gross_profit", "fees", "shipping_net"),
        summable=True,
        known=True,
        note="before ads, affiliate and other marketing: the card basis (#42 / #44)",
    )
    b.add(
        "profit",
        "Lợi nhuận ròng",
        V,
        D,
        sub("contribution", "ads_spend", "affiliate_commission", "other_marketing"),
        summable=True,
        known=True,
        shopee=_src(
            "order_lines",
            OrderBasis.known_cost,
            "known_cost_profit",
            "shared.shop_profit_of; ads and other marketing are shop-level",
        ),
    )
    b.add(
        "margin_gross",
        "Biên gộp",
        PP,
        P1,
        div("gross_profit", "net_revenue_known"),
        summable=False,
        known=True,
    )
    b.add(
        "margin_contribution",
        "Biên đóng góp",
        PP,
        P1,
        div("contribution", "net_revenue_known"),
        summable=False,
        known=True,
    )
    b.add(
        "margin",
        "Biên lợi nhuận",
        PP,
        P1,
        div("profit", "net_revenue_known"),
        summable=False,
        known=True,
    )
    b.add(
        "margin_sale",
        "Biên ở giá bán",
        PP,
        P1,
        div(
            sub("sale_revenue_after_vat", "sale_fees", "sale_cogs", "sale_packaging"),
            "sale_revenue_after_vat",
        ),
        summable=False,
        levels=(Level.product, Level.sku),
        shopee=_src("catalog", OrderBasis.none, "price_margin", "one unit at the selling price"),
    )
    b.add(
        "contribution_rate",
        "Tỷ lệ đóng góp",
        PP,
        P1,
        div("contribution", "net_revenue_known"),
        summable=False,
        note="margin_contribution as a fraction: the rate channel profit uses (§6)",
    )

    # Costs (ask 2)
    cost_parts = {
        "cost_cogs": ("Giá vốn", "cogs", _src("order_lines", OrderBasis.known_cost, "cogs")),
        "cost_packaging": (
            "Đóng gói",
            "packaging",
            _src(
                "shop_rules",
                OrderBasis.known_cost,
                "packaging",
                "no rule = 0, flagged 'chưa nhập chi phí đóng gói'",
            ),
        ),
        "cost_fees": (
            "Phí sàn",
            "fees",
            _src("order_income", _SC, "fees", "actual fee wins, else fee_table formula"),
        ),
        "cost_shipping": ("Vận chuyển", "shipping_net", _src("order_income", _SC, "shipping_net")),
        "cost_ads": (
            "Quảng cáo",
            "ads_spend",
            _src("ads_report", OrderBasis.none, "expense", "one resolver: ads days"),
        ),
        "cost_affiliate": (
            "Hoa hồng tiếp thị liên kết",
            "affiliate_commission",
            _src(
                "order_income",
                _SC,
                "affiliate_commission",
                "D695 rule 1: what the platform deducted in settlement, every line of the orders "
                "in the profit basis (delivered / settled, every cost known), flagged affiliate "
                "or not (rule 7): one sum, ladder.affiliate_cost",
            ),
        ),
        "cost_offer_promo": (
            "Khuyến mãi",
            "offer_promo",
            _src(
                "order_lines",
                _SC,
                "promo",
                "non-cancelled confirmed lines; a Connector line's list price = the catalogue "
                "snapshot as of the order (shopee_profit.as_of_list_price), else unknown",
            ),
        ),
        "cost_offer_voucher": (
            "Voucher",
            "offer_voucher",
            _src("order_lines", _SC, "seller_voucher"),
        ),
        "cost_offer_combo": ("Combo", "offer_combo", _src("order_lines", _SC, "combo")),
        "cost_other": (
            "Chi phí marketing khác",
            "other_marketing",
            _src("shop_rules", OrderBasis.none, "other_marketing_costs"),
        ),
    }
    for cid, (label, comp, src) in cost_parts.items():
        b.add(cid, label, V, D, comp, summable=True, shopee=src)
    b.add(
        "cost_ads_product",
        "Chi phí quảng cáo của sản phẩm",
        V,
        D,
        "ads_spend_product",
        summable=True,
        levels=(Level.product,),
        shopee=_src(
            "ads_report_by_product",
            OrderBasis.none,
            "expense",
            "campaign spend per day x the product's share in the ads report by product "
            "(shopee_analytics.product_ads); no basis = None, never 0",
        ),
    )
    b.add(
        "cost_ads_campaign",
        "Chi phí quảng cáo của chiến dịch",
        V,
        D,
        "ads_spend",
        summable=True,
        shopee=_src(
            "ads_campaign_daily",
            OrderBasis.none,
            "expense",
            "the campaign's stored day rows, scaled per ad class to the day's ONE dashboard "
            "total (campaign_ad_days.reconcile), the remainder on UNATTRIBUTED: the campaigns "
            "of a day sum to cost_ads; an unstated cost is unknown, never 0",
        ),
    )
    b.add(
        "cost_offers",
        "Ưu đãi",
        V,
        D,
        s("cost_offer_promo", "cost_offer_voucher", "cost_offer_combo"),
        summable=True,
    )
    b.add(
        "cost_marketing",
        "Chi phí marketing",
        V,
        D,
        s("cost_ads", "cost_affiliate", "cost_offers"),
        summable=True,
    )
    b.add(
        "cost_total",
        "Tổng chi phí",
        V,
        D,
        s(
            "cost_cogs",
            "cost_packaging",
            "cost_fees",
            "cost_shipping",
            "cost_ads",
            "cost_affiliate",
            "cost_other",
        ),
        summable=True,
        note="ETL-G1 gap 1 (Q233 (1)): no Ưu đãi -- doanh thu thực is already after the offers, "
        "so adding them again counted them twice; Ưu đãi stays a display-only line and a part of "
        "cost_marketing (decision #44)",
    )
    for cid in (
        "cost_cogs",
        "cost_packaging",
        "cost_fees",
        "cost_shipping",
        "cost_ads",
        "cost_affiliate",
        "cost_offers",
        "cost_other",
        "cost_total",
        "cost_marketing",
    ):
        label = b.defs[cid].label_vi
        b.add(
            f"{cid}_pct",
            f"{label} (% doanh thu thực)",
            PP,
            P1,
            div(cid, "net_revenue"),
            summable=False,
        )

    # Returns on cost
    b.add(
        "roi",
        "ROI",
        X,
        X1,
        div("profit", "cost_total"),
        summable=False,
        levels=(Level.shop, Level.product, Level.channel),
        known=True,
    )
    b.add(
        "roas",
        "ROAS",
        X,
        X1,
        div("ads_gmv_platform", "cost_ads"),
        summable=False,
        basis=Basis.platform,
        shopee=_src("ads_report", OrderBasis.placed, "gmv", "broad, placed — labelled"),
    )
    # Placed ad GMV and the channel overlap (batch-1204 T8-8, for T5): the ads report's GMV on the
    # placed basis, and by how much ads + affiliate exceed the shop total, per day, never negative
    b.add(
        "placed_ad_gmv",
        "GMV Quảng cáo (đặt hàng)",
        V,
        D,
        "ads_gmv_platform",
        summable=True,
        basis=Basis.platform,
        shopee=_src("ads_report", OrderBasis.placed, "gmv", "broad, placed"),
    )
    b.add(
        "channel_overlap_gmv",
        "GMV trùng giữa các kênh",
        V,
        D,
        clamp0(sub(s(CHANNEL_ADS_GMV, "affiliate_gmv"), "gmv")),
        summable=False,
        levels=(Level.shop,),
        basis=Basis.estimated,
        note="max(0, ads + affiliate - shop GMV) per day; a window adds the days",
    )
    # Q275 (S1, 2026-12-26): the orders the ads report and the flagged affiliate lines both count,
    # the GMV line's rule on đơn; both platforms
    b.add(
        "channel_overlap_orders",
        "Đơn trùng giữa các kênh",
        C,
        Rounding.whole,
        clamp0(sub(CHANNEL_ADS_ORDERS, "ads_orders_capped")),
        summable=False,
        levels=(Level.shop,),
        basis=Basis.estimated,
        note="ads orders - the ads orders the channel rule kept; per day that is max(0, ads "
        "orders + affiliate orders - shop orders), and the form is linear, so a window "
        "evaluates on its sums",
    )
    b.add(
        "roas_direct",
        "ROAS trực tiếp",
        X,
        X1,
        div("ads_gmv_direct", "cost_ads"),
        summable=False,
        basis=Basis.platform,
        shopee=_src("ads_report", OrderBasis.placed, "direct_gmv"),
    )
    b.add(
        "roas_break_even",
        "ROAS hoà vốn",
        X,
        X1,
        div("net_revenue_known", "contribution"),
        summable=False,
        known=True,
        shopee=_derived(OrderBasis.known_cost),
    )
    b.add(
        "roi_kol",
        "ROI KOL",
        X,
        X1,
        div(sub("kol_net", "samples_cost"), s("kol_commission", "samples_cost")),
        summable=False,
        levels=(Level.kol,),
    )
    b.add(
        "card_return",
        "ΔGMV / chi phí",
        X,
        X1,
        div("card_delta_gmv", "card_cost"),
        summable=False,
        levels=SHOP_PRODUCT,
        basis=Basis.estimated,
        shopee=_src("measurement", OrderBasis.confirmed, "delta_gmv", "a card's ΔGMV"),
    )

    # Funnel
    b.add(
        "views",
        "Lượt xem",
        C,
        Rounding.whole,
        "views",
        summable=True,
        basis=Basis.platform,
        shopee=_src("traffic_overview", OrderBasis.none, "views", "per source"),
    )
    b.add(
        "clicks",
        "Lượt nhấp",
        C,
        Rounding.whole,
        "clicks",
        summable=True,
        basis=Basis.platform,
        shopee=_src("traffic_overview", OrderBasis.none, "product_clicks", "per source"),
    )
    b.add("ctr", "CTR", PP, P1, div("clicks", "views"), summable=False, basis=Basis.platform)
    b.add(
        "ctor",
        "CTOR",
        PP,
        P1,
        div("orders", "clicks"),
        summable=False,
        basis=Basis.platform,
        shopee=_derived(_SC),
    )
    # Diagnosis ratios (batch 7 C4, owner D368): shop_diagnosis reads these, never divides
    b.add(
        "add_to_cart_rate",
        "Tỷ lệ thêm vào giỏ",
        PP,
        P1,
        div("add_to_cart", "clicks"),
        summable=False,
        basis=Basis.platform,
    )
    b.add(
        "orders_per_add_to_cart",
        "Đơn trên lượt thêm vào giỏ",
        PP,
        P1,
        div("orders", "add_to_cart"),
        summable=False,
        basis=Basis.platform,
        shopee=_derived(_SC),
    )
    b.add(
        "items_per_order",
        "Số món trên đơn",
        X,
        X1,
        div("units", "orders"),
        summable=False,
        basis=Basis.platform,
        shopee=_derived(_SC),
    )
    b.add(
        "refund_share",
        "Tỷ lệ hoàn tiền",
        PP,
        P1,
        div("refund_gmv", "gmv"),
        summable=False,
        basis=Basis.platform,
    )
    b.add(
        "ctr_ads",
        "CTR quảng cáo",
        PP,
        P1,
        div("ads_clicks", "ads_views"),
        summable=False,
        basis=Basis.platform,
        note="days with both counts (#2294)",
    )
    b.add(
        "ctor_ads",
        "CTOR quảng cáo",
        PP,
        P1,
        div("ads_orders", "ads_clicks"),
        summable=False,
        basis=Basis.platform,
        shopee=_derived(_SC),
        note="days with both counts (#2294)",
    )

    # Channels (§6): affiliate first, ads capped at gmv − affiliate, organic the rest
    b.add(
        "channel_gmv_affiliate",
        "GMV Tiếp thị liên kết",
        V,
        D,
        lo("affiliate_gmv", "gmv"),
        summable=False,
        levels=CHANNEL,
        basis=Basis.estimated,
        note="a partition of the window, so not summed over days",
    )
    b.add(
        "channel_gmv_ads",
        "GMV Quảng cáo",
        V,
        D,
        lo("ads_gmv_confirmed", clamp0(sub("gmv", "channel_gmv_affiliate"))),
        summable=False,
        levels=CHANNEL,
        basis=Basis.estimated,
    )
    b.add(
        "channel_gmv_organic",
        "GMV Organic",
        V,
        D,
        clamp0(sub("gmv", "channel_gmv_affiliate", "channel_gmv_ads")),
        summable=False,
        levels=CHANNEL,
        basis=Basis.estimated,
    )
    own_cost = {"organic": const("0"), "ads": "ads_spend", "affiliate": "affiliate_commission"}
    label_of = {"organic": "Organic", "ads": "Quảng cáo", "affiliate": "Tiếp thị liên kết"}
    for ch in ("organic", "ads", "affiliate"):
        gmv_id = f"channel_gmv_{ch}"
        b.add(
            f"channel_share_{ch}",
            f"Tỷ trọng {label_of[ch]}",
            PP,
            P1,
            div(gmv_id, "gmv"),
            summable=False,
            levels=CHANNEL,
            basis=Basis.estimated,
        )
        b.add(
            f"channel_net_revenue_{ch}",
            f"Doanh thu thực {label_of[ch]}",
            V,
            D,
            mul("net_revenue_known", div(gmv_id, "gmv")),
            summable=False,
            levels=CHANNEL,
            basis=Basis.estimated,
        )
        net = f"channel_net_revenue_{ch}"
        profit_expr = mul(net, "contribution_rate")
        if ch != "organic":
            profit_expr = sub(profit_expr, own_cost[ch])
        b.add(
            f"channel_profit_{ch}",
            f"Lợi nhuận {label_of[ch]}",
            V,
            D,
            profit_expr,
            summable=False,
            levels=CHANNEL,
            basis=Basis.estimated,
        )
        # ETL-G1 gap 21 (Q219, D609): the channel's profit before one discount type (the
        # dimension, ``metrics.discounts``): + that discount's amount x the channel's GMV share
        b.add(
            f"channel_profit_before_discount_{ch}",
            f"Lợi nhuận {label_of[ch]} trước ưu đãi",
            V,
            D,
            s(f"channel_profit_{ch}", mul("discount_amount", div(gmv_id, "gmv"))),
            summable=False,
            levels=CHANNEL,
            basis=Basis.estimated,
            note="discount type = a dimension (metrics.discounts.DISCOUNT_TYPES); the after "
            "figure is channel_profit_<ch>; an unknown amount is None, never 0",
        )
        b.add(
            f"channel_cost_pct_{ch}",
            f"Chi phí {label_of[ch]} (%)",
            PP,
            P1,
            div(own_cost[ch], net),
            summable=False,
            levels=CHANNEL,
            basis=Basis.estimated,
        )

    # Stock (the stock-alert forecast is the only forecast)
    stock_src = _src("stock_history", OrderBasis.none, "stock")
    b.add(
        "units_per_day",
        "Bán / ngày",
        C,
        Rounding.one_decimal,
        div("units", "window_days"),
        summable=False,
        levels=(Level.product, Level.sku),
    )
    b.add(
        "days_left",
        "Còn bán được (ngày)",
        Unit.days,
        Rounding.days_floor,
        div("stock_units", "units_per_day"),
        summable=False,
        levels=(Level.product, Level.sku),
        basis=Basis.estimated,
        shopee=stock_src,
    )
    b.add(
        "runs_out_on",
        "Hết hàng khoảng",
        Unit.date,
        Rounding.none,
        ("date_offset", "days_left"),
        summable=False,
        levels=(Level.product, Level.sku),
        basis=Basis.estimated,
    )
    b.add(
        "restock_units",
        "Cần nhập thêm",
        C,
        Rounding.units_ceil,
        clamp0(
            sub(
                mul("units_per_day", s(param("lead_time_days"), param("cover_days"))), "stock_units"
            )
        ),
        summable=False,
        levels=(Level.product, Level.sku),
        basis=Basis.estimated,
        shopee=stock_src,
    )

    # KOL
    kol_src = _src("affiliate_lines", _SC, None, "KOL conversion report join")
    b.add("kol_gmv", "GMV KOL", V, D, "kol_gmv", summable=True, levels=(Level.kol,), shopee=kol_src)
    b.add(
        "kol_share",
        "Tỷ trọng KOL",
        PP,
        P1,
        div("kol_gmv", "gmv"),
        summable=False,
        levels=(Level.kol,),
        note="of the shop GMV (ask 8)",
    )
    b.add(
        "kol_commission",
        "Hoa hồng KOL",
        V,
        D,
        "kol_commission",
        summable=True,
        levels=(Level.kol,),
        shopee=kol_src,
    )
    b.add(
        "kol_net",
        "Lợi nhuận ròng KOL",
        V,
        D,
        "kol_net",
        summable=True,
        levels=(Level.kol,),
        shopee=kol_src,
    )
    b.add(
        "kol_status",
        "Hiệu quả KOL",
        Unit.status,
        Rounding.none,
        ("helper", "kol_status"),
        summable=False,
        levels=(Level.kol,),
        note="90 % interval of roi_kol from order-level profits: compute.kol_status",
    )

    # Promotions per programme and Flash Sale per slot (batch 8 A7, Connector 0.3.40): Seller
    # Centre's own figures, one row per programme (``promotion_programme_daily``, keyed by Shopee's
    # raw promotion type id, no label for an unconfirmed type) / per slot
    # (``flash_sale_slot_daily``, placed orders, the slot's start day)
    promo_src = _src("promotion_programme_daily", _SC, None, "performance list, per programme")
    slot_src = _src("flash_sale_slot_daily", OrderBasis.placed, None, "Flash Sale overview list")
    for prefix, label, src in (
        ("promo_programme", "chương trình", promo_src),
        ("flash_sale_slot", "khung Flash Sale", slot_src),
    ):
        for key, word, summable in (
            ("gmv", "GMV", True),
            ("orders", "Đơn hàng", True),
            ("units", "Sản phẩm bán", True),
            ("buyers", "Người mua", False),
        ):
            # batch 9 (G3): an order in two programmes is in both rows, and the performance list
            # gives no order id to dedupe by, so a programme's figures never add up at shop level
            summable = summable and prefix != "promo_programme"
            mid = f"{prefix}_{key}"
            unit, rounding = (V, D) if key == "gmv" else (C, Rounding.whole)
            b.add(
                mid,
                f"{word} {label}",
                unit,
                rounding,
                mid,
                summable=summable,
                levels=(Level.shop,),
                basis=Basis.platform,
                shopee=src,
            )
        b.add(
            f"{prefix}_gmv_per_buyer",
            f"GMV / người mua {label}",
            V,
            D,
            div(f"{prefix}_gmv", f"{prefix}_buyers"),
            summable=False,
            levels=(Level.shop,),
            basis=Basis.platform,
        )
    for key, word, fld in (
        ("impressions", "Lượt xem", "product_impression"),
        ("clicks", "Lượt click", "product_clicks"),
    ):
        b.add(
            f"flash_sale_slot_{key}",
            f"{word} khung Flash Sale",
            C,
            Rounding.whole,
            f"flash_sale_slot_{key}",
            summable=True,
            levels=(Level.shop,),
            basis=Basis.platform,
            shopee=_src("flash_sale_slot_daily", OrderBasis.placed, fld),
        )
    b.add(
        "flash_sale_slot_ctr",
        "CTR khung Flash Sale",
        PP,
        P1,
        div("flash_sale_slot_clicks", "flash_sale_slot_impressions"),
        summable=False,
        levels=(Level.shop,),
        basis=Basis.platform,
    )
    # TD-22 (batch 10): the Flash Sale product rows hold a product level (``fp``: the product's
    # total, models included) and a model level (``fm``); a sum reads ONE level per product and
    # slot (``promo_rows.flash_product_totals``). Vouchers (``voucher_daily``): the shop-funded
    # ones only, the DVHT smart voucher is ads (``promo_rows.voucher_totals``).
    fp_src = "flash_sale_product_daily"
    for key, word, fld, unit, rounding in (
        ("gmv", "GMV", "sales", V, D),
        ("orders", "Đơn hàng", "orders", C, Rounding.whole),
        ("units", "Số lượng bán", "units", C, Rounding.whole),
        ("impressions", "Lượt xem", "product_impression", C, Rounding.whole),
        ("clicks", "Lượt click", "product_clicks", C, Rounding.whole),
    ):
        mid = f"flash_sale_product_{key}"
        b.add(
            mid,
            f"{word} sản phẩm Flash Sale",
            unit,
            rounding,
            mid,
            summable=True,
            levels=SHOP_PRODUCT,
            basis=Basis.platform,
            shopee=_src(fp_src, OrderBasis.placed, fld),
        )
    b.add(
        "flash_sale_product_ctr",
        "CTR sản phẩm Flash Sale",
        PP,
        P1,
        div("flash_sale_product_clicks", "flash_sale_product_impressions"),
        summable=False,
        levels=SHOP_PRODUCT,
        basis=Basis.platform,
    )
    for key, word, fld, unit, rounding in (
        ("gmv", "GMV", "sales", V, D),
        ("orders", "Đơn hàng", "orders", C, Rounding.whole),
        ("units", "Sản phẩm bán", "units", C, Rounding.whole),
        ("claims", "Lượt lấy", "claims", C, Rounding.whole),
        ("cost", "Chi phí", "cost", V, D),
    ):
        mid = f"voucher_{key}"
        b.add(
            mid,
            f"{word} voucher",
            unit,
            rounding,
            mid,
            summable=True,
            levels=(Level.shop,),
            basis=Basis.platform,
            shopee=_src("voucher_daily", OrderBasis.placed, fld),
        )

    # D10-registry-chat-ratios-x (D432): the ratios Chat computed itself. Each is None when a part
    # is unknown or the denominator is 0 (or, for cpa and the break-even basket, not positive).
    b.add(
        "profit_per_order",
        "Lợi nhuận mỗi đơn",
        V,
        D,
        div("profit", "orders"),
        summable=False,
        known=True,
        note="order-weighted: Chat passes given profit = Σ per-order profit × đơn, orders = Σ đơn",
    )
    b.add(
        "profit_rate_order_value",
        "Tỷ lệ lợi nhuận trên giá trị đơn",
        PP,
        P1,
        div("profit_per_order", "aov"),
        summable=False,
        known=True,
    )
    b.add(
        "voucher_cost_pct",
        "Chi phí voucher (% GMV đơn dùng voucher)",
        PP,
        P1,
        div("voucher_cost", "voucher_gmv"),
        summable=False,
        levels=(Level.shop,),
        note="the caller passes voucher_gmv = the GMV of the orders the cost was measured on",
    )
    b.add(
        "voucher_cost_per_order",
        "Chi phí voucher mỗi đơn",
        V,
        D,
        div("voucher_cost", "voucher_orders"),
        summable=False,
        levels=(Level.shop,),
    )
    b.add(
        "cpa",
        "Chi phí quảng cáo mỗi đơn (CPA)",
        V,
        D,
        div("cost_ads", ("clamp0", "ads_orders")),
        summable=False,
        # ads_orders is the traffic overlay's confirmed đơn (components.py): the basis it counts
        shopee=_derived(_SC),
        note="ads_orders = the campaign's own-product orders; none (≤ 0) is None, not a ratio",
    )
    b.add(
        "break_even_added_basket",
        "Giỏ hàng tăng thêm để hoà vốn",
        V,
        D,
        div("voucher_cost_per_order", "profit_rate_order_value"),
        summable=False,
        levels=(Level.shop,),
        known=True,
        note="voucher cost per order ÷ profit rate; a rate of 0 is None, a rate < 0 has no basket "
        "that pays the voucher back (the caller shows none)",
    )
    return b.defs


#: B6-3: where TikTok supplies a metric (the Shopee sources above are Shopee's). A metric absent
#: here is not supplied by TikTok: ``source_for`` is ``None`` and the value is "—", never 0
#: (ads: ``SOURCE_REASONS``). TikTok's headline is its analytics row; a day without one falls back
#: to the order lines, flagged ``complete=False`` with the ``order_lines`` source tag, exactly like
#: a Shopee day without a shop total.
_TT_ANALYTICS = "analytics_performance_intervals"
TIKTOK_SOURCES: Mapping[str, SourceSpec] = MappingProxyType(
    {
        "gmv": SourceSpec(
            _TT_ANALYTICS, OrderBasis.none, "gmv", "shop-grain row; else order lines"
        ),
        "orders": SourceSpec(_TT_ANALYTICS, OrderBasis.none, "orders", "shop-grain row"),
        "units": SourceSpec(_TT_ANALYTICS, OrderBasis.none, "units", "shop-grain row"),
        "views": SourceSpec(_TT_ANALYTICS, OrderBasis.none, "views", "A-34 totals"),
        "clicks": SourceSpec(_TT_ANALYTICS, OrderBasis.none, "product_clicks", "A-34 totals"),
        "net_revenue": SourceSpec("order_lines", _SC, "buyer_paid", "deal×qty − seller voucher"),
        "payout": SourceSpec("order_income", _SC, "payout", "orders with a settlement"),
        "cost_coverage": SourceSpec("order_lines", _SC, "cogs_coverage"),
        "cost_cogs": SourceSpec("order_lines", OrderBasis.known_cost, "cogs"),
        "cost_packaging": SourceSpec("shop_rules", OrderBasis.known_cost, "packaging"),
        "cost_fees": SourceSpec(
            "order_income", _SC, "fees", "settlement fee wins, else the shop's learned rates"
        ),
        "cost_shipping": SourceSpec("order_income", _SC, "shipping_net"),
        "profit": SourceSpec(
            "order_lines", OrderBasis.known_cost, "known_cost_profit", "needs the ads scope"
        ),
    }
)


def _with_tiktok(defs: Mapping[str, MetricDef]) -> dict[str, MetricDef]:
    out = dict(defs)
    for metric_id, spec in TIKTOK_SOURCES.items():
        found = out[metric_id]
        out[metric_id] = replace(
            found, sources=MappingProxyType({**found.sources, Platform.tiktok: spec})
        )
    return out


def _with_copy(defs: Mapping[str, MetricDef]) -> dict[str, MetricDef]:
    """Apply the Vietnamese copy; a metric without copy, or copy without a metric, raises."""
    missing = sorted(set(defs) - set(COPY_VI))
    unknown = sorted(set(COPY_VI) - set(defs))
    if missing or unknown:
        raise ValueError(
            f"copy_vi.py out of step with METRICS: missing {missing}, unknown {unknown}"
        )
    return {
        metric_id: replace(
            found,
            short_vi=COPY_VI[metric_id].short_vi,
            aliases_vi=COPY_VI[metric_id].aliases_vi,
            formula_text=COPY_VI[metric_id].formula_text,
        )
        for metric_id, found in defs.items()
    }


METRICS: Mapping[str, MetricDef] = MappingProxyType(_with_copy(_with_tiktok(_build())))


#: ETL-I3 (D602, D456): the market gold read rows -- where each Market Search number comes from,
#: one ``SourceSpec`` per column of the three gold tables (migration 166). Shopee only. Declared,
#: not shown: nothing reads them yet (SCA-U1 switches the pricing reader), so they are not in
#: ``METRICS`` and not in the generated contract. A reader of the market gold goes through these
#: rows, never a formula of its own (G-ONE-CALC). SCA-M1 (D671): the groups also hold the shared
#: Cạnh Tranh listings (price in VND via ``core.money.micro_to_vnd``, no sold/month, no keyword,
#: no category unless an I2 listing names one), so the notes below say which numbers they enter.
_MARKET_GROUPS = "market_product_groups"
_MARKET_DEMAND = "market_keyword_demand"
_MARKET_BANDS = "market_category_bands"
MARKET_GOLD_SOURCES: Mapping[str, SourceSpec] = MappingProxyType(
    {
        metric_id: SourceSpec(table, OrderBasis.none, column, note, _SHOPEE_ONLY)
        for metric_id, table, column, note in (
            ("market_keyword_listings", _MARKET_DEMAND, "listing_count", "I2 cards, no ads"),
            ("market_keyword_groups", _MARKET_DEMAND, "group_count", "product groups (D495)"),
            ("market_keyword_sellers", _MARKET_DEMAND, "seller_count", "distinct shops"),
            ("market_keyword_sold_monthly", _MARKET_DEMAND, "sold_monthly_total", "known only"),
            ("market_keyword_group_ranks", _MARKET_DEMAND, "group_ranks", "rank by group; I2 only"),
            ("market_band_groups", _MARKET_BANDS, "group_count", "priced groups, I2 + SC"),
            ("market_band_left_out", _MARKET_BANDS, "left_out_count", "groups with no price"),
            ("market_band_price_min", _MARKET_BANDS, "price_min", "over group prices"),
            ("market_band_price_p25", _MARKET_BANDS, "price_p25", "over group prices"),
            ("market_band_price_median", _MARKET_BANDS, "price_median", "over group prices"),
            ("market_band_price_p75", _MARKET_BANDS, "price_p75", "over group prices"),
            ("market_band_price_max", _MARKET_BANDS, "price_max", "over group prices"),
            ("market_group_price", _MARKET_GROUPS, "price", "median of sellers' prices, I2 + SC"),
            ("market_group_sold_monthly", _MARKET_GROUPS, "sold_monthly", "I2 sellers, known only"),
            ("market_group_sellers", _MARKET_GROUPS, "sellers", "shop type; source sc/both"),
            ("market_group_seller_count", _MARKET_GROUPS, "seller_count", "distinct shops"),
            ("market_group_listing_count", _MARKET_GROUPS, "listing_count", "I2 + SC items"),
        )
    }
)


#: ETL-G4 (migration 170, D693): the agent-table read rows -- where each stored day figure of the
#: five agent tables comes from. Declared, not shown: no reader yet (t2 reads them; G5 / R5 may
#: switch the voucher threshold and co-purchase readers later), so they are not in ``METRICS`` and
#: not in the generated contract. Any window is a sum of the day rows (D467 (4), D468 (b));
#: ratios (AOV per band, price per pack unit) are evaluated at read (D500). The status filter is
#: written here once (catalogue #18): every row's note starts with :data:`AGENT_TABLE_BASIS_NOTE`.
AGENT_TABLE_BASIS_NOTE = (
    "product basis: paid sale lines, not cancelled, not refunded or returned "
    "(counts_in_product_sales, D672); a band total equals the product table's sum, not the shop "
    "GMV headline; channel = the line's affiliate flag (Shopee ttlk/other, TikTok unknown)"
)
#: the order-value band width (Q5): fixed 50 000 VND
AGENT_BAND_STEP_VND = 50_000
_BASKETS = "basket_mix_daily"
_BANDS = "order_value_bands_daily"
_PAIRS = "product_pairs_daily"
_HOURS = "sales_by_hour_daily"
_PACKS = "pack_prices_daily"
AGENT_TABLE_SOURCES: Mapping[str, SourceSpec] = MappingProxyType(
    {
        metric_id: SourceSpec(table, _SC, column, f"{AGENT_TABLE_BASIS_NOTE}; {note}", _BOTH)
        for metric_id, table, column, note in (
            ("basket_orders", _BASKETS, "orders", "orders holding this basket"),
            ("basket_units", _BASKETS, "units", "units sold in these baskets"),
            ("basket_pack_units", _BASKETS, "pack_units", "NULL when a line's pack is unknown"),
            ("basket_gmv", _BASKETS, "gmv", "deal price x qty"),
            ("band_orders", _BANDS, "orders", "orders in the 50k band; item NULL = shop"),
            ("band_multi_product_orders", _BANDS, "multi_product_orders", ">= 2 products"),
            ("band_gmv", _BANDS, "gmv", "order (or the product's own) value"),
            ("pair_orders", _PAIRS, "orders", "orders holding both products"),
            ("pair_gmv", _PAIRS, "gmv", "the two products' own lines"),
            ("hour_orders", _HOURS, "orders", "GMT+7 hour of the order time"),
            ("hour_units", _HOURS, "units", "GMT+7 hour of the order time"),
            ("hour_gmv", _HOURS, "gmv", "GMT+7 hour of the order time"),
            ("pack_orders", _PACKS, "orders", "orders holding the variation"),
            ("pack_units_sold", _PACKS, "units", "sold units"),
            ("pack_single_units", _PACKS, "pack_units", "units x pack; NULL = unknown pack"),
            ("pack_gmv", _PACKS, "gmv", "deal price x qty"),
        )
    }
)


#: G4-hourly-ads (D711, D715, D722): Shopee's own ads by GMT+7 hour (Chat's hour answer), read live
#: from ``platform_daily_metrics`` dataset ``ads_hourly`` by ONE typed loader in ``facts``, named by
#: :data:`ADS_HOUR_SOURCE`. Outside ``METRICS`` (no screen shows it) and the generated contract.
#: One basis per shop-day (placed, else paid), then a day with only ``ads_hour_00`` is skipped.
_ADS_HOUR_BASIS = (
    "placed, else paid, one basis per shop-day; days with only ads_hour_00 skipped; "
    "Shopee-attributed (broad), never subtracted from line totals"
)
ADS_HOUR_SOURCES: Mapping[str, SourceSpec] = MappingProxyType(
    {
        metric_id: SourceSpec("ads_hourly", OrderBasis.placed, field_, note, _SHOPEE_ONLY)
        for metric_id, field_, note in (
            ("ads_hour_orders", "orders", _ADS_HOUR_BASIS),
            ("ads_hour_gmv", "gmv", _ADS_HOUR_BASIS),
            ("ads_hour_cost", "extra.cost", f"{_ADS_HOUR_BASIS}; absent = unknown, never 0"),
        )
    }
)
ADS_HOUR_SOURCE = MappingProxyType({"ads_by_hour": "facts.ads_hours.load_ads_by_hour"})


#: ETL-G4 Q5: "orders >= X" from the band rows (a helper, outside ``METRICS`` until a reader
#: shows it; the Vietnamese copy waits for the owner, D604).
def _agent_helper(
    metric_id: str,
    label_vi: str,
    unit: Unit,
    rounding: Rounding,
    source_id: str,
    note: str,
    *,
    levels: tuple[Level, ...] = (Level.shop, Level.product),
) -> MetricDef:
    """A read-time helper over the agent tables (the figure is evaluated at read, D500)."""
    return MetricDef(
        id=metric_id,
        label_vi=label_vi,
        unit=unit,
        rounding=rounding,
        formula=("helper", metric_id),
        components=(),
        summable=False,
        window=Window.anchor_day,
        levels=levels,
        sources=MappingProxyType(
            {p: AGENT_TABLE_SOURCES[source_id] for p in (Platform.shopee, Platform.tiktok)}
        ),
        basis=Basis.juli,
        note=note,
    )


AGENT_TABLE_METRICS: Mapping[str, MetricDef] = MappingProxyType(
    {
        m.id: m
        for m in (
            _agent_helper(
                "orders_at_or_above",
                "Đơn có giá trị từ ngưỡng trở lên",
                Unit.items,
                Rounding.whole,
                "band_orders",
                "orders whose band floor is at or above the threshold rounded up to a band floor",
            ),
            _agent_helper(
                "multi_product_share",
                "Tỷ lệ đơn nhiều sản phẩm",
                Unit.pct_points,
                Rounding.pct_0_1,
                "band_multi_product_orders",
                "multi-product orders x 100 / orders over the summed band rows; None on an "
                "unknown part or no orders",
            ),
            _agent_helper(
                "price_per_pack_unit",
                "Giá mỗi đơn vị lẻ",
                Unit.vnd,
                Rounding.dong,
                "pack_gmv",
                "GMV of the lines whose pack is known / their single units (units x pack); "
                "None when no pack is known, never priced as 1",
            ),
        )
    }
)


def orders_at_or_above(bands: Mapping[int, int], threshold: Decimal) -> tuple[int, int] | None:
    """``(orders, floor used)`` of the orders at or above ``threshold``, from summed band rows
    (band floor -> orders). The threshold is rounded UP to a band floor, so every counted order
    is certainly at or above it (exact when the threshold is a band floor). No band row at all:
    ``None`` (unknown, never 0)."""
    if not bands:
        return None
    step = AGENT_BAND_STEP_VND
    floor_used = int((Decimal(threshold) / step).to_integral_value(rounding=ROUND_CEILING)) * step
    return sum(n for floor, n in bands.items() if floor >= floor_used), floor_used


def multi_product_share(multi_orders: int | None, orders: int | None) -> Decimal | None:
    """Percentage points of the orders that hold two or more products (ETL-G4 t2): ``multi /
    orders x 100`` from summed band rows. ``None`` on an unknown part or no orders (never 0)."""
    if multi_orders is None or not orders:
        return None
    return Decimal(multi_orders) * 100 / Decimal(orders)


def price_per_pack_unit(gmv: Decimal | None, pack_units: int | None) -> Decimal | None:
    """VND per single unit (ETL-G4 t2, D500): ``gmv / pack_units`` where ``gmv`` is the GMV of the
    lines whose pack is known and ``pack_units`` their single units (units x pack). ``None`` when
    either is unknown or no single unit was sold (an unknown pack is never priced as 1)."""
    if gmv is None or not pack_units:
        return None
    return Decimal(gmv) / Decimal(pack_units)


#: How a source reads on a screen / in the export ("Nguồn số liệu"): one place, by dataset.
SOURCE_LABELS_VI: Mapping[str, str] = MappingProxyType(
    {
        "shop_overview": "Seller Centre (tổng quan shop)",
        "order_lines": "Connector (đơn hàng)",
        "order_income": "Connector (thu nhập đơn)",
        "derived": "Juli tính từ các số trên",
    }
)


def source_label(metric_id: str, platform: Platform = Platform.shopee) -> str:
    """The source line of a metric for a screen or the export, read from its :class:`SourceSpec`
    (never a hand-written "file đơn hàng"): ``"<dataset label>"``."""
    spec = METRICS[metric_id].sources[platform]
    return SOURCE_LABELS_VI.get(spec.dataset, spec.dataset)


def source_for(metric_id: str, platform: Platform) -> SourceSpec | None:
    """Where ``platform`` supplies ``metric_id``; ``None`` = the platform does not supply it."""
    return METRICS[metric_id].sources.get(platform)
