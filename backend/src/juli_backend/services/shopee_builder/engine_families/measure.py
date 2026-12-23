"""Measurements for Ads and Affiliate (ADR-122 d.8, d.9): small pure helpers over the shop's own
history. Ads and Affiliate never take a general prior: when a number cannot be measured the helper
returns ``None`` and the family says "chưa ước tính được"."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Literal

from juli_backend.core.money import ONE, ZERO, rate_div
from juli_backend.services.metrics.compute import required_ratio
from juli_backend.services.shopee_analytics.forecast_base import MIN_EVENTS
from juli_backend.services.shopee_builder.engine.contract import Band
from juli_backend.services.shopee_builder.engine_families import common
from juli_backend.services.shopee_profit import registry_ratios as rr

if TYPE_CHECKING:  # ``facts`` imports this module's history types
    from juli_backend.services.shopee_builder.engine_families.facts import OwnProduct


# -- ads: CPM, ad funnel rates, spend a ROAS target lets Shopee use ------------------------------


@dataclass(frozen=True)
class AdCampaignHist:
    """One past campaign over its run: totals in the window (``ads_campaign_daily`` / settings)."""

    key: str
    item_ids: frozenset[str]
    ad_type: str
    spend: Decimal
    impressions: Decimal
    clicks: Decimal
    direct_orders: Decimal
    direct_gmv: Decimal
    days: int = 0
    daily_budget: Decimal | None = None
    roas_target: Decimal | None = None
    #: P100 B.15: Shopee's ad GMV (placed orders, all attributed), for "ROAS Shopee"
    gmv: Decimal | None = None
    #: owner #124 Q8: Shopee's ad orders (all attributed), shown beside our own
    orders_all: Decimal | None = None


@dataclass(frozen=True)
class AdRates:
    """Rates of the ad traffic: CPM band (đ per 1.000 impressions, low = cheapest), CTR, CTOR
    (direct orders ÷ clicks), AOV (direct GMV ÷ direct orders); ``scope`` says which history."""

    cpm_low: Decimal
    cpm_mid: Decimal
    cpm_high: Decimal
    ctr: Decimal | None
    ctor: Decimal | None
    aov: Decimal | None
    scope: str  # "product" | "shop_ad_type"
    campaigns: int


def ad_rates(
    campaigns: Iterable[AdCampaignHist], item_ids: Sequence[str], ad_type: str
) -> AdRates | None:
    """The product's past campaigns first, else the same ad type shop-wide (d.8). ``None`` = no
    campaign with impressions in either."""
    pool = [c for c in campaigns if c.impressions > 0 and c.spend > 0]
    wanted = set(item_ids)
    own = [c for c in pool if c.item_ids & wanted]
    scope = "product"
    chosen = own
    if not chosen:
        chosen = [c for c in pool if c.ad_type == ad_type]
        scope = "shop_ad_type"
    if not chosen:
        return None
    cpms = sorted(c.spend / c.impressions * 1000 for c in chosen)
    imp = sum((c.impressions for c in chosen), ZERO)
    clicks = sum((c.clicks for c in chosen), ZERO)
    orders = sum((c.direct_orders for c in chosen), ZERO)
    gmv = sum((c.direct_gmv for c in chosen), ZERO)
    spend = sum((c.spend for c in chosen), ZERO)
    return AdRates(
        cpms[0],
        spend / imp * 1000,
        cpms[-1],
        rr.ctr(clicks, imp),
        rr.ctor(orders, clicks),
        rr.aov(gmv, orders),
        scope,
        len(chosen),
    )


def spend_utilisation(
    campaigns: Iterable[AdCampaignHist], roas_target: Decimal, tolerance: Decimal = Decimal("0.5")
) -> Decimal | None:
    """Share of the daily budget Shopee actually spent at a similar ROAS target, from history
    (d.8: "the spend a ROAS target lets Shopee use"). ``None`` = no campaign at a similar target."""
    spent = budget = ZERO
    for c in campaigns:
        if (
            c.roas_target is None
            or c.daily_budget is None
            or c.days <= 0
            or abs(c.roas_target - roas_target) > tolerance
        ):
            continue
        spent += c.spend
        budget += c.daily_budget * c.days
    ratio = rate_div(spent, budget)
    return None if ratio is None else common.clamp01(ratio)


def spend_utilisation_system(campaigns: Iterable[AdCampaignHist]) -> Decimal | None:
    """Share of the daily budget Shopee spent on campaigns whose ROAS Shopee optimises itself
    (no target); ``None`` = no such campaign with a daily budget."""
    spent = budget = ZERO
    for c in campaigns:
        if c.roas_target is not None or c.daily_budget is None or c.days <= 0:
            continue
        spent += c.spend
        budget += c.daily_budget * c.days
    ratio = rate_div(spent, budget)
    return None if ratio is None else common.clamp01(ratio)


# -- new ads: the products' own conversion (F1 / F3 / F4, owner #281, #282, #289) ----------------


@dataclass(frozen=True)
class OwnRates:
    """The conversion bought clicks get: own orders ÷ own clicks, own GMV ÷ own orders, and the
    contribution of one such order (``None`` = a rate is unknown)."""

    ctor: Decimal
    aov: Decimal
    profit_per_order: Decimal | None


def _own_gap(p: OwnProduct | None) -> str | None:
    """Why one product has no own conversion: its blocking note, else ``None``."""
    c = None if p is None else p.conversion
    if c is None or c.days <= 0:
        return common.NOTE_ADS_NO_CLICKS
    if c.orders < MIN_EVENTS:
        return common.NOTE_ADS_FEW_ORDERS
    if c.orders > c.clicks:  # F4: never a figure from a conversion over 100 %
        return common.NOTE_ADS_CONVERSION_OVER
    return None


def own_rates(item_ids: Sequence[str], own: Mapping[str, OwnProduct]) -> OwnRates | str:
    """Every chosen product must pass (F3), else the first failing product's note. Several
    products: the bought clicks split by each product's own clicks per day (days with a click
    count), so orders = clicks x Σ orders a day ÷ Σ clicks a day, the order value is weighted by
    orders a day and each product's orders carry its own rate x its own order value."""
    products: list[OwnProduct] = []
    for item in dict.fromkeys(item_ids):
        p = own.get(item)
        gap = _own_gap(p)
        if gap is not None or p is None:
            return gap or common.NOTE_ADS_NO_CLICKS
        products.append(p)
    if not products:
        return common.NOTE_ADS_NO_CLICKS

    def a_day(p: OwnProduct, value: Decimal) -> Decimal:
        # one product: its own sums, so its rates are exact; several: per day, then added
        return value if len(products) == 1 else value / p.conversion.days

    orders = sum((a_day(p, p.conversion.orders) for p in products), ZERO)
    clicks = sum((a_day(p, p.conversion.clicks) for p in products), ZERO)
    gmv = sum((a_day(p, p.conversion.gmv) for p in products), ZERO)
    kept: Decimal | None = ZERO
    for p in products:
        rate = p.contribution_rate
        kept = None if rate is None or kept is None else kept + rate * a_day(p, p.conversion.gmv)
    why = "_own_gap passes only products with orders >= MIN_EVENTS and clicks >= orders"
    return OwnRates(
        required_ratio("ctor", why, orders=orders, clicks=clicks),
        required_ratio("aov", why, gmv=gmv, orders=orders),
        None if kept is None else kept / orders,
    )


