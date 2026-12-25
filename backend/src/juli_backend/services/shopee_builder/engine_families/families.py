"""One function per family: a builder version (+ the facts it needs) -> ``OptionInput``
(ADR-122 d.6-d.10). Drivers and sources follow the ADR's tables exactly; only drivers change, and
each option's own costs go to ``offers`` / ``fixed_cost`` / ``profit_per_order_after``.

Every function is pure: ``facts`` carry the shop's numbers (see ``facts.py``); ``adapters.py``
builds them from the recommendation environment.
"""

from __future__ import annotations

import math
from decimal import Decimal

from juli_backend.core.money import ONE, ZERO
from juli_backend.services.shopee_builder import specs as sp
from juli_backend.services.shopee_builder.engine.contract import (
    ALL_SOURCES,
    CARD_SOURCES,
    AddedTraffic,
    Band,
    Basis,
    BoundEnd,
    Driver,
    DriverEffect,
    EvidenceLevel,
    OfferCost,
    OptionInput,
    Source,
    TakeUp,
    Upgrade,
)
from juli_backend.services.shopee_builder.engine_families import common, evidence, measure
from juli_backend.services.shopee_builder.engine_families.common import (
    FamilyRefused,
    band3,
    clamp01,
    point,
    scaled,
)
from juli_backend.services.shopee_builder.engine_families.facts import (
    AdsFacts,
    AdsNewCampaign,
    AffiliatePlan,
    AffiliateRateFacts,
    ComboFacts,
    KolFacts,
    ListingComboFacts,
    NewComboListing,
    PriceFacts,
    SimpleFacts,
    VoucherFacts,
)
from juli_backend.services.shopee_profit import registry_ratios as rr
from juli_backend.services.shopee_recommendations import kinds as reco_kinds

DEFAULT_HORIZON_DAYS = 30


def _label(spec: sp.VersionSpec, fallback: str) -> str:
    return spec.label or getattr(spec, "name", None) or fallback


def _weakest_basis(bases: list[Basis]) -> Basis:
    order: tuple[Basis, ...] = (
        "measured",
        "product_history",
        "shop",
        "pooled",
        "prior",
        "not_estimable",
    )
    return max(bases, key=order.index)


def _rel(delta: Decimal, base: Decimal | None) -> Decimal:
    return ZERO if not base else delta / base


# -- voucher (d.6) -------------------------------------------------------------------------------

_VOUCHER_SOURCES: dict[str, tuple[Source, ...]] = {
    "shop": ALL_SOURCES,
    "product": ALL_SOURCES,
    "follower": ALL_SOURCES,
    "livestream": ("live",),
}


