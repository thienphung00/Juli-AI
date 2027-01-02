"""P98 / ADR-122: the data contract between the stored funnel, the per-family option builders and
the funnel engine. Written before the parallel waves so no wave changes another wave's shapes;
change it only
with the owner of every consumer (see ``fasttrack/contracts/p98-waves.md``).

Flow::

    shopee_analytics.funnel.load_funnel_base(...) -> FunnelBase    wave 2, read model (d.2-d.3)
    shopee_builder.engine_families.<family>(...)  -> OptionInput   wave 2, drivers / cost (d.6-d.10)
    shopee_builder.engine.run(base, option, seed) -> OptionResult  wave 1, scenarios (d.1, d.4, d.5)
    OptionResult.json()                           -> the card      wave 3 (option-result.ts)

Units: money in whole VND as ``Decimal``; counts as ``Decimal`` (a scaled or simulated order count
can be fractional inside the engine; the card rounds); rates as fractions (0.0882 = 8,82 %).
Pure: no I/O, no clock, no randomness outside ``engine.run``'s seeded generator.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Literal

from juli_backend.services.shopee_profit import registry_ratios as rr

# -- the stored funnel ---------------------------------------------------------------------------

#: Source keys (ADR-122 d.3), as ``shopee_profit.flows.Flow`` plus the residual.
Source = Literal["the_san_pham_khac", "trang_shop", "live", "video", "lien_ket", "chenh_lech_nguon"]
SOURCES: tuple[Source, ...] = (
    "the_san_pham_khac",
    "trang_shop",
    "live",
    "video",
    "lien_ket",
    "chenh_lech_nguon",
)
#: Sources a listing lever (title / keyword / cover / price display) acts on: the search and
#: recommendation cards (Thẻ sản phẩm outside Trang shop).
CARD_SOURCES: tuple[Source, ...] = ("the_san_pham_khac",)
ALL_SOURCES: tuple[Source, ...] = SOURCES
#: The residual: orders Shopee assigns to no source; never carries views or clicks.
RESIDUAL: Source = "chenh_lech_nguon"


@dataclass(frozen=True)
class AdShare:
    """The "trong đó Quảng cáo" part of a source (only ``the_san_pham_khac`` has one): ad views,
    clicks, direct orders, direct GMV and spend over the window. Never added to the source.
    A field Shopee does not post for the scope is ``None`` (product rows carry spend and GMV only:
    there are no per-product daily ad views / clicks / orders); a consumer that needs a missing
    field treats the share as "no ad data". Shop ads orders / GMV are Shopee's placed-order ads
    figures, not the confirmed basis of the source rows."""

    views: Decimal | None
    clicks: Decimal | None
    orders: Decimal | None
    gmv: Decimal | None
    spend: Decimal | None


@dataclass(frozen=True)
class SourceFunnel:
    """One source over the window: sums, never daily averages. ``views`` / ``clicks`` are ``None``
    when the traffic tables have no rows for it (then CTR / CTOR are "chưa có dữ liệu"). ``orders``
    and ``gmv`` are WindowTotals, scaled so the sources add up to the scope's totals exactly."""

    source: Source
    views: Decimal | None
    clicks: Decimal | None
    orders: Decimal
    gmv: Decimal
    profit: Decimal | None  # None = a giá vốn is missing ("chưa tính")
    ads: AdShare | None = None
    #: P99: the đơn of the days whose profit is known (``profit`` sums those days only), so
    #: profit per order = profit ÷ profit_orders
    profit_orders: Decimal = Decimal(0)
    #: F1 (2026-11-25): the CTR / CTOR measured on the adaptive 14 / 30 / 60-day window (numerator
    #: and denominator on the same days); a rate only, the volumes above are the real 30 days
    ctr_rate: Decimal | None = None
    ctor_rate: Decimal | None = None

    @property
    def ctr(self) -> Decimal | None:
        if self.views is None or self.clicks is None or self.views <= 0:
            return None
        return rr.ctr(self.clicks, self.views)

    @property
    def ctor(self) -> Decimal | None:
        if self.clicks is None or self.clicks <= 0:
            return None
        return rr.ctor(self.orders, self.clicks)

    @property
    def aov(self) -> Decimal | None:
        return rr.aov(self.gmv, self.orders) if self.orders > 0 else None