# -- ads edits (P100 B.15): is the campaign held back by its daily budget? -----------------------

#: A day that spent at least this share of its daily budget was capped by the budget.
CAPPED_SHARE = Decimal("0.95")


@dataclass(frozen=True)
class CampaignDay:
    """One day of a running campaign (``ads_campaign_daily``): its spend and that day's budget
    (``None`` = không giới hạn). F6: the day's own-product ad GMV (direct GMV, owner #121) and ROAS
    target, and whether that
    target is the day's own (``target_reliable``: the row was read on the day or the day after;
    the Connector stores the setting it sees at READ time, so a day read later carries a later
    target and is left out of the target history)."""

    spend: Decimal
    daily_budget: Decimal | None
    roas_target: Decimal | None = None
    gmv: Decimal | None = None
    target_reliable: bool = False


@dataclass(frozen=True)
class BudgetState:
    """How the campaign spends against its budget: ``rate`` = spend per running day today;
    ``capped`` = it spends (nearly) its whole budget on most days; ``uncapped_rate`` = its mean
    spend on the days the budget did not hold it back (None = too few such days)."""

    rate: Decimal
    capped: bool
    uncapped_rate: Decimal | None
    running_days: int


def budget_state(
    spend: Decimal, window_days: int, budget: Decimal | None, days: Sequence[CampaignDay] = ()
) -> BudgetState | None:
    """From the campaign's own days when the Connector posted them, else from the window's total
    against today's budget. ``None`` = the campaign spent nothing in the window."""
    running = [d for d in days if d.spend > 0]
    if running:
        n = len(running)
        # the same day rows on both sides (C2): ``spend`` may hold days the Connector did not read
        rate = sum((d.spend for d in running), ZERO) / n
        capped_days = [
            d for d in running if d.daily_budget and d.spend >= CAPPED_SHARE * d.daily_budget
        ]
        free = [d for d in running if d not in capped_days]
        free_rate = (
            sum((d.spend for d in free), ZERO) / len(free)
            if len(free) >= common.MIN_MEASURE_DAYS
            else None
        )
        capped = 2 * len(capped_days) >= n
        if free_rate is None and not capped:
            free_rate = rate  # held back on a few days only: today's rate is its own rate
        return BudgetState(rate, capped, free_rate, n)
    if spend <= 0 or window_days <= 0:
        return None
    rate = spend / window_days
    capped = budget is not None and budget > 0 and rate >= CAPPED_SHARE * budget
    return BudgetState(rate, capped, None if capped else rate, window_days)


