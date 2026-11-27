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
from decimal import Decimal
from typing import Any

from juli_backend.services.shopee_builder.engine.contract import Band
from juli_backend.services.shopee_builder.engine_families import evidence

ZERO = Decimal(0)


@dataclass(frozen=True)
class Case:
    driver: str
    forecast: Band
    actual: Decimal
    level: str


@dataclass(frozen=True)
class Score:
    driver: str
    n: int
    mae: Decimal | None
    mae_nothing: Decimal | None
    coverage: Decimal | None
    levels: dict[str, int] = field(default_factory=dict)

    @property
    def beats_nothing(self) -> bool:
        """Not worse than "nothing changes" (vacuously true with no case)."""
        return self.mae is None or self.mae_nothing is None or self.mae <= self.mae_nothing

    def json(self) -> dict[str, Any]:
        def f(x: Decimal | None) -> float | None:
            return None if x is None else round(float(x), 4)

        return {
            "driver": self.driver,
            "n": self.n,
            "mae": f(self.mae),
            "mae_nothing": f(self.mae_nothing),
            "coverage": f(self.coverage),
            "levels": dict(self.levels),
            "beats_nothing": self.beats_nothing,
        }


def score(driver: str, cases: Sequence[Case]) -> Score:
    if not cases:
        return Score(driver, 0, None, None, None)
    n = Decimal(len(cases))
    mae = sum((abs(c.forecast.p50 - c.actual) for c in cases), ZERO) / n
    nothing = sum((abs(c.actual) for c in cases), ZERO) / n
    inside = sum(1 for c in cases if c.forecast.p10 <= c.actual <= c.forecast.p90)
    return Score(
        driver, len(cases), mae, nothing, Decimal(inside) / n, dict(Counter(c.level for c in cases))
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


def run_all(env: Any) -> list[Score]:
    return [
        score("voucher_rho", voucher_rho_cases(env)),
        score("combo_reach", combo_reach_cases(env)),
        score("price_response", price_cases(env)),
    ]


__all__ = [
    "Case",
    "Score",
    "combo_reach_cases",
    "price_cases",
    "run_all",
    "score",
    "voucher_rho_cases",
]