@dataclass(frozen=True)
class StaleMarker:
    """F2: the newest data of ``dataset`` ("orders" | "traffic") is older than its expected lag
    plus the grace days, so the option carries no forecast numbers; the screen says
    "Đơn hàng đến dd/mm" with ``through``."""

    dataset: str
    through: date


@dataclass(frozen=True)
class MarginBasis:
    """The scope's margin inputs for one window (T1, A1.1-A1.3; #42 / #44): ``profit`` = the
    covered lines' Lợi nhuận đóng góp (before ads and affiliate) and ``net_revenue`` (doanh thu
    thực = covered ``buyer_paid``); ``gmv`` is the same lines' GMV, so ``net_revenue / gmv`` is
    the scope's net/GMV ratio. The card's Biên đóng góp is built only from these."""

    profit: Decimal | None
    net_revenue: Decimal
    gmv: Decimal


@dataclass(frozen=True)
class FunnelBase:
    """The "before" of an option (ADR-122 d.2): one scope over the window ending at the Tổng quan
    anchor. ``contribution_rate`` is the profit of one extra đồng of GMV at today's prices (fees,
    giá vốn share, VAT), used for an AOV change; ``None`` when a giá vốn is missing."""

    shop_id: str
    scope: Literal["shop", "products"]
    item_ids: tuple[str, ...]
    window_start: date
    window_end: date
    sources: tuple[SourceFunnel, ...]
    contribution_rate: Decimal | None
    #: "all-sources" when product × source rows are missing and one all-source funnel stands in
    source_detail: Literal["per_source", "all_sources"] = "per_source"
    #: P99: days of the window with a known profit / with any row ("trên N ngày có dữ liệu chi phí")
    profit_days: int = 0
    days: int = 0
    #: F2: the drivers whose metric has no 14 / 30 / 60-day window with enough events ("ít dữ
    #: liệu"): an option driven by one is not estimable
    low_data: tuple[str, ...] = ()
    #: F2: set when the newest data is too old: no forecast numbers
    stale: StaleMarker | None = None
    #: F2: the window each metric was read on, e.g. (("views", 14), ("ctr", 30), ...)
    windows: tuple[tuple[str, int], ...] = ()
    #: F2 / F3: the product's (or shop's) own daily totals over its orders window, one value per
    #: day up to the orders' last data day (None = unknown profit): the noise band's history
    daily: tuple[tuple[str, tuple[float | None, ...]], ...] = ()
    #: T1: the dashboard's margin inputs for this scope (None = unknown: the card shows no margin)
    margin_basis: MarginBasis | None = None
    #: F1: the scope's AOV on its adaptive window (a rate): used only where the 30 days have none
    aov_rate: Decimal | None = None
    #: the screens' views coverage rule (:func:`funnel.on_views_coverage`): False = the window has
    #: a counted day without views, so views / clicks are unknown, whatever the ads report says
    views_known: bool = True

    @property
    def window_days(self) -> int:
        return (self.window_end - self.window_start).days + 1

    def total(
        self,
        field_name: Literal["orders", "gmv", "views", "clicks", "profit", "profit_orders"],
    ) -> Decimal | None:
        """The scope's sum. The residual ``chenh_lech_nguon`` carries orders but never traffic (by
        definition Shopee assigns it to no source), so for views / clicks it counts as 0; any other
        source without traffic makes the total unknown (ADR-122 d.2: CTOR = all orders ÷ clicks)."""
        values = [
            Decimal(0)
            if (s.source == RESIDUAL and field_name in ("views", "clicks"))
            else getattr(s, field_name)
            for s in self.sources
        ]
        if any(v is None for v in values):
            return None
        return sum(values, Decimal(0))


# -- what an option declares ---------------------------------------------------------------------

Driver = Literal["views", "ctr", "ctor", "aov"]
Basis = Literal["measured", "product_history", "shop", "pooled", "prior", "not_estimable"]


@dataclass(frozen=True)
class Band:
    """A relative lift (0.05 = +5 %) or an absolute amount at P10 / P50 / P90. The engine fits a
    distribution through the three and draws from it; P10 <= P50 <= P90."""

    p10: Decimal
    p50: Decimal
    p90: Decimal