def voucher_option(spec: sp.VoucherSpec, facts: VoucherFacts) -> OptionInput:
    """Owner #116. Uses = the orders already at / over the minimum × the shop's ONE take-up u
    (measured, else the labelled prior) + the upgraders: a share rho of the near orders (within
    20 % below the minimum; the 0 / 20 / 50 % prior until calibrated), who always use it. The
    upgraders' AOV lift and their uses are one draw in the engine (``upgrade_of``)."""
    sources = _VOUCHER_SOURCES[spec.scope]
    reducing = facts.baseline_per_use is not None and facts.per_use < facts.baseline_per_use
    drivers: list[DriverEffect] = []
    notes: list[str] = []
    ppo_after: Decimal | None = None
    use_now = clamp01(facts.qualifying_share * facts.usage_rate)
    upgrade: Upgrade | None = None
    if reducing:
        drivers.append(
            DriverEffect(
                "ctor", sources, "prior", lift=Band(Decimal("-0.03"), Decimal("-0.01"), ZERO)
            )
        )
        if facts.profit_per_order is not None and facts.baseline_per_use is not None:
            saving = facts.baseline_per_use - facts.per_use
            ppo_after = facts.profit_per_order + saving * use_now
    elif spec.min_spend > 0:
        if facts.near_share > 0:
            # F3: rho from the step-down (product -> similar -> shop -> the 0 / 20 / 50 % prior)
            rho = facts.rho
            share = Band(*(r * facts.near_share for r in (rho.p10, rho.p50, rho.p90)))
            upgrade = Upgrade(share, facts.near_share, facts.reach_gap)
            if facts.aov_now:
                # the band the card shows; the engine draws it with the uses (one draw)
                per = facts.reach_gap / facts.aov_now
                lift = Band(share.p10 * per, share.p50 * per, share.p90 * per)
                drivers.append(
                    DriverEffect("aov", sources, facts.rho_basis, lift=lift, upgrade_of=0)
                )
            else:
                notes.append("Chưa có đơn để tính giá trị đơn tăng lên.")
        if facts.qualifying_share + facts.near_share > 0:
            # the visible discount converts only buyers whose basket can reach the minimum
            drivers.append(
                DriverEffect("ctor", sources, "prior", lift=band3(common.CTOR_VISIBLE_OFFER))
            )
        elif not drivers:
            drivers.append(DriverEffect("aov", sources, "prior", lift=point(ZERO)))
    else:  # tri ân / đánh giá: no minimum, the visible discount converts more clicks
        drivers.append(
            DriverEffect("ctor", sources, "prior", lift=band3(common.CTOR_VISIBLE_OFFER))
        )
    if spec.scope == "follower":
        notes.append(common.NOTE_FOLLOWER)
    if spec.scope == "livestream":
        notes.append("Voucher livestream chỉ tác động nguồn Live.")
    kind = "min_spend_voucher" if spec.min_spend > 0 else "review_voucher"
    return OptionInput(
        kind=kind,
        label=_label(spec, "Voucher"),
        drivers=tuple(drivers),
        duration_days=spec.days,
        offers=(
            OfferCost(
                facts.per_use,
                point(use_now),
                None if spec.usage_limit is None else Decimal(spec.usage_limit),
                "voucher",
                max_discount=facts.max_discount,
                upgrade=upgrade,
                takeup=TakeUp(facts.usage_rate, facts.takeup_basis),
            ),
        ),
        profit_per_order_after=ppo_after,
        note=" ".join(notes) or None,
        evidence=facts.evidence,
    )


# -- combo khuyến mãi and new combo listing (d.7) ------------------------------------------------


def combo_option(spec: sp.ComboSpec, facts: ComboFacts) -> OptionInput:
    """E2: orders within 20 % (at least one unit) under the tier reach it, measured from the
    order lines once the shop has run a combo (P100 B.10). With no combo history, or too few
    orders to measure that reach, the AOV driver is the kind's typical result (decision #27):
    its generic prior (AOV +3-12 %), floored at 5 %, basis "prior". The measured reach is never
    mixed in (it overstated reach, B.10); the discount cost is still exact. The cost per use is
    the discount net of the % fees it saves (J: fees are on the post-combo total)."""
    label = _label(spec, spec.name or "Combo khuyến mãi")
    per_use = facts.per_use * (ONE - facts.fee_rate)
    if facts.reach is None or not facts.aov_now:
        now = facts.use_share_now
        p10, p90 = reco_kinds.spec("bundle_deal").prior
        typical = Band(
            *reco_kinds.floor_prior_band(
                "bundle_deal",
                Decimal(str(p10)),
                (Decimal(str(p10)) + Decimal(str(p90))) / 2,
                Decimal(str(p90)),
            )
        )
        return OptionInput(
            kind="bundle_deal",
            label=label,
            drivers=(DriverEffect("aov", ALL_SOURCES, "prior", lift=typical),),
            duration_days=spec.days,
            offers=(OfferCost(per_use, point(now), None, "giảm giá combo"),),
            evidence=facts.evidence,
        )
    moving = (facts.reach.p10, facts.reach.p50, facts.reach.p90)
    units = facts.reach_units
    # the lift is relative to the base it multiplies (the products' GMV ÷ orders), so ΔGMV =
    # reaching orders × units added × đơn giá
    denom = facts.base_aov or facts.aov_now
    aov = Band(*(m * units * facts.unit_price / denom for m in moving))
    use = Band(*(clamp01(facts.use_share_now + m) for m in moving))
    return OptionInput(
        kind="bundle_deal",
        label=label,
        drivers=(
            DriverEffect("aov", ALL_SOURCES, facts.reach_basis, lift=aov),
            DriverEffect("ctor", ALL_SOURCES, "prior", lift=band3(common.CTOR_VISIBLE_OFFER)),
        ),
        duration_days=spec.days,
        offers=(OfferCost(per_use, use, None, "giảm giá combo"),),
        evidence=facts.evidence,
    )