# -- F6 (owner #92): spend and ROAS between the ROAS targets a campaign actually used ----------

TargetBasis = Literal["measured", "interpolated", "extrapolated"]
#: Two targets closer than this are the same target.
SAME_TARGET = Decimal("0.05")


@dataclass(frozen=True)
class TargetPoint:
    """One ROAS target the campaign (or the shop) ran at: the share of the daily budget Shopee
    spent (``utilisation``; None = no budget), spend per running day and own-product ROAS (direct
    GMV ÷ spend; None = GMV not read) over ``days`` days."""

    target: Decimal
    days: int
    spend_per_day: Decimal
    utilisation: Decimal | None
    roas: Decimal | None


@dataclass(frozen=True)
class TargetFit:
    """Spend share, spend per day and ROAS at an asked target: P10 / P50 / P90 bands.
    ``basis``: measured (a used target), interpolated (between two used targets) or
    extrapolated (outside them: a wider band); ``used`` = the targets it stands on."""

    utilisation: Band | None
    spend_per_day: Band
    roas: Band | None
    basis: TargetBasis
    used: tuple[Decimal, ...]


def target_points(days: Sequence[CampaignDay]) -> tuple[TargetPoint, ...]:
    """The campaign's own targets from its reliable days (fault 3: a day read later than the day
    after is not that day's target); ordered by target."""
    groups: dict[Decimal, list[CampaignDay]] = {}
    for d in days:
        if not d.target_reliable or d.roas_target is None or d.roas_target <= 0:
            continue
        key = next((t for t in groups if abs(t - d.roas_target) < SAME_TARGET), d.roas_target)
        groups.setdefault(key, []).append(d)
    out = []
    for t, ds in groups.items():
        spend = sum((d.spend for d in ds), ZERO)
        budgeted = [d for d in ds if d.daily_budget is not None and d.daily_budget > 0]
        budget = sum((d.daily_budget or ZERO for d in budgeted), ZERO)
        spent_b = sum((d.spend for d in budgeted), ZERO)
        gmv_known = all(d.gmv is not None for d in ds)
        gmv = sum((d.gmv or ZERO for d in ds), ZERO)
        out.append(
            TargetPoint(
                t,
                len(ds),
                spend / len(ds),
                None if budget <= 0 else common.clamp01(spent_b / budget),
                gmv / spend if gmv_known and spend > 0 else None,
            )
        )
    return tuple(sorted(out, key=lambda p: p.target))