@dataclass(frozen=True)
class AddedTraffic:
    """Views an option ADDS with their own funnel (ads impressions, a KOL's views, a new pack
    option): ``views`` absolute over the option's duration; ``ctr`` / ``ctor`` / ``aov`` of that
    traffic (measured: the product's past campaigns, the KOL's own row, the matching pack
    variation); ``extra_share`` = the share of its orders that are extra (ADR-122 d.8: measured
    on / off days; cashback affiliates 0). Orders = views × ctr × ctor × extra_share."""

    views: Band
    ctr: Decimal
    ctor: Decimal
    aov: Decimal
    extra_share: Band
    profit_per_order: Decimal | None
    #: F2 (owner #283): net traffic of a product already advertised -- ``views`` may be negative
    #: (a budget below the current spend); the scope's orders and GMV never go below 0
    signed: bool = False


@dataclass(frozen=True)
class DriverEffect:
    """One driver (ADR-122 d.1). Either ``lift`` (relative change of the base metric on
    ``sources``) or ``added`` (new traffic on ``sources[0]``) is set — never both. ``basis`` says
    where the evidence comes from; ``not_estimable`` (with ``note``) makes the result cost and
    break-even only."""

    metric: Driver
    sources: tuple[Source, ...]
    basis: Basis
    lift: Band | None = None
    added: AddedTraffic | None = None
    note: str | None = None  # Vietnamese, shown on the card when set
    #: owner #116: an AOV driver whose lift is the upgraders of ``offers[upgrade_of]`` (their
    #: ``Upgrade``): in each scenario the engine takes it from the SAME draw as their uses, so
    #: ΔGMV = upgraders × their added spend; ``lift`` is that band, for the card only
    upgrade_of: int | None = None


@dataclass(frozen=True)
class MaxDiscount:
    """A percent voucher's "Mức giảm tối đa": how many of the qualifying orders (the base orders
    the offer's uses are drawn on) would get more than ``cap`` and so hit it."""

    cap: Decimal
    binding_orders: int
    qualifying_orders: int


@dataclass(frozen=True)
class Upgrade:
    """Owner #116: the orders below a minimum that move up to it -- and so always use the offer.
    ``share`` = the share of ALL orders that move up (rho × the near share, P10 / P50 / P90);
    a drawn share is kept within 0 .. ``cap`` (the near share: never more than the orders within
    20 % below the minimum); ``added`` = the mean đ each one adds to its basket."""

    share: Band
    cap: Decimal
    added: Decimal


#: F3 (owner 2026-11-25): the narrowest level an option's driver estimate was read on, widest last
EvidenceLevelName = Literal["product", "similar", "shop", "pooled", "prior"]


@dataclass(frozen=True)
class EvidenceLevel:
    """F3: where one driver estimate of an option comes from (``engine_families.evidence``).
    ``level`` = the narrowest level with enough data -- the product's own history, similar
    products (same category, price within the band), the shop, the Shopee shops pooled, else the
    labelled prior; ``n`` = its sample size in ``unit``; ``products`` = products pooled;
    ``widen`` = the factor its low..high band was widened by (each step down widens);
    ``band`` = the driver's estimate at P10 / P50 / P90 after widening."""

    driver: str
    level: EvidenceLevelName
    n: int
    unit: str
    band: Band
    widen: Decimal = Decimal(1)
    products: int = 0


@dataclass(frozen=True)
class TakeUp:
    """Owner #116: the shop's voucher take-up the uses stand on, and where it comes from
    ("measured" on the orders that used a shop voucher, else the labelled "prior")."""

    rate: Decimal
    basis: Literal["measured", "prior"]


@dataclass(frozen=True)
class OfferCost:
    """A per-use cost (voucher, combo tier discount, commission): ``per_use`` đ on each order that
    uses it; ``use_share`` = the share of ALL orders after the change that use it (existing buyers
    who already qualified included, ADR-122 d.7); ``use_cap`` = a usage limit over the duration."""

    per_use: Decimal
    use_share: Band
    use_cap: Decimal | None = None
    label: str = ""  # "voucher", "giảm giá combo", "hoa hồng" ...
    #: a discount the buyer gets (voucher, combo, add-on price) lowers doanh thu thực; a
    #: commission does not
    reduces_revenue: bool = True
    #: a percent voucher with a cap (None otherwise): the card's max-discount row reads it
    max_discount: MaxDiscount | None = None
    #: owner #116: the orders that move up to use it, on top of ``use_share`` (then the share of
    #: the orders that already qualify × the take-up); one draw with the paired AOV driver
    upgrade: Upgrade | None = None
    #: owner #116: the take-up ``use_share`` stands on (evidence; None = not a voucher)
    takeup: TakeUp | None = None


