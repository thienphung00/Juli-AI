"""F3 gate 4 (owner 2026-11-25): the step-down must beat "nothing changes".

A leave-one-product-out backtest on past changes whose outcome is known: for every product with
its OWN measured outcome of a past change (its voucher-day upgraders, its combo-day reach, its
price-cut response), the step-down forecasts that driver WITHOUT the product's own data (its
orders / response are removed, so the forecast stands on similar products, then the shop, then
the prior) and is compared with the outcome:

* ``mae`` -- the mean absolute error of the forecast's middle (P50) against the outcome;
* ``mae_nothing`` -- the same for "nothing changes" (the change has no effect: 0);
* ``coverage`` -- the share of outcomes inside the forecast's low..high (P10..P90);
* ``n`` -- the cases, and per level how many forecasts stood on it.

Pure (no I/O): the synthetic fixture shops (``tests/support/f3_backtest_shops``) and, read-only,
the real-shop script (``scripts/f3_backtest_readonly.py``) feed it an env.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from juli_backend.core.money import ZERO
from juli_backend.services.shopee_builder.engine.contract import Band
from juli_backend.services.shopee_builder.engine_families import evidence


@dataclass(frozen=True)
class Case:
    driver: str
    forecast: Band
    actual: Decimal
    level: str


#: fewer cases than this: "not_measurable" (``beats_nothing`` None), never a pass
MIN_CASES = 1
#: fewer cases than this: "too_few_cases" -- the numbers are shown, no verdict
MIN_VERDICT_CASES = 5
#: shop mode: one past run's own outcome on ALL the shop's orders needs this many orders on its
#: days and off them (and, for a voucher, this many orders expected within 20 % under the minimum)
SHOP_MIN_SIDE_ORDERS = 10
SHOP_MIN_NEAR_ORDERS = 5
#: shop mode: combo days more than this many days apart are two runs
COMBO_RUN_GAP_DAYS = 2

REASONS = {
    ("product", "voucher_rho"): (
        "no product with >= 30 orders on and off a voucher's days and >= 20 near its minimum"
    ),
    ("product", "combo_reach"): "no product with >= 30 orders on and off the combo days",
    ("product", "price_response"): (
        "no product with its own price response (>= 5 cut days, >= 10 base orders)"
    ),
    ("shop", "voucher_rho"): (
        "no voucher run with >= 10 shop orders on and off its days and >= 5 near its minimum"
    ),
    ("shop", "combo_reach"): "no combo run with >= 10 shop orders on and off its days",
    ("shop", "price_response"): (
        "fewer than 2 products with their own price response (>= 5 cut days, >= 10 base orders)"
    ),
}
NO_VOUCHER_RUN = "no past voucher with a minimum and known dates"
NO_COMBO_DAYS = "no order with a combo discount"


@dataclass(frozen=True)
class Score:
    driver: str
    n: int
    mae: Decimal | None
    mae_nothing: Decimal | None
    coverage: Decimal | None
    levels: dict[str, int] = field(default_factory=dict)
    #: "measured" (>= ``MIN_VERDICT_CASES``), "too_few_cases" (numbers, no verdict) or
    #: "not_measurable" (no case; ``reason`` says why)
    status: str = "not_measurable"
    reason: str | None = None
    mode: str = "product"

    @property
    def beats_nothing(self) -> bool | None:
        """Strictly better than "nothing changes" (a tie is not); None without a verdict
        (not measurable or too few cases: never a vacuous pass)."""
        if self.status != "measured" or self.mae is None or self.mae_nothing is None:
            return None
        return self.mae < self.mae_nothing

    def json(self) -> dict[str, Any]:
        def f(x: Decimal | None) -> float | None:
            return None if x is None else round(float(x), 4)

        return {
            "driver": self.driver,
            "mode": self.mode,
            "status": self.status,
            "reason": self.reason,
            "n": self.n,
            "mae": f(self.mae),
            "mae_nothing": f(self.mae_nothing),
            "coverage": f(self.coverage),
            "levels": dict(self.levels),
            "beats_nothing": self.beats_nothing,
        }


def score(
    driver: str, cases: Sequence[Case], *, reason: str | None = None, mode: str = "product"
) -> Score:
    """MAE of the middle vs "nothing changes" (0) and the low..high coverage; below
    ``MIN_CASES`` cases "not_measurable" with ``reason``."""
    if len(cases) < MIN_CASES:
        why = reason or REASONS.get((mode, driver)) or "no case"
        return Score(
            driver, len(cases), None, None, None, status="not_measurable", reason=why, mode=mode
        )
    n = Decimal(len(cases))
    mae = sum((abs(c.forecast.p50 - c.actual) for c in cases), ZERO) / n
    nothing = sum((abs(c.actual) for c in cases), ZERO) / n
    inside = sum(1 for c in cases if c.forecast.p10 <= c.actual <= c.forecast.p90)
    return Score(
        driver,
        len(cases),
        mae,
        nothing,
        Decimal(inside) / n,
        dict(Counter(c.level for c in cases)),
        status="measured" if len(cases) >= MIN_VERDICT_CASES else "too_few_cases",
        mode=mode,
    )


class _Without:
    """The env without the orders holding ``item`` (its own outcome is held out)."""

    def __init__(self, env: Any, item: str, **over: Any) -> None:
        self._env, self._item, self._over = env, item, over

    def lines_for(self, items: Sequence[str] | None) -> list[Any]:
        lines = self._env.lines_for(items)
        held = {ln.order_id for ln in lines if ln.product_id == self._item}
        return [ln for ln in lines if ln.order_id not in held]

    def __getattr__(self, name: str) -> Any:
        if name in self._over:
            return self._over[name]
        return getattr(self._env, name)


def _products(env: Any) -> list[str]:
    return sorted({ln.product_id for ln in evidence.sales_lines(env, None)})


def voucher_rho_cases(env: Any) -> list[Case]:
    """Each product whose own orders measure a rho on the shop's past vouchers."""
    runs = evidence.voucher_runs(env)
    out: list[Case] = []
    for item in _products(env):
        own = evidence.rho_measured(evidence.sales_lines(env, [item]), runs) if runs else None
        if own is None:
            continue
        moved, near = own
        actual = min(max(moved / near, ZERO), Decimal(1))
        got = evidence.voucher_rho(_Without(env, item), [item])
        out.append(Case("voucher_rho", got.band, actual, got.level))
    return out