def campaign_points(campaigns: Iterable[AdCampaignHist]) -> tuple[TargetPoint, ...]:
    """The shop's campaigns each at its current target over the window (a campaign whose target
    changed in the window mixes targets: used only when no reliable day history exists)."""
    groups: dict[Decimal, list[AdCampaignHist]] = {}
    for c in campaigns:
        if c.roas_target is None or c.roas_target <= 0 or c.days <= 0:
            continue
        key = next((t for t in groups if abs(t - c.roas_target) < SAME_TARGET), c.roas_target)
        groups.setdefault(key, []).append(c)
    out = []
    for t, cs in groups.items():
        days = sum(c.days for c in cs)
        spend = sum((c.spend for c in cs), ZERO)
        budgeted = [c for c in cs if c.daily_budget is not None and c.daily_budget > 0]
        budget = sum(((c.daily_budget or ZERO) * c.days for c in budgeted), ZERO)
        spent_b = sum((c.spend for c in budgeted), ZERO)
        gmv_known = all(c.gmv is not None for c in cs)
        gmv = sum((c.gmv or ZERO for c in cs), ZERO)
        out.append(
            TargetPoint(
                t,
                days,
                spend / days,
                None if budget <= 0 else common.clamp01(spent_b / budget),
                gmv / spend if gmv_known and spend > 0 else None,
            )
        )
    return tuple(sorted(out, key=lambda p: p.target))


def _lerp(a: Decimal, b: Decimal, w: Decimal) -> Decimal:
    return a + (b - a) * w


def _span(values: Sequence[Decimal], mid: Decimal, widen: Decimal, top: Decimal | None) -> Band:
    lo = min(*values, mid) * (1 - widen)
    hi = max(*values, mid) * (1 + widen)
    if top is not None:
        hi, mid = min(hi, top), min(mid, top)
    return Band(max(ZERO, lo), max(ZERO, mid), max(ZERO, hi))


def fit_target(points: Sequence[TargetPoint], asked: Decimal) -> TargetFit | None:
    """Spend and ROAS at ``asked`` from the targets used (``None`` = no target used at all).

    * a used target (within ``SAME_TARGET``): its own figures, the band = that point;
    * between two used targets: linear between the two neighbours, the band = the neighbours'
      span;
    * outside: the slope of the two nearest used targets (flat with one), the band widened by
      the relative distance to the nearest used target (``|asked − edge| ÷ edge``, at most 100 %):
      labelled ``extrapolated``, never "no forecast"."""
    pts = sorted(points, key=lambda p: p.target)
    if not pts:
        return None
    used = tuple(p.target for p in pts)

    def field_of(get: Callable[[TargetPoint], Decimal | None], top: Decimal | None) -> Band | None:
        vals: list[tuple[Decimal, Decimal]] = []
        for p in pts:
            v = get(p)
            if v is not None:
                vals.append((p.target, v))
        if not vals:
            return None
        exact = [v for t, v in vals if abs(t - asked) < SAME_TARGET]
        if exact:
            return common.point(exact[0])
        below = [(t, v) for t, v in vals if t < asked]
        above = [(t, v) for t, v in vals if t > asked]
        if below and above:
            (t0, v0), (t1, v1) = below[-1], above[0]
            mid = _lerp(v0, v1, (asked - t0) / (t1 - t0))
            return _span([v0, v1], mid, ZERO, top)
        near = vals[-2:] if not above else vals[:2]
        edge_t, edge_v = vals[-1] if not above else vals[0]
        if len(near) == 2 and near[1][0] != near[0][0]:
            (t0, v0), (t1, v1) = near
            mid = v0 + (v1 - v0) * (asked - t0) / (t1 - t0)
        else:
            mid = edge_v
        widen = min(Decimal(1), abs(asked - edge_t) / edge_t)
        return _span([edge_v], max(ZERO, mid), widen, top)

    spend = field_of(lambda p: p.spend_per_day, None)
    assert spend is not None  # every point has a spend per day
    exact = any(abs(t - asked) < SAME_TARGET for t in used)
    inside = used[0] < asked < used[-1]
    basis: TargetBasis = "measured" if exact else ("interpolated" if inside else "extrapolated")
    return TargetFit(
        field_of(lambda p: p.utilisation, Decimal(1)),
        spend,
        field_of(lambda p: p.roas, None),
        basis,
        used,
    )