@dataclass(frozen=True)
class AdsEvaluation:
    """P100 B.15: an edit of a running Dịch vụ hiển thị campaign, judged on its own measured
    history over the option's days. ``*_now`` = the campaign as it runs today, ``*_after`` = with
    the edit (``None`` = chưa ước tính được). Orders are the campaign's direct ad orders adjusted
    for the shop's cancel rate. F6 (owner #121): GMV is the campaign's OWN products' ad GMV
    (direct GMV, placed); Shopee's all-credited ad GMV stays a reference (``gmv_all_now``; Tổng
    quan keeps it). ``break_even_cpa`` = AOV ÷ ROAS hoà vốn, ROAS hoà vốn being the registry's
    ``roas_break_even`` (doanh thu thực ÷ Lợi nhuận đóng góp, before ads, affiliate and other
    marketing; ``campaign_profile``); profit after ads = orders × (break-even CPA − CPA). No
    incrementality share."""

    lever: str
    campaign: str
    days: int
    spend_basis: str  # not_capped | budget_capped | roas_history | product_rows | not_estimable
    spend_text: str
    spend_now: Decimal
    spend_after: Decimal | None
    orders_now: Decimal
    orders_after: Decimal | None
    gmv_now: Decimal
    gmv_after: Decimal | None
    break_even_cpa: Decimal | None
    cancel_rate: Decimal | None = None
    #: F6: ROAS hoà vốn = the registry's ``roas_break_even`` (doanh thu thực ÷ Lợi nhuận đóng góp)
    break_even_roas: Decimal | None = None
    #: F6: a ROAS-target edit: measured / interpolated / extrapolated, and the targets used
    target_basis: str | None = None
    targets_used: tuple[Decimal, ...] = ()
    #: F6: spend over the days at the range's ends (else = ``spend_after``)
    spend_low: Decimal | None = None
    spend_high: Decimal | None = None
    #: F6: Shopee's all-credited ad GMV today (reference: ROAS Shopee; None = not read)
    gmv_all_now: Decimal | None = None
    #: owner #124 Q8: Shopee's all-credited ad orders today (× (1 − cancel rate); None = unknown)
    orders_all_now: Decimal | None = None

    @staticmethod
    def _cpa(spend: Decimal | None, orders: Decimal | None) -> Decimal | None:
        if spend is None or orders is None or orders <= 0:
            return None
        return spend / orders

    @property
    def cpa_now(self) -> Decimal | None:
        return self._cpa(self.spend_now, self.orders_now)

    @property
    def cpa_after(self) -> Decimal | None:
        return self._cpa(self.spend_after, self.orders_after)

    def profit_after_ads(self, spend: Decimal | None, orders: Decimal | None) -> Decimal | None:
        """ad orders × (break-even CPA − CPA) = ad orders × break-even CPA − spend."""
        if spend is None or orders is None or self.break_even_cpa is None:
            return None
        return orders * self.break_even_cpa - spend


@dataclass(frozen=True)
class BoundEnd:
    """F6 (owner #121): one end of an Ads option's range -- its added views and its cost over the
    option's days (more spend comes with more views: they move together)."""

    views: Decimal
    cost: Decimal


@dataclass(frozen=True)
class OptionInput:
    """One option ready for the engine: 1-2 drivers, its costs, its duration."""

    kind: str  # the change_kind (shopee_recommendations.kinds)
    label: str
    drivers: tuple[DriverEffect, ...]  # 1 or 2 (ADR-122 d.1)
    duration_days: int | None  # None = no end date -> the 30-day horizon "30 ngày đầu"
    fixed_cost: Decimal = Decimal(0)  # ad spend, samples, ... over the duration
    offers: tuple[OfferCost, ...] = ()
    #: profit per order after the change for the base's orders (a price change); None = unchanged
    profit_per_order_after: Decimal | None = None
    note: str | None = None
    #: F6: the note that says why this option has no estimate, when the family knows better than
    #: its driver's own note (the engine puts it first in the result's notes)
    blocking_note: str | None = None
    #: P100 B.15: an Ads edit's CPA / break-even CPA facts, carried to the result unchanged
    ads: AdsEvaluation | None = None
    #: F3: the level each driver estimate was read on (carried to the result unchanged)
    evidence: tuple[EvidenceLevel, ...] = ()
    #: F6 (owner #121): an Ads option's columns without draws -- likely = the added traffic's
    #: P50 views at ``fixed_cost``; low / high = the worst / best Δ profit of these ends (Δ ad
    #: views, cost), the spread of the campaign's own history. Empty = the normal draws.
    ends: tuple[BoundEnd, ...] = ()
    #: owner #291: a new ads campaign's WHOLE expected spend (``fixed_cost`` is only the extra
    #: money, #283); Đo lường compares the real spend with this. Not on the wire.
    campaign_spend: Decimal | None = None