def listing_combo_option(spec: sp.ListingComboSpec, facts: ListingComboFacts) -> OptionInput:
    return _listing_combo(_label(spec, spec.title), facts)


def new_listing_option(row: NewComboListing, facts: ListingComboFacts) -> OptionInput:
    """A combo builder row (multi-pack or bundle) as a new combo listing (ADR-122 d.7, E3)."""
    return _listing_combo(row.label, facts)


def _listing_combo(label: str, facts: ListingComboFacts) -> OptionInput:
    """Orders already holding those quantities switch (AOV / lợi nhuận mỗi đơn change, Δ Đơn 0);
    extra orders only for a pack size the shop does not sell today, from the matching
    variation's measured rates (E3); no pack evidence -> Δ Đơn "+0 · chưa có dữ liệu cho quy cách
    này" beside the switching effect, and with no switching basket either the option is "chưa ước
    tính được" (P99: never an all-+0 estimate)."""
    drivers: list[DriverEffect] = []
    note: str | None = None
    if facts.aov_now:
        # a combo not cheaper than what those buyers pay today gives them no reason to switch
        gap = min(ZERO, facts.new_price - facts.value_now)
        delta = facts.switch_share * gap
        drivers.append(
            DriverEffect(
                "aov",
                ALL_SOURCES,
                "measured",
                lift=point(_rel(delta, facts.base_aov or facts.aov_now)),
            )
        )
    pack = facts.pack
    if facts.pack_sold_today:
        # E3: a pack size the shop already sells: its buyers switch, no extra orders
        note = common.NOTE_PACK_SOLD
    elif pack is not None and pack.window_days > 0:
        views = pack.views * Decimal(DEFAULT_HORIZON_DAYS) / Decimal(pack.window_days)
        drivers.append(
            DriverEffect(
                "views",
                CARD_SOURCES,
                "measured",
                added=AddedTraffic(
                    point(views), pack.ctr, pack.ctor, pack.aov, point(ONE), pack.profit_per_order
                ),
            )
        )
    else:
        note = common.NOTE_NO_PACK_EVIDENCE
        if not facts.switch_share or not facts.aov_now:
            # P99: no pack evidence and no basket that would switch: nothing is measured, so the
            # option is "chưa ước tính được" (never a +0 passed off as an estimate)
            drivers = [
                DriverEffect(
                    "views",
                    CARD_SOURCES,
                    "not_estimable",
                    note=common.NOTE_NO_PACK_EVIDENCE,
                )
            ]
            note = None  # the driver's note says it once
    if not drivers:
        drivers.append(DriverEffect("aov", ALL_SOURCES, "not_estimable", note=note))
    return OptionInput(
        kind="listing_combo",
        label=label,
        drivers=tuple(drivers),
        duration_days=None,
        profit_per_order_after=facts.profit_per_order_after,
        note=note,
    )


# -- price family, listing, basket, gift (d.10) --------------------------------------------------


def _price_days(spec: sp.VersionSpec) -> int | None:
    if isinstance(spec, sp.FlashSaleSpec):
        return max(1, math.ceil(spec.slot_hours / common.HOURS_PER_DAY))
    if isinstance(spec, sp.ProductDiscountSpec):
        return spec.days
    return None