def own_roas_spread(days: Sequence[CampaignDay]) -> tuple[Decimal, Decimal] | None:
    """F6 (owner #121): how the campaign's own-product ROAS (direct GMV ÷ spend) moves day to day:
    the P10 and P90 day over the mean, as factors (0,8 / 1,2 = ±20 %). ``None`` = fewer than
    ``MIN_MEASURE_DAYS`` running days with a GMV figure (the range is then the point)."""
    vals = sorted(d.gmv / d.spend for d in days if d.spend > 0 and d.gmv is not None and d.gmv >= 0)
    if len(vals) < common.MIN_MEASURE_DAYS:
        return None
    spend = sum((d.spend for d in days if d.spend > 0 and d.gmv is not None), ZERO)
    gmv = sum((d.gmv or ZERO for d in days if d.spend > 0 and d.gmv is not None), ZERO)
    mean = gmv / spend if spend > 0 else ZERO
    if mean <= 0:
        return None

    def q(p: Decimal) -> Decimal:
        x = p * (len(vals) - 1)
        i = int(x)
        j = min(i + 1, len(vals) - 1)
        return vals[i] + (vals[j] - vals[i]) * (x - i)

    return min(ONE, q(Decimal("0.1")) / mean), max(ONE, q(Decimal("0.9")) / mean)


# -- affiliate: a KOL's own rates and its before / after -----------------------------------------


@dataclass(frozen=True)
class KolRates:
    """A KOL's own measured row over ``days``: views of their links (``None`` = unknown), clicks,
    orders, GMV. Rates are always ratios of these sums."""

    kol_key: str
    handle: str
    days: int
    views: Decimal | None
    clicks: Decimal
    orders: Decimal
    gmv: Decimal

    @property
    def ctr(self) -> Decimal | None:
        return None if self.views is None else rr.ctr(self.clicks, self.views)

    @property
    def ctor(self) -> Decimal | None:
        return rr.ctor(self.orders, self.clicks)

    @property
    def aov(self) -> Decimal | None:
        return rr.aov(self.gmv, self.orders)


@dataclass(frozen=True)
class KolBeforeAfter:
    """The shop's own orders per day of the product before and after the first sample to this KOL,
    and the KOL's own orders after (the number the extra share is a share of)."""

    days_before: int
    days_after: int
    orders_before: Decimal
    orders_after: Decimal
    kol_orders_after: Decimal


def kol_extra_share(m: KolBeforeAfter | None) -> Band | None:
    """Extra share from the before / after on that KOL: the lift in the product's orders per day
    × days after, over the KOL's own orders after; a Poisson spread on the counts. ``None`` =
    not enough days or no KOL orders (then the card says "đo sau lần gửi mẫu đầu")."""
    if (
        m is None
        or m.days_before < common.MIN_MEASURE_DAYS
        or m.days_after < common.MIN_MEASURE_DAYS
        or m.kol_orders_after <= 0
    ):
        return None
    rate_b = m.orders_before / m.days_before
    rate_a = m.orders_after / m.days_after
    extra = (rate_a - rate_b) * m.days_after
    se = (m.orders_after + m.orders_before * m.days_after / m.days_before).sqrt()
    n = m.kol_orders_after
    return Band(
        common.clamp01((extra - common.Z90 * se) / n),
        common.clamp01(extra / n),
        common.clamp01((extra + common.Z90 * se) / n),
    )


def is_cashback(handle: str, extra_names: Sequence[str] = ()) -> bool:
    """Cashback / coupon affiliates by name (config list, case-insensitive; a name ending in `_`
    is a prefix, any other is the whole handle or its prefix before a digit / underscore)."""
    h = handle.strip().lower().lstrip("@")
    for name in (*common.CASHBACK_AFFILIATES, *extra_names):
        n = name.lower()
        if h == n or (n.endswith("_") and h.startswith(n)) or h.rstrip("0123456789_") == n:
            return True
    return False