# -- what the engine returns ---------------------------------------------------------------------


@dataclass(frozen=True)
class Scenario:
    """One whole simulated outcome over the duration (ADR-122 d.4): the funnel holds exactly."""

    views: Decimal | None
    clicks: Decimal | None
    orders: Decimal
    gmv: Decimal
    profit: Decimal | None
    offer_cost: Decimal
    by_source: dict[str, dict[str, Decimal | None]] = field(default_factory=dict)
    #: the part of ``offer_cost`` that lowers doanh thu thực (vouchers, combo, add-on prices;
    #: never a commission): the card margin's denominator
    revenue_offer_cost: Decimal = Decimal(0)


@dataclass(frozen=True)
class BuildUpPart:
    """One part of the Δ Lợi nhuận line (at most three): "+1 đơn × 44.900đ", "AOV cao hơn
    43.500đ", "− voucher 12 lượt × 5.000đ"."""

    key: Literal["extra_orders", "aov", "offer", "fixed", "price"]
    amount: Decimal
    text: str


def base_scale(days: int, known_days: int, window_days: int) -> float:
    """What the base's sums are multiplied by for a card of ``days`` days. Every day of the window
    known: ``days / window``. Some missing (``known_days`` of ``window_days``): the mean per KNOWN
    day x ``days`` up to the known days; a longer card inside the window keeps the real sum (the
    days that never arrived are not made up, F1: said as coverage); beyond the window it grows
    with the days. A base that does not count its days (0) is taken as complete."""
    window = max(1, window_days)
    if not 0 < known_days < window:
        return days / window
    if days <= known_days:
        return days / known_days
    return max(1.0, days / window)


@dataclass(frozen=True)
class OfferLine:
    """#78 / #87: one offer's part of ``OptionResult.cost_total`` -- the middle column's expected
    uses (after its use cap) x its cost per use. The SAME numbers the cost total is the sum of."""

    label: str
    expected_uses: Decimal
    per_use: Decimal
    total: Decimal
    max_discount: MaxDiscount | None = None
    takeup: TakeUp | None = None
    #: owner #116: of ``expected_uses``, the uses by the orders that moved up to the minimum (the
    #: same draw as their AOV lift); None for an offer without upgraders
    upgrade_uses: Decimal | None = None


@dataclass(frozen=True)
class OptionResult:
    """Everything the card and the comparison table show (ADR-122 d.5). ``before`` is the base
    scaled to the duration (no range); ``low`` / ``likely`` / ``high`` are the P10 / P50 / P90
    outcomes ranked by Δ Lợi nhuận. ``estimable`` False = cost and break-even only."""

    kind: str
    label: str
    days: int
    horizon: Literal["duration", "first_30_days"]
    drivers: tuple[Driver, ...]
    estimable: bool
    basis: Basis
    before: Scenario
    low: Scenario | None
    likely: Scenario | None
    high: Scenario | None
    build_up: tuple[BuildUpPart, ...]
    cost_total: Decimal
    break_even_orders: Decimal | None
    break_even_aov: Decimal | None
    notes: tuple[str, ...] = ()
    ads: AdsEvaluation | None = None  # P100 B.15 (Ads edits only)
    #: F2: no forecast numbers because the data is too old (``estimable`` is False then)
    stale: StaleMarker | None = None
    #: F5: the metrics ("gmv" | "orders" | "profit") whose effect is within normal swing: the
    #: wire shows them as null; the P10 / P50 / P90 scenarios stay
    within_noise: tuple[str, ...] = ()
    #: T1: the dashboard's margin inputs (see :class:`MarginBasis`); None = no card margin
    margin_basis: MarginBasis | None = None
    #: F1 / F2: the base's last day and its "N/30 ngày có dữ liệu" (0 = the base does not say)
    data_through: date | None = None
    days_with_data: int = 0
    window_days: int = 0
    #: #78 / #87: per offer {label, expected uses, per use, total}; ``cost_total`` = the sum of
    #: their totals + the option's fixed cost
    offers: tuple[OfferLine, ...] = ()
    #: F3: the level each driver estimate was read on (``OptionInput.evidence``)
    evidence: tuple[EvidenceLevel, ...] = ()
    #: owner #291: ``OptionInput.campaign_spend`` (stored in the core, not on the wire)
    campaign_spend: Decimal | None = None

    def json(self) -> dict[str, object]:
        """The wire shape, mirrored exactly by the web `option-result` type. Implemented in
        ``engine.wire.result_json`` (wave 1); ``WIRE_KEYS`` below is the contract."""
        from juli_backend.services.shopee_builder.engine.wire import result_json

        return result_json(self)