def combo_reach_cases(env: Any, lowest: int = 2) -> list[Case]:
    """Each product whose own orders measure a reach on the shop's combo days."""
    lines = evidence.sales_lines(env, None)
    days = sorted({ln.order_date for ln in lines if getattr(ln, "bundle_discount", ZERO) > 0})
    if not days:
        return []
    out: list[Case] = []
    for item in _products(env):
        own_lines = evidence.sales_lines(env, [item])
        units: dict[str, int] = {}
        for ln in own_lines:
            if ln.product_id == item:
                units[ln.order_id] = units.get(ln.order_id, 0) + ln.qty
        band, _ = evidence.combo_sides(own_lines, units, lowest, (days[0], days[-1]), Decimal(1))
        if band is None:
            continue
        got, _, level = evidence.combo_reach(_Without(env, item), [item], lowest, Decimal(1))
        forecast = got if got is not None else level.band
        out.append(Case("combo_reach", forecast, band.p50, level.level))
    return out


def price_cases(env: Any, cut_pct: float = 10.0) -> list[Case]:
    """Each product with its own price response: the orders lift of a ``cut_pct`` % cut it
    showed, against the response the step-down gives without it (similar -> shop median)."""
    from juli_backend.services.shopee_builder import response

    pool = dict(getattr(env, "response_pool", None) or {})
    out: list[Case] = []
    for item, own in sorted(pool.items()):
        others = {k: v for k, v in pool.items() if k != item}
        held = _Without(
            env,
            item,
            response_by_item={},
            response_pool=others,
            response_shop=response.shop_response(others),
        )
        actual = Decimal(str((own.per_pct_low + own.per_pct_high) / 2 * cut_pct))
        chosen = evidence.price_response(held, [item])
        if chosen is None:
            forecast, level = Band(ZERO, ZERO, ZERO), "prior"
        else:
            resp, level = chosen
            w = evidence.widened_response(resp, level)
            lo, hi = w.per_pct_low * cut_pct, w.per_pct_high * cut_pct
            forecast = Band(Decimal(str(lo)), Decimal(str((lo + hi) / 2)), Decimal(str(hi)))
        out.append(Case("price_response", forecast, actual, level))
    return out


def _reason(mode: str, driver: str, env: Any) -> str:
    if driver == "voucher_rho" and not evidence.voucher_runs(env):
        return NO_VOUCHER_RUN
    if driver == "combo_reach" and not _combo_days(env):
        return NO_COMBO_DAYS
    return REASONS[(mode, driver)]


def run_all(env: Any, mode: str = "product") -> list[Score]:
    """``product``: leave one product out (its own outcome vs similar / shop); ``shop``: leave one
    past run of the shop out (its outcome on all orders vs the rest of the shop's history)."""
    if mode == "shop":
        found = {
            "voucher_rho": shop_voucher_cases(env),
            "combo_reach": shop_combo_cases(env),
            "price_response": shop_price_cases(env),
        }
    else:
        found = {
            "voucher_rho": voucher_rho_cases(env),
            "combo_reach": combo_reach_cases(env),
            "price_response": price_cases(env),
        }
    return [score(d, cases, reason=_reason(mode, d, env), mode=mode) for d, cases in found.items()]


# -- shop mode: each past run of the shop held out in turn ---------------------------------------