def price_option(
    spec: sp.PriceSpec | sp.ProductDiscountSpec | sp.FlashSaleSpec, facts: PriceFacts
) -> OptionInput:
    """CTOR (the orders response, product history > shop > prior) + AOV (the price factor is
    certain arithmetic). ``profit_per_order_after`` carries the price effect on profit; the engine
    then moves GMV only through the AOV driver, so the price effect counts once.

    The engine runs on the product's whole funnel, so every effect is scaled to the orders the
    change reaches: the priced variations' buyers (``facts.coverage``; the price factor and the
    per-order profit change are already spread over the product's orders) and, for a promotion,
    the part of its days the promo price lasts (``_promo_reach``: Số lượng sản phẩm khuyến mãi, a
    Flash Sale slot's hours)."""
    reach, cap_orders = _promo_reach(spec, facts)
    aov_lift = (facts.price_factor - ONE) * reach
    ctor_band = facts.ctor.band
    ctor_scale = reach * facts.coverage
    if ctor_scale < ONE:
        ctor_band = Band(
            ctor_band.p10 * ctor_scale, ctor_band.p50 * ctor_scale, ctor_band.p90 * ctor_scale
        )
    ppo_after = facts.profit_per_order_after
    if (
        reach < ONE
        and spec.kind != "product_discount"
        and ppo_after is not None
        and facts.profit_per_order is not None
    ):
        # a Flash Sale slot: the lower price holds for its hours only (the programme's own cost
        # is capped through its offer below)
        ppo_after = facts.profit_per_order + (ppo_after - facts.profit_per_order) * reach
    offers: tuple[OfferCost, ...] = ()
    cost = facts.discount_per_order
    if spec.kind == "product_discount" and cost is not None and cost > 0:
        # P100 wave 2 (B.14): the discount is a cost inside the OptionResult, like the combo's --
        # given on every order after the change that holds a discounted variation (today's
        # buyers included, they get it too). It leaves the per-order profit so it counts once;
        # ROI and break-even read it. The promo quantity caps the orders that get it (owner
        # 2026-11-12).
        offers = (OfferCost(cost, point(facts.coverage), cap_orders, "giảm giá chương trình"),)
        if ppo_after is not None:
            ppo_after = ppo_after + cost * facts.coverage
    cut = facts.flash_cut_per_order
    if isinstance(spec, sp.FlashSaleSpec) and cut is not None and cut > 0:
        # owner #98: cost = Σ variations (today's price − flash price) x the units expected in
        # the slot: the engine's after-orders x the priced variations' share x the slot's hours
        # share, never more than the slot's units (``cap_orders`` = units ÷ units per order).
        # The gross cut moves out of the per-order profit into the offer (it counts once; the
        # fees the lower price saves stay in the profit per order).
        slot_days = _price_days(spec) or 1
        hours_share = min(ONE, Decimal(spec.slot_hours) / Decimal(common.HOURS_PER_DAY * slot_days))
        offers = (
            OfferCost(cut, point(facts.coverage * hours_share), cap_orders, "giảm giá Flash Sale"),
        )
        if ppo_after is not None:
            ppo_after = ppo_after + cut * facts.coverage * reach
    kind = {"price": "price", "product_discount": "product_discount", "flash_sale": "flash_sale"}[
        spec.kind
    ]
    return OptionInput(
        kind=kind,
        label=_label(
            spec,
            {"price": "Đổi giá", "product_discount": "Chương Trình Của Shop"}.get(
                spec.kind, "Flash Sale"
            ),
        ),
        drivers=(
            DriverEffect("ctor", ALL_SOURCES, facts.ctor.basis, lift=ctor_band),
            DriverEffect("aov", ALL_SOURCES, "measured", lift=point(aov_lift)),
        ),
        duration_days=_price_days(spec),
        offers=offers,
        profit_per_order_after=ppo_after,
        note=_promo_note(spec, cap_orders) if reach < ONE else None,
    )


