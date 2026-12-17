"""F3 (owner 2026-11-25): ONE evidence step-down for every driver an option estimates.

Each driver estimate comes from the NARROWEST level that has enough data:

1. ``product`` -- the option's own product(s): their order lines / price history / KOL rows;
2. ``similar`` -- those products plus the shop's products in the same category (the same full
   ``category_path``) whose price is within ``SIMILAR_PRICE_BAND`` (± 30 %) of their mean price
   (catalog current price, else list price); skipped when the category or price is unknown;
3. ``shop`` -- every product of the shop (for the calibrated kinds: the shop's own measured card
   results, ``predict_lift``'s calibration);
4. ``pooled`` -- the calibration pooled across the real Shopee shops (calibrated kinds only);
5. ``prior`` -- the existing labelled prior, unchanged.

Each step down WIDENS the low..high band: the measured band's half-widths (P50 - P10 and
P90 - P50) are multiplied by ``WIDEN`` -- 1 (product), 1,5 (similar), 2 (shop) -- and a measured
rate's half-width is at least ``MIN_HALF`` before widening (2 / 4 / 8 points: a pooled level
also carries the spread between the products it pools, which its sampling error does not show;
the backtest found the shop level covering 3-8 % of outcomes without it); the result is clamped
to the driver's own limits. A calibrated band (shop / pooled card results) and the prior keep their
own band (``widen`` 1: the calibration already scales its range on its results).

The level used, its sample size and the widened band are the option's evidence
(``OptionInput.evidence`` -> ``OptionResult.evidence`` -> forecast/2 ``evidence_levels``).

Drivers and their ladders (thresholds in brackets):

* ``voucher_takeup`` -- owner #116: ONE take-up per shop, so shop -> prior (>= 20 voucher orders;
  prior 40 %, a point, as #116);
* ``voucher_rho`` -- the share of the orders within 20 % under a minimum that move up to it,
  measured on the shop's past vouchers with a minimum (bunching just over the minimum on the
  voucher's days against the other days; >= 30 orders on each side and >= 20 near orders):
  product -> similar -> shop -> prior (0 / 20 / 50 %);
* ``combo_reach`` -- the share of orders a combo moves up to its lowest tier, on the shop's own
  combo days (>= 30 orders on each side): product -> similar -> shop -> prior (no reach: the
  kind's typical AOV band);
* ``price_response`` -- orders lift per 1 % price cut (``shopee_builder.response``): product
  (its own cut days) -> similar (median of >= 2 similar products) -> shop (median of >= 3
  products) -> calibration (shop / pooled) -> prior elasticity;
* ``lift`` of a calibrated kind (add-on, gift, description, listing, variation set):
  shop (>= 5 results) -> pooled -> prior;
* ``kol_extra_share`` -- the KOL's own before / after on the product (>= 5 days each side) ->
  shop (the mean of >= 2 other measured non-cashback KOLs) -> none (d.9: measured only, so the
  option stays cost and break-even only).

Ads rates are F6's (``measure.ad_rates``: the product's campaigns -> the shop's). Pure: reads the
env (order lines, catalog, vouchers, responses, calibration), no I/O.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from statistics import median
from typing import TYPE_CHECKING, Any, cast

from juli_backend.core.money import ONE, ZERO
from juli_backend.services.shopee_builder.engine.contract import (
    Band,
    Basis,
    EvidenceLevel,
    EvidenceLevelName,
)
from juli_backend.services.shopee_builder.engine_families import common, measure
from juli_backend.services.shopee_profit.order_profit import OrderLine, counts_in_sales
from juli_backend.services.shopee_recommendations import kinds as reco_kinds
from juli_backend.services.shopee_recommendations.model import Candidate, DiscountResponse
from juli_backend.services.shopee_recommendations.prediction import predict_lift

if TYPE_CHECKING:
    from juli_backend.services.shopee_builder.engine_families.facts import KolFacts, LiftEvidence
    from juli_backend.services.shopee_recommendations.env import RecoEnv


#: similar products: same full category path, price within this share of the products' price
SIMILAR_PRICE_BAND = Decimal("0.3")
#: the factor each level's measured half-widths are multiplied by (each step down widens)
WIDEN: dict[EvidenceLevelName, Decimal] = {
    "product": Decimal(1),
    "similar": Decimal("1.5"),
    "shop": Decimal(2),
    "pooled": Decimal(1),
    "prior": Decimal(1),
}
#: a measured rate's half band (P50 - P10) before widening is at least this: the spread between
#: the products a level pools grows as it widens (2 / 4 / 8 points)
MIN_HALF: dict[EvidenceLevelName, Decimal] = {
    "product": Decimal("0.02"),
    "similar": Decimal("0.04"),
    "shop": Decimal("0.08"),
    "pooled": Decimal("0.08"),
    "prior": Decimal(0),
}
#: voucher rho: at least this many orders expected near the minimum on the voucher's days
MIN_RHO_NEAR_ORDERS = 20
#: price: a similar-products response needs this many similar products with their own response
MIN_SIMILAR_RESPONSES = 2
#: affiliate: the shop level needs this many other measured KOLs
MIN_SHOP_KOLS = 2

#: the engine basis each level shows ("similar" is the shop's own data: tagged as the shop's)
LEVEL_BASIS: dict[EvidenceLevelName, Basis] = {
    "product": "product_history",
    "similar": "shop",
    "shop": "shop",
    "pooled": "pooled",
    "prior": "prior",
}
_LEVEL_TEXT: dict[EvidenceLevelName, str] = {
    "product": "lịch sử của sản phẩm này",
    "similar": "sản phẩm tương tự (cùng ngành hàng, giá ±30%)",
    "shop": "cả shop",
    "pooled": "các shop Shopee",
    "prior": "mức chung",
}
_DRIVER_TEXT = {
    "voucher_takeup": "Tỉ lệ dùng voucher",
    "voucher_rho": "Tỉ lệ đơn mua thêm để đủ đơn tối thiểu",
    "combo_reach": "Tỉ lệ đơn lên mức combo",
    "price_response": "Phản ứng của đơn với giá",
    "lift": "Mức tác động",
    "kol_extra_share": "Tỉ lệ đơn KOL là đơn thêm",
}


def basis_of(e: EvidenceLevel) -> Basis:
    return LEVEL_BASIS[e.level]


def text_of(e: EvidenceLevel) -> str:
    """The basis line the screen shows, e.g. "Tỉ lệ dùng voucher: cả shop (124 đơn)"."""
    head = f"{_DRIVER_TEXT.get(e.driver, e.driver)}: {_LEVEL_TEXT[e.level]}"
    return head if e.level == "prior" or e.n <= 0 else f"{head} ({e.n} {e.unit})"


def evidence_json(e: EvidenceLevel) -> dict[str, Any]:
    return {
        "driver": e.driver,
        "level": e.level,
        "basis": basis_of(e),
        "n": e.n,
        "unit": e.unit,
        "products": e.products,
        "widen": float(e.widen),
        "low": float(e.band.p10),
        "mid": float(e.band.p50),
        "high": float(e.band.p90),
        "text": text_of(e),
    }


def evidence_of_json(raw: Mapping[str, Any]) -> EvidenceLevel:
    """The stored form back (``result_store.option_of``)."""
    return EvidenceLevel(
        driver=str(raw.get("driver") or ""),
        level=raw.get("level") or "prior",
        n=int(raw.get("n") or 0),
        unit=str(raw.get("unit") or ""),
        band=Band(
            Decimal(str(raw.get("low") or 0)),
            Decimal(str(raw.get("mid") or 0)),
            Decimal(str(raw.get("high") or 0)),
        ),
        widen=Decimal(str(raw.get("widen") or 1)),
        products=int(raw.get("products") or 0),
    )


# -- bands ---------------------------------------------------------------------------------------


def widened(band: Band, k: Decimal, lo: Decimal | None = None, hi: Decimal | None = None) -> Band:
    """The band with both half-widths times ``k``, clamped to ``lo`` .. ``hi``."""
    a = band.p50 - (band.p50 - band.p10) * k
    c = band.p50 + (band.p90 - band.p50) * k
    m = band.p50

    def fit(x: Decimal) -> Decimal:
        if lo is not None:
            x = max(x, lo)
        if hi is not None:
            x = min(x, hi)
        return x

    return Band(fit(a), fit(m), fit(c))


def rate_band(k: Decimal, n: Decimal, level: EvidenceLevelName, cap: Decimal = ONE) -> Band:
    """A share ``k / n`` with its binomial P10..P90 (z of P90, at least ``MIN_HALF[level]``),
    widened for ``level`` and kept within 0 .. ``cap``."""
    p = min(max(k / n, ZERO), ONE)
    half = max(common.Z90 * (p * (ONE - p) / n).sqrt(), MIN_HALF[level])
    return widened(Band(p - half, p, p + half), WIDEN[level], ZERO, cap)


def prior_level(driver: str, band: Band, unit: str = "đơn") -> EvidenceLevel:
    return EvidenceLevel(driver, "prior", 0, unit, band)


# -- the levels ----------------------------------------------------------------------------------


def _catalog(env: Any) -> Mapping[str, Any]:
    ctx = getattr(env, "ctx", None)
    catalog = getattr(ctx, "catalog", None)
    return getattr(catalog, "items", None) or {}


def _price(info: Any) -> Decimal | None:
    p = getattr(info, "current_price", None) or getattr(info, "list_price", None)
    return None if p is None or Decimal(str(p)) <= 0 else Decimal(str(p))


def _path(info: Any) -> tuple[str, ...]:
    return tuple(getattr(info, "category_path", ()) or ())


def similar_items(env: Any, items: Sequence[str]) -> tuple[str, ...]:
    """The shop's other products in the same category path as ``items`` whose price is within
    ``SIMILAR_PRICE_BAND`` of their mean price; () when a category or a price is unknown."""
    cat = _catalog(env)
    own = [cat[i] for i in items if i in cat]
    paths = {_path(x) for x in own} - {()}
    prices = [p for p in (_price(x) for x in own) if p is not None]
    if not paths or not prices:
        return ()
    ref = sum(prices, ZERO) / len(prices)
    lo, hi = ref * (ONE - SIMILAR_PRICE_BAND), ref * (ONE + SIMILAR_PRICE_BAND)
    mine = set(items)
    out = []
    for i, info in cat.items():
        p = _price(info)
        if i not in mine and _path(info) in paths and p is not None and lo <= p <= hi:
            out.append(str(i))
    return tuple(sorted(out))


def levels_of(
    env: Any, items: Sequence[str]
) -> list[tuple[EvidenceLevelName, tuple[str, ...] | None, int]]:
    """(level, the products it pools -- None = every product, how many) from narrowest to widest.
    A shop-wide option (no products) starts at the shop."""
    own = tuple(dict.fromkeys(i for i in items if i))
    out: list[tuple[EvidenceLevelName, tuple[str, ...] | None, int]] = []
    if own:
        out.append(("product", own, len(own)))
        sim = similar_items(env, own)
        if sim:
            out.append(("similar", own + sim, len(own) + len(sim)))
    out.append(("shop", None, len(_catalog(env))))
    return out


def sales_lines(env: Any, items: Sequence[str] | None) -> list[OrderLine]:
    return [ln for ln in env.lines_for(items) if counts_in_sales(ln)]


def order_values(lines: Sequence[OrderLine]) -> dict[str, Decimal]:
    out: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for ln in lines:
        out[ln.order_id] += ln.order_value
    return dict(out)


def _order_days(lines: Sequence[OrderLine]) -> dict[str, date]:
    out: dict[str, date] = {}
    for ln in lines:
        out.setdefault(ln.order_id, ln.order_date)
    return out


# -- voucher take-up (owner #116: one per shop) ---------------------------------------------------


def voucher_takeup(env: Any) -> EvidenceLevel:
    """Owner #116: ONE take-up per shop -- of the shop's orders that qualified for a shop voucher,
    the share that used one. An order qualifies at / over the lowest minimum of the shop's
    vouchers, else the smallest order that carried one. Shop level with at least
    ``TAKEUP_MIN_VOUCHER_ORDERS`` voucher orders (its P50 is the measured share; the band is the
    shop level's widened binomial, evidence only: the uses stand on the P50, #116); else the
    labelled prior (40 %, never 1)."""
    lines = sales_lines(env, None)
    values = order_values(lines)
    used = {ln.order_id for ln in lines if ln.shop_voucher_share > 0}
    prior = prior_level("voucher_takeup", common.point(common.TAKEUP_PRIOR))
    if len(used) < common.TAKEUP_MIN_VOUCHER_ORDERS:
        return prior
    minimums = [
        Decimal(v.min_spend)
        for v in (getattr(env, "vouchers", None) or ())
        if getattr(v, "min_spend", None) is not None
    ]
    floor = min(minimums) if minimums else min(values[o] for o in used)
    qualifying = {o for o, v in values.items() if v >= floor}
    if not qualifying:
        return prior
    k, n = Decimal(len(used & qualifying)), Decimal(len(qualifying))
    band = rate_band(k, n, "shop")
    return EvidenceLevel(
        "voucher_takeup", "shop", int(n), "đơn", Band(band.p10, k / n, band.p90), WIDEN["shop"]
    )


# -- voucher rho: who moves up to a minimum -------------------------------------------------------


def _day(x: Any) -> date | None:
    if isinstance(x, datetime):
        return x.date()
    if isinstance(x, date):
        return x
    if isinstance(x, str) and len(x) >= 10:
        try:
            return date.fromisoformat(x[:10])
        except ValueError:
            return None
    return None


def voucher_runs(env: Any) -> list[tuple[Decimal, date, date]]:
    """The shop's vouchers with a minimum and known dates: (minimum, first day, last day)."""
    out = []
    for v in getattr(env, "vouchers", None) or ():
        m = getattr(v, "min_spend", None)
        s, e = _day(getattr(v, "starts_at", None)), _day(getattr(v, "ends_at", None))
        if m is not None and Decimal(str(m)) > 0 and s is not None and e is not None and s <= e:
            out.append((Decimal(str(m)), s, e))
    return out


def rho_measured(
    lines: Sequence[OrderLine],
    runs: Sequence[tuple[Decimal, date, date]],
    *,
    min_side: int = common.MIN_REACH_ORDERS,
    min_near: int = MIN_RHO_NEAR_ORDERS,
) -> tuple[Decimal, Decimal] | None:
    """(moved, near): over the vouchers with ``MIN_REACH_ORDERS`` orders on their days and off
    them, the orders just over the minimum (m .. m x 1,2) on its days in excess of the other days'
    share (``moved``), and the orders the other days' share would put within 20 % under it
    (``near``). rho = moved / near. None below ``MIN_RHO_NEAR_ORDERS`` near orders."""
    values = order_values(lines)
    day = _order_days(lines)
    w = common.REACH_WINDOW
    moved = near = ZERO
    for m, start, end in runs:
        on = [v for o, v in values.items() if start <= day[o] <= end]
        off = [v for o, v in values.items() if not start <= day[o] <= end]
        if len(on) < min_side or len(off) < min_side:
            continue

        def share(vals: list[Decimal], lo: Decimal, hi: Decimal) -> Decimal:
            return Decimal(sum(1 for v in vals if lo <= v < hi)) / len(vals)

        just_over = (m, m * (ONE + w))
        moved += (share(on, *just_over) - share(off, *just_over)) * len(on)
        near += share(off, m * (ONE - w), m) * len(on)
    if near < min_near:
        return None
    return moved, near


def voucher_rho(env: Any, items: Sequence[str]) -> EvidenceLevel:
    """The voucher's rho (share of the near orders that move up), product -> similar -> shop ->
    the prior band (``common.REACH``)."""
    runs = voucher_runs(env)
    if runs:
        for level, scope, products in levels_of(env, items):
            got = rho_measured(sales_lines(env, list(scope) if scope else None), runs)
            if got is None:
                continue
            moved, near = got
            k = min(max(moved, ZERO), near)
            band = rate_band(k, near, level)
            return EvidenceLevel(
                "voucher_rho", level, int(near), "đơn gần mức", band, WIDEN[level], products
            )
    return prior_level("voucher_rho", common.band3(common.REACH))


# -- combo reach ----------------------------------------------------------------------------------


def combo_sides(
    lines: Sequence[OrderLine],
    units: Mapping[str, int],
    lowest: int,
    period: tuple[date, date],
    below_share: Decimal,
    *,
    min_side: int = common.MIN_REACH_ORDERS,
) -> tuple[Band | None, int]:
    """P100 B.10: the share of ALL the products' orders that a combo moves up to its lowest tier,
    measured on the shop's own combo run: the share of orders at / over ``lowest`` units on the
    days the combo ran (``period``) minus that share on the other days, with a two-sample spread
    (z of P90), clamped to 0 .. ``below_share``. (None, n) with fewer than ``MIN_REACH_ORDERS``
    orders on either side; ``n`` = the smaller side."""
    first, last = period
    sides: dict[bool, list[int]] = {True: [0, 0], False: [0, 0]}
    for oid, d in _order_days(lines).items():
        side = sides[first <= d <= last]
        side[0] += 1
        side[1] += 1 if units.get(oid, 0) >= lowest else 0
    (n_on, at_on), (n_off, at_off) = sides[True], sides[False]
    n = min(n_on, n_off)
    if n < min_side:
        return None, n
    p_on, p_off = Decimal(at_on) / n_on, Decimal(at_off) / n_off
    lift = p_on - p_off
    se = (p_on * (ONE - p_on) / n_on + p_off * (ONE - p_off) / n_off).sqrt()

    def fit(x: Decimal) -> Decimal:
        return min(max(x, ZERO), below_share)

    return Band(fit(lift - common.Z90 * se), fit(lift), fit(lift + common.Z90 * se)), n


def combo_reach(
    env: Any, items: Sequence[str], lowest: int, below_share: Decimal
) -> tuple[Band | None, str | None, EvidenceLevel]:
    """The combo's reach, product -> similar -> shop, on the shop's combo days (the first to the
    last day with a combo discount); (None, why, prior) when no level can say."""
    prior = prior_level("combo_reach", common.point(ZERO))
    combo_days = sorted(
        {ln.order_date for ln in sales_lines(env, None) if getattr(ln, "bundle_discount", ZERO) > 0}
    )
    if not combo_days:
        return None, common.NOTE_COMBO_NO_HISTORY, prior
    period = (combo_days[0], combo_days[-1])
    for level, scope, products in levels_of(env, items):
        wanted = None if scope is None else set(scope)
        lines = sales_lines(env, None if scope is None else list(scope))
        units: dict[str, int] = defaultdict(int)
        for ln in lines:
            if wanted is None or ln.product_id in wanted:
                units[ln.order_id] += ln.qty
        band, n = combo_sides(lines, units, lowest, period, below_share)
        if band is not None:
            floor = MIN_HALF[level]
            band = Band(min(band.p10, band.p50 - floor), band.p50, max(band.p90, band.p50 + floor))
            band = widened(band, WIDEN[level], ZERO, below_share)
            return (
                band,
                None,
                EvidenceLevel("combo_reach", level, n, "đơn", band, WIDEN[level], products),
            )
    return None, common.NOTE_COMBO_REACH, prior


# -- lifts: price response and the calibrated kinds -----------------------------------------------


class _EnvWith:
    """The env with a few attributes replaced (what ``predict_lift`` reads)."""

    def __init__(self, env: Any, **over: Any) -> None:
        self._env = env
        self._over = over

    def __getattr__(self, name: str) -> Any:
        if name in self._over:
            return self._over[name]
        return getattr(self._env, name)


def widened_response(r: DiscountResponse, level: EvidenceLevelName) -> DiscountResponse:
    k = WIDEN[level]
    mid = (r.per_pct_low + r.per_pct_high) / 2
    half = (r.per_pct_high - r.per_pct_low) / 2 * float(k)
    source = "product_history" if level == "product" else "shop_products"
    return DiscountResponse(
        max(0.0, mid - half), mid + half, source, r.discount_days, r.base_days, r.products
    )


def _median_response(rs: Sequence[DiscountResponse]) -> DiscountResponse:
    return DiscountResponse(
        median(r.per_pct_low for r in rs),
        median(r.per_pct_high for r in rs),
        "shop_products",
        sum(r.discount_days for r in rs),
        sum(r.base_days for r in rs),
        len(rs),
    )


def price_response(
    env: Any, items: Sequence[str]
) -> tuple[DiscountResponse, EvidenceLevelName] | None:
    """The price response to use: the product's own -> the median of similar products' (at least
    ``MIN_SIMILAR_RESPONSES``) -> the shop's median (``response.shop_response``); None = none."""
    by_item = getattr(env, "response_by_item", None) or {}
    own = next((by_item[i] for i in items if i in by_item), None)
    if own is not None:
        return own, "product"
    pool = getattr(env, "response_pool", None) or {}
    sim = [pool[i] for i in similar_items(env, items) if i in pool]
    if len(sim) >= MIN_SIMILAR_RESPONSES:
        return _median_response(sim), "similar"
    shop = getattr(env, "response_shop", None)
    return (shop, "shop") if shop is not None else None


def _band_of(lift: Any) -> Band:
    d = [Decimal(str(round(lift.at(q), 6))) for q in ("p10", "p50", "p90")]
    return Band(min(d), d[1], max(d))


def lift(
    kind: str, items: Sequence[str], env: Any, magnitude: float | None = None
) -> tuple[LiftEvidence, EvidenceLevel]:
    """The lift of ``kind`` on its target metric through the one ladder. A price-scaled kind with a
    size first takes a price response (product -> similar -> shop, widened by level); every kind
    then the shop's calibration (>= 5 results) -> the pooled calibration -> the floored prior
    (``predict_lift``)."""
    from juli_backend.services.shopee_builder.engine_families.facts import LiftEvidence

    spec = reco_kinds.spec(kind)
    cand = Candidate(kind=kind, items=tuple(items))
    chosen = price_response(env, items) if spec.price_scaled and magnitude is not None else None
    if chosen is not None:
        resp, level = chosen
        proxy = _EnvWith(env, response_by_item={}, response_shop=widened_response(resp, level))
        got = predict_lift(spec, cand, cast("RecoEnv", proxy), magnitude)
        band = _band_of(got)
        ev = EvidenceLevel(
            "price_response",
            level,
            resp.discount_days,
            "ngày giảm giá",
            band,
            WIDEN[level],
            resp.products,
        )
        return LiftEvidence(band, LEVEL_BASIS[level]), ev
    proxy = _EnvWith(env, response_by_item={}, response_shop=None)
    got = predict_lift(spec, cand, cast("RecoEnv", proxy), magnitude)
    band = _band_of(got)
    driver = "price_response" if spec.price_scaled else "lift"
    key = (spec.key, spec.target_metric)
    if got.source == "shop":
        state = (getattr(env, "calibration", None) or {}).get(key)
        n = int(getattr(state, "n_results", 0) or 0)
        ev = EvidenceLevel(driver, "shop", n, "kết quả", band)
        return LiftEvidence(band, "shop"), ev
    if got.source == "pooled":
        state = (getattr(env, "pooled_calibration", None) or {}).get(key)
        n = int(getattr(state, "n_results", 0) or 0)
        ev = EvidenceLevel(driver, "pooled", n, "kết quả", band)
        return LiftEvidence(band, "pooled"), ev
    return LiftEvidence(band, "prior"), prior_level(driver, band, "kết quả")


# -- affiliate: the KOL's extra share -------------------------------------------------------------


def kol_share(
    facts: KolFacts, kol_key: str, cashback_names: Sequence[str] = ()
) -> tuple[Band | None, EvidenceLevel]:
    """The extra share of a KOL's orders: its own before / after on the product -> the mean of the
    shop's other measured non-cashback KOLs (at least ``MIN_SHOP_KOLS``), widened x 2 -> None
    (d.9: measured only; no labelled prior)."""
    own_m = facts.before_after.get(kol_key)
    own = measure.kol_extra_share(own_m)
    if own is not None and own_m is not None:
        n = int(own_m.kol_orders_after)
        return own, EvidenceLevel("kol_extra_share", "product", n, "đơn KOL", own, ONE, 1)
    others: list[Band] = []
    for key, m in facts.before_after.items():
        rates = facts.rates.get(key)
        handle = getattr(rates, "handle", "") or ""
        if key == kol_key or measure.is_cashback(handle, cashback_names):
            continue
        b = measure.kol_extra_share(m)
        if b is not None:
            others.append(b)
    if len(others) >= MIN_SHOP_KOLS:
        k = Decimal(len(others))
        mean = Band(
            sum((b.p10 for b in others), ZERO) / k,
            sum((b.p50 for b in others), ZERO) / k,
            sum((b.p90 for b in others), ZERO) / k,
        )
        band = widened(mean, WIDEN["shop"], ZERO, ONE)
        ev = EvidenceLevel("kol_extra_share", "shop", len(others), "KOL", band, WIDEN["shop"])
        return band, ev
    return None, EvidenceLevel("kol_extra_share", "prior", 0, "KOL", common.point(ZERO))


__all__ = [
    "LEVEL_BASIS",
    "MIN_HALF",
    "SIMILAR_PRICE_BAND",
    "WIDEN",
    "basis_of",
    "combo_reach",
    "combo_sides",
    "evidence_json",
    "kol_share",
    "levels_of",
    "lift",
    "price_response",
    "similar_items",
    "text_of",
    "voucher_rho",
    "voucher_takeup",
    "widened",
]