#: The keys of ``OptionResult.json()`` (wave 1 implements, wave 3 renders). Money / counts are
#: numbers (VND / count), pct are percent numbers (3.5 = +3,5 %), None when unknown.
WIRE_KEYS = {
    "kind": "str",
    "label": "str",
    "days": "int",
    "horizon": "'duration' | 'first_30_days'",
    "drivers": "list['views'|'ctr'|'ctor'|'aov']",
    "estimable": "bool",
    "reason_code": "str | None  # G5: why there is no estimate (None when estimable)",
    "reason_text": "str | None  # G5: the Vietnamese sentence for the code (the '—' hover text)",
    "basis": "'measured'|'product_history'|'shop'|'pooled'|'prior'|'not_estimable'",
    "basis_weak": "bool  # tag 'mức chung' (prior) shown",
    "within_noise": "list['gmv'|'orders'|'profit']  # F5: those delta values are null",
    "stale": "{dataset: 'orders'|'traffic', through: 'YYYY-MM-DD'} | None  # F2: no numbers",
    "delta": {
        "profit": "{value, pct, low, high, basis: 'contribution'} | None (None = chưa tính); #42"
        ": Δ Lợi nhuận đóng góp, unrounded đồng",
        "gmv": "{value, pct}",
        "orders": "{value, pct, note}  # note e.g. 'voucher tăng giá trị đơn, không tăng số đơn'",
    },
    "build_up": "list[{key, amount, text}]  # <= 3",
    "drivers_pct": "list[{metric, label, pct}]  # 'AOV +1,7%'",
    "cost": "{total, break_even_orders, break_even_aov, text, offers: list[{label, "
    "expected_uses, per_use, total, max_discount: {cap, binding_orders, qualifying_orders} "
    "| None, takeup: {rate, basis: 'measured'|'prior'} | None}], fixed}  # #78/#87: total = "
    "sum(offers.total) + fixed; owner #116: takeup = the voucher take-up the uses stand on",
    "after": "{days, label: 'Sau 14 ngày' | '30 ngày đầu', gmv_before, gmv_after, "
    "profit_before, profit_after}",
    "per_30d": "{profit, gmv, orders, secondary: True, label}  # P99b: secondary, labelled "
    "'Quy đổi 30 ngày (tham khảo)'; the comparison's sort key (profit)",
    "roi": "{value, text}  # P100-C: ΔGMV ÷ cost ('ROI 3,2'); None = no cost / not estimable",
    "margin": "{metric_id: 'margin_contribution', before_pct, after_pct, shift_pts}  # #42/#44: "
    "Biên đóng góp = Lợi nhuận đóng góp ÷ doanh thu thực on the card's days; shift in points",
    "detail": "{before, low, likely, high: "
    "{views, ctr, ctor, orders, aov, gmv, profit, by_source}}",
    "notes": "list[str]",
    "forecast": "the F2 block (shopee_recommendations.forecast.forecast_of): the one forecast",
    "ads": "{lever, campaign, days, spend_basis, spend_text, spend: {now, after}, orders: {now, "
    "after}, cpa: {now, after}, break_even_cpa, verdict: {now, after}  # 'co_lai' | 'lo' | None, "
    "verdict_text: {now, after}, profit_after_ads: {now, after}, roas_shopee: {now, after}, "
    "incremental: {share, orders_all, orders_extra}, cancel_rate_pct} | None  # P100 B.15: "
    "Ads edits of a running campaign only",
}