def _promo_reach(
    spec: sp.PriceSpec | sp.ProductDiscountSpec | sp.FlashSaleSpec, facts: PriceFacts
) -> tuple[Decimal, Decimal | None]:
    """The share of the option's days the promo price lasts, and the cap in orders.

    * Chương Trình Của Shop (P100 wave 2, owner 2026-11-12): "Số lượng sản phẩm khuyến mãi" caps
      the discounted units: the discount cost stops at the cap and the lift only runs while the
      promo price lasts. No quantity = 1, None.
    * Flash Sale: the slot sells for its hours only (``slot_hours`` of the
      ``ceil(hours / 24)`` days the result covers), at most its ``units`` -- the same share the
      evaluator's ``_slot_share`` gives the money layer (prod 2026-11-15: a 2-hour slot was priced
      as a whole day of discounted orders)."""
    upo = facts.units_per_order if facts.units_per_order and facts.units_per_order > 0 else ONE
    opd = facts.orders_per_day if facts.orders_per_day and facts.orders_per_day > 0 else None
    if isinstance(spec, sp.FlashSaleSpec):
        slot_days = _price_days(spec) or 1
        hours = Decimal(spec.slot_hours)
        cap = Decimal(spec.units) / upo
        time_share = min(ONE, hours / Decimal(common.HOURS_PER_DAY * slot_days))
        if opd is None:
            return time_share, cap
        slot_orders = min(opd * hours / Decimal(common.HOURS_PER_DAY), cap)
        return min(ONE, slot_orders / (opd * Decimal(slot_days))), cap
    if not isinstance(spec, sp.ProductDiscountSpec) or spec.promo_qty is None:
        return ONE, None
    cap_orders = Decimal(spec.promo_qty) / upo
    days = spec.days
    if not days or opd is None:
        return ONE, cap_orders
    expected = opd * Decimal(days)
    return min(ONE, cap_orders / expected), cap_orders


def _promo_note(
    spec: sp.PriceSpec | sp.ProductDiscountSpec | sp.FlashSaleSpec, cap: Decimal | None
) -> str | None:
    if not isinstance(spec, sp.ProductDiscountSpec) or cap is None:
        return None
    return (
        f"Số lượng sản phẩm khuyến mãi ({spec.promo_qty}) hết sau khoảng {int(cap)} đơn: "
        "Chỉ tính phần thời gian còn giá khuyến mãi."
    )


#: kind -> (change_kind, label, lead driver + sources, co-driver + sources, aov kind?)
_Lever = tuple[Driver, tuple[Source, ...]]
_SIMPLE: dict[str, tuple[str, str, _Lever, _Lever | None]] = {
    "title": ("title", "Tiêu đề", ("views", CARD_SOURCES), ("ctr", CARD_SOURCES)),
    "cover_image": ("cover_image", "Ảnh bìa", ("ctr", CARD_SOURCES), None),
    "price_display": ("price_display", "Hiển thị giá", ("ctr", CARD_SOURCES), None),
    "description_first_line": (
        "description_first_line",
        "Dòng đầu mô tả",
        ("ctor", ALL_SOURCES),
        None,
    ),
    "listing_hide": ("listing_hide", "Ẩn sản phẩm", ("views", ALL_SOURCES), None),
    "listing_relist": ("listing_relist", "Đăng lại sản phẩm", ("views", ALL_SOURCES), None),
    "add_on": ("add_on", "Mua Kèm Deal Sốc", ("aov", ALL_SOURCES), None),
    "variation_set": (
        "variation_set",
        "Phân loại hàng",
        ("aov", ALL_SOURCES),
        ("ctor", ALL_SOURCES),
    ),
    "gift": ("gift", "Mua Để Nhận Quà", ("ctor", ALL_SOURCES), None),
}