class _WithoutDays:
    """The env without the orders placed on ``start .. end`` (that run's outcome is held out)."""

    def __init__(self, env: Any, start: date, end: date, **over: Any) -> None:
        self._env, self._start, self._end, self._over = env, start, end, over

    def lines_for(self, items: Sequence[str] | None) -> list[Any]:
        lines = self._env.lines_for(items)
        held = {ln.order_id for ln in lines if self._start <= ln.order_date <= self._end}
        return [ln for ln in lines if ln.order_id not in held]

    def __getattr__(self, name: str) -> Any:
        if name in self._over:
            return self._over[name]
        return getattr(self._env, name)


def shop_voucher_cases(env: Any) -> list[Case]:
    """Each past voucher with a minimum: its rho on ALL the shop's orders (>= 10 orders on and off
    its days, >= 5 near the minimum) against the step-down without its days and without it."""
    vouchers = list(getattr(env, "vouchers", None) or ())
    lines = evidence.sales_lines(env, None)
    out: list[Case] = []
    for v in vouchers:
        run = evidence.voucher_runs(SimpleNamespace(vouchers=[v]))
        if not run:
            continue
        got = evidence.rho_measured(
            lines, run, min_side=SHOP_MIN_SIDE_ORDERS, min_near=SHOP_MIN_NEAR_ORDERS
        )
        if got is None:
            continue
        moved, near = got
        actual = min(max(moved / near, ZERO), Decimal(1))
        _, start, end = run[0]
        held = _WithoutDays(env, start, end, vouchers=[x for x in vouchers if x is not v])
        level = evidence.voucher_rho(held, [])
        out.append(Case("voucher_rho", level.band, actual, level.level))
    return out


def _combo_days(env: Any) -> list[date]:
    lines = evidence.sales_lines(env, None)
    return sorted({ln.order_date for ln in lines if getattr(ln, "bundle_discount", ZERO) > 0})


def combo_runs(env: Any) -> list[tuple[date, date]]:
    """The shop's combo runs: days with a combo discount, split where more than
    ``COMBO_RUN_GAP_DAYS`` days pass without one."""
    runs: list[tuple[date, date]] = []
    for d in _combo_days(env):
        if runs and (d - runs[-1][1]).days <= COMBO_RUN_GAP_DAYS:
            runs[-1] = (runs[-1][0], d)
        else:
            runs.append((d, d))
    return runs


def shop_combo_cases(env: Any, lowest: int = 2) -> list[Case]:
    """Each combo run: its reach on ALL the shop's orders (>= 10 orders on and off its days)
    against the step-down without its days (the other runs, else the prior: no reach)."""
    lines = evidence.sales_lines(env, None)
    units: dict[str, int] = {}
    for ln in lines:
        units[ln.order_id] = units.get(ln.order_id, 0) + ln.qty
    out: list[Case] = []
    for start, end in combo_runs(env):
        band, _ = evidence.combo_sides(
            lines, units, lowest, (start, end), Decimal(1), min_side=SHOP_MIN_SIDE_ORDERS
        )
        if band is None:
            continue
        got, _, level = evidence.combo_reach(_WithoutDays(env, start, end), [], lowest, Decimal(1))
        out.append(
            Case("combo_reach", got if got is not None else level.band, band.p50, level.level)
        )
    return out


def shop_price_cases(env: Any, cut_pct: float = 10.0) -> list[Case]:
    """Each product with its own price response against the shop's median of the others (no
    similar level): what the shop's history says of a ``cut_pct`` % cut."""
    from juli_backend.services.shopee_builder import response

    pool = dict(getattr(env, "response_pool", None) or {})
    if len(pool) < 2:
        return []
    out: list[Case] = []
    for item, own in sorted(pool.items()):
        others = {k: v for k, v in pool.items() if k != item}
        actual = Decimal(str((own.per_pct_low + own.per_pct_high) / 2 * cut_pct))
        shop = response.shop_response(others)
        if shop is None:
            out.append(Case("price_response", Band(ZERO, ZERO, ZERO), actual, "prior"))
            continue
        w = evidence.widened_response(shop, "shop")
        lo, hi = w.per_pct_low * cut_pct, w.per_pct_high * cut_pct
        forecast = Band(Decimal(str(lo)), Decimal(str((lo + hi) / 2)), Decimal(str(hi)))
        out.append(Case("price_response", forecast, actual, "shop"))
    return out


__all__ = [
    "MIN_CASES",
    "MIN_VERDICT_CASES",
    "Case",
    "Score",
    "combo_reach_cases",
    "price_cases",
    "run_all",
    "score",
    "shop_combo_cases",
    "shop_price_cases",
    "shop_voucher_cases",
    "shop_voucher_score",
    "voucher_rho_cases",
]


def shop_voucher_score(env: Any) -> Score:
    return score(
        "voucher_rho",
        shop_voucher_cases(env),
        reason=_reason("shop", "voucher_rho", env),
        mode="shop",
    )