def simple_option(spec: sp.VersionSpec, facts: SimpleFacts) -> OptionInput:
    """Title / keywords (views + CTR on Thẻ sản phẩm), cover / price display (CTR), description
    first line (CTOR), hide / relist (views), basket (AOV, + CTOR for a variation set), gift
    (CTOR). Evidence for the lead driver comes in ``facts``; a second driver takes
    ``CO_DRIVER_SHARE`` of it, tagged "prior"."""
    try:
        change_kind, label, lead, co = _SIMPLE[spec.kind]
    except KeyError:
        raise FamilyRefused("kind_not_supported") from None
    drivers: list[DriverEffect] = []
    lead_metric = lead[0]
    if spec.kind == "listing_hide":
        # hiding a listing takes away all of its views: the loss is its own last 30 days
        drivers.append(DriverEffect("views", lead[1], "product_history", lift=point(-ONE)))
    elif lead_metric == "aov" and facts.aov is not None:
        drivers.append(DriverEffect("aov", lead[1], "measured", lift=facts.aov))
    else:
        drivers.append(DriverEffect(lead_metric, lead[1], facts.lead.basis, lift=facts.lead.band))
    if co is not None:
        drivers.append(
            DriverEffect(
                co[0],
                co[1],
                "prior",
                lift=scaled(facts.lead.band, common.CO_DRIVER_SHARE),
            )
        )
    return OptionInput(
        kind=change_kind,
        label=_label(spec, label),
        drivers=tuple(drivers),
        duration_days=getattr(spec, "days", None) if spec.kind in ("add_on", "gift") else None,
        offers=facts.offers,
        profit_per_order_after=facts.profit_per_order_after,
    )


# -- ads, new campaign (d.8) ---------------------------------------------------------------------


def ads_option(setup: AdsNewCampaign, facts: AdsFacts) -> OptionInput:
    """Driver ``views`` on the ad share of Thẻ sản phẩm: bought clicks = new money ÷ the measured
    CPM x 1000 x CTR (the products' past campaigns, else the same ad type shop-wide), then the
    chosen products' OWN conversion and order value (F1, owner #281 / #282; ``measure.own_rates``).
    New money = the expected spend minus what the products spend on ads today over the same days
    (F2, owner #283; an unknown current spend refuses the version). Owner #121: every ad order
    counts (Δ profit = orders × profit per order − new money), no incrementality share. A ROAS
    target spends the share of the budget Shopee spent at the targets the shop used (between them
    interpolated, outside them extrapolated with a wider band). The range is only the history's
    spread: the spend band and the CPM band (``OptionInput.ends``). No ad history, or a product
    without an own conversion -> ``not_estimable`` with the cost."""
    current = facts.current_spend
    if current is None:
        raise FamilyRefused("ads_spend_unknown", common.NOTE_ADS_SPEND_UNKNOWN)
    days = setup.days
    budget = setup.daily_budget * days
    notes: list[str] = []
    spend = budget
    spend_band = point(budget)
    if setup.roas_target is not None:
        points = measure.target_points(facts.campaign_days) or measure.campaign_points(
            facts.campaigns
        )
        fit = measure.fit_target(points, setup.roas_target)
        if fit is None or fit.utilisation is None:
            notes.append(
                "Chưa có lịch sử ở ROAS mục tiêu tương tự: chi phí tính theo ngân sách tối đa."
            )
        else:
            spend_band = scaled(fit.utilisation, budget)
            spend = spend_band.p50
            if fit.basis == "extrapolated":
                notes.append(
                    "Ngoài các ROAS mục tiêu shop đã chạy: chi tiêu ngoại suy, khoảng rộng hơn."
                )
    rates = measure.ad_rates(facts.campaigns, setup.item_ids, setup.ad_type)
    label = setup.label or "Quảng cáo Hiển thị Sản phẩm"
    own = measure.own_rates(setup.item_ids, facts.own)
    blocked: str | None = None
    if rates is None or rates.ctr is None:
        blocked = common.NOTE_ADS_NO_HISTORY
    elif isinstance(own, str):
        blocked = own
    if rates is None or rates.ctr is None or isinstance(own, str):
        return OptionInput(
            kind="ads_new_campaign",
            label=label,
            drivers=(DriverEffect("views", CARD_SOURCES, "not_estimable", note=blocked),),
            duration_days=days,
            fixed_cost=spend - current,
            campaign_spend=spend,
            note=" ".join(notes) or None,
            blocking_note=blocked,
        )

    def views_of(money: Decimal, cpm: Decimal) -> Decimal:
        return money / cpm * 1000

    # the cheapest / dearest CPM of the history at the low / high spend
    ends = tuple(
        BoundEnd(views_of(money - current, cpm), money - current)
        for money in (spend_band.p10, spend_band.p90)
        for cpm in (rates.cpm_high, rates.cpm_low)
    )
    basis: Basis = "measured" if rates.scope == "product" else "shop"
    if rates.scope != "product":
        notes.append("Tỉ lệ quảng cáo lấy từ các chiến dịch cùng loại của shop.")
    return OptionInput(
        kind="ads_new_campaign",
        label=label,
        drivers=(
            DriverEffect(
                "views",
                CARD_SOURCES,
                basis,
                added=AddedTraffic(
                    point(views_of(spend - current, rates.cpm_mid)),
                    rates.ctr,
                    own.ctor,
                    own.aov,
                    point(Decimal(1)),
                    own.profit_per_order,
                    signed=current > 0,
                ),
            ),
        ),
        duration_days=days,
        fixed_cost=spend - current,
        campaign_spend=spend,
        note=" ".join(notes) or None,
        ends=ends,
    )


# -- affiliate / KOL (d.9) -----------------------------------------------------------------------


def affiliate_option(plan: AffiliatePlan, facts: KolFacts) -> OptionInput:
    """Per chosen KOL × product the KOL's own views / CTR / CTOR / AOV on ``lien_ket`` (summed
    into one added traffic, rates weighted by clicks / orders). Extra share measured only; any
    chosen non-cashback KOL without it makes the option ``not_estimable``. Cost is exact:
    commission % × the KOL's GMV (or the fixed fee) + samples (qty × (giá vốn + đóng gói) +
    shipping). Cashback / coupon affiliates carry extra share 0 and never get samples."""
    days = plan.duration_days or DEFAULT_HORIZON_DAYS
    cost = ZERO
    notes: list[str] = []
    views = clicks = orders = gmv = ZERO
    views_known = True
    extra_orders = ZERO
    unmeasured: list[str] = []
    #: F3: each non-cashback KOL's extra share and the level it was read on (own -> shop)
    shares: list[Band] = []
    levels: list[EvidenceLevel] = []
    for kol in plan.kols:
        rates = facts.rates.get(kol.kol_key)
        cashback = measure.is_cashback(kol.handle, facts.extra_cashback_names)
        if cashback:
            notes.append(f"{kol.handle}: {common.CASHBACK_LABEL}.")
        if rates is not None and rates.days > 0:
            k = Decimal(days) / Decimal(rates.days)
            if kol.commission_pct is not None:
                cost += kol.commission_pct / 100 * rates.gmv * k
            if rates.views is None:
                views_known = False
            else:
                views += rates.views * k
            clicks += rates.clicks * k
            orders += rates.orders * k
            gmv += rates.gmv * k
            share: Band | None = Band(ZERO, ZERO, ZERO)
            if not cashback:
                share, level = evidence.kol_share(facts, kol.kol_key, facts.extra_cashback_names)
                levels.append(level)
                if share is not None:
                    shares.append(share)
            if share is None:
                unmeasured.append(kol.handle)
            else:
                extra_orders += rates.orders * k * share.p50
        else:
            unmeasured.append(kol.handle)
            views_known = False
        cost += kol.fixed_fee
        if kol.sample_qty > 0 and cashback:
            notes.append(f"{kol.handle}: không gửi mẫu cho {common.CASHBACK_LABEL}.")
        elif kol.sample_qty > 0 and kol.sample_item_id is not None:
            unit = facts.sample_unit_cost.get(kol.sample_item_id, ZERO)
            cost += Decimal(kol.sample_qty) * unit + kol.sample_ship_fee
        elif kol.sample_qty > 0:
            unit = sum((facts.sample_unit_cost.get(i, ZERO) for i in kol.item_ids), ZERO) / max(
                1, len(kol.item_ids)
            )
            cost += Decimal(kol.sample_qty) * unit + kol.sample_ship_fee
    label = plan.label or "Gửi mẫu / hoa hồng KOL"
    ctr = None if not views_known or views <= 0 else rr.ctr(clicks, views)
    ctor = None if clicks <= 0 else rr.ctor(orders, clicks)
    aov = None if orders <= 0 else rr.aov(gmv, orders)
    if unmeasured or ctr is None or ctor is None or aov is None:
        added = None
        if ctr and ctor and aov:
            added = AddedTraffic(point(ZERO), ctr, ctor, aov, point(ZERO), facts.profit_per_order)
        return OptionInput(
            kind="affiliate_sample",
            label=label,
            drivers=(
                DriverEffect(
                    "views",
                    ("lien_ket",),
                    "not_estimable",
                    added=added,
                    note=common.NOTE_KOL_NOT_ESTIMABLE,
                ),
            ),
            duration_days=plan.duration_days,
            fixed_cost=cost,
            note=" ".join(notes) or None,
            evidence=tuple(levels),
        )
    own_orders = views * ctr * ctor
    share_mid = clamp01(extra_orders / own_orders) if own_orders > 0 else ZERO
    # spread: the engine draws the share from a band; use the weakest measured KOL spread
    spread_lo = min((b.p10 / b.p50 if b.p50 > 0 else ONE for b in shares), default=ONE)
    spread_hi = max((b.p90 / b.p50 if b.p50 > 0 else ONE for b in shares), default=ONE)
    basis: Basis = "measured" if all(e.level == "product" for e in levels) else "shop"
    return OptionInput(
        kind="affiliate_sample",
        label=label,
        drivers=(
            DriverEffect(
                "views",
                ("lien_ket",),
                basis,
                added=AddedTraffic(
                    point(views),
                    ctr,
                    ctor,
                    aov,
                    Band(
                        clamp01(share_mid * spread_lo),
                        share_mid,
                        clamp01(share_mid * spread_hi),
                    ),
                    facts.profit_per_order,
                ),
            ),
        ),
        duration_days=plan.duration_days,
        fixed_cost=cost,
        note=" ".join(notes) or None,
        evidence=tuple(levels),
    )


# -- affiliate commission of a product, no KOL chosen (P99, d.9) -------------------------------

NOTE_NO_AFFILIATE_ORDERS = (
    "Chưa có đơn Liên kết trong {days} ngày: hoa hồng chỉ phát sinh khi có đơn."
)


def affiliate_rate_option(spec: sp.AffiliateSpec, facts: AffiliateRateFacts) -> OptionInput:
    """A commission rate on one product (the builder's Liên kết tab). Extra orders are measured
    only (d.9), so the result is cost and break-even only ("chưa ước tính được — đo sau lần gửi
    mẫu đầu"). Cost is exact: commission % × the product's expected Liên kết GMV (its window GMV
    scaled to the 30-day horizon) + the samples (qty × (giá vốn + đóng gói) + shipping)."""
    days = DEFAULT_HORIZON_DAYS
    rate = Decimal(str(spec.commission_pct)) / 100
    gmv = (
        facts.affiliate_gmv * Decimal(days) / Decimal(facts.window_days)
        if facts.window_days > 0
        else ZERO
    )
    cost = rate * gmv + (facts.sample_cost or ZERO)
    notes: list[str] = []
    no_orders: str | None = None
    if facts.affiliate_gmv <= 0:
        no_orders = NOTE_NO_AFFILIATE_ORDERS.format(days=facts.window_days)
        notes.append(no_orders)
    if facts.sample_qty > 0 and facts.sample_cost is None:
        notes.append("Chi phí mẫu chưa tính: thiếu giá vốn.")
    return OptionInput(
        kind="affiliate_target_campaign" if spec.target_campaign else "affiliate_commission",
        label=_label(spec, "Liên kết"),
        drivers=(
            DriverEffect(
                "views", ("lien_ket",), "not_estimable", note=common.NOTE_KOL_NOT_ESTIMABLE
            ),
        ),
        duration_days=None,
        fixed_cost=cost,
        note=" ".join(notes) or None,
        blocking_note=no_orders,
    )
