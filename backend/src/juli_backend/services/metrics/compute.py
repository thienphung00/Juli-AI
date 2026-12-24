"""The only place metric formulas run: a pure evaluator over :data:`~.registry.METRICS`.

Rules (doc §2): ratios come from summed components (a formula reads components, never an
average of a metric); a missing component is ``None`` and every metric over it is ``None``
(missing is not zero); a division by 0 or ``None`` is ``None``; rounding happens once, on the
metric asked for -- the metrics it reads are used unrounded. No database, no clock.

D326 / D611 (ETL-G1 gap 6): a division whose operands, as actually given, count đơn on two bases
(placed against confirmed / known-cost) is withheld (``None``), never a mixed ratio. The basis of
an operand is that of the component handed in (its source), of a derived part the caller hands in
with its ``bases`` entry (none: no basis), or of the parts a metric is computed from -- not the
default sources of a formula the caller did not run.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from enum import StrEnum

from juli_backend.services.metrics.components import COMPONENTS, Components
from juli_backend.services.metrics.registry import (
    DERIVATION_VERSION,
    METRICS,
    PARAMS,
    Basis,
    Expr,
    OrderBasis,
    Platform,
    Rounding,
)
from juli_backend.services.shopee_profit.money import ONE, ZERO, pct_points, safe_div, to_dong

Value = Decimal | date | None


@dataclass(frozen=True)
class MetricValue:
    value: Value
    basis: Basis
    #: 0-1 for a cost-dependent metric, else ``None``
    coverage: Decimal | None
    as_of: date | None
    derivation_version: str
    partial: bool


#: the two đơn bases a ratio must not mix (known-cost orders are confirmed ones)
_PLACED, _CONFIRMED = "placed", "confirmed"
_FAMILY = {
    OrderBasis.placed: _PLACED,
    OrderBasis.confirmed: _CONFIRMED,
    OrderBasis.known_cost: _CONFIRMED,
}
#: the Vietnamese qualifier shown beside a value (never inside its label, D433)
#: (the seller glossary's words, ``docs/chi-so/nguoi-ban-huong-dan-chi-so.md``)
ORDER_BASIS_LABEL_VI = {_PLACED: "đơn đã đặt", _CONFIRMED: "đơn đã xác nhận"}


def _component_basis(component_id: str) -> frozenset[str]:
    sources = COMPONENTS[component_id].sources
    spec = sources.get(Platform.shopee) or next(iter(sources.values()), None)
    family = None if spec is None else _FAMILY.get(spec.order_basis)
    return frozenset() if family is None else frozenset({family})


def order_basis_of(metric_id: str, platform: Platform = Platform.shopee) -> str | None:
    """The order basis a metric declares ("placed" / "confirmed"; ``None``: it counts no đơn)."""
    spec = METRICS[metric_id].sources.get(platform)
    return None if spec is None else _FAMILY.get(spec.order_basis)


def order_basis_label_vi(metric_id: str, platform: Platform = Platform.shopee) -> str | None:
    """The qualifier shown beside the metric's value: "đơn đã xác nhận" / "đơn đã đặt" (Q6)."""
    basis = order_basis_of(metric_id, platform)
    return None if basis is None else ORDER_BASIS_LABEL_VI[basis]


class _Context:
    def __init__(
        self,
        components: Components,
        as_of: date | None,
        params: Mapping[str, Decimal],
        bases: Mapping[str, OrderBasis] | None = None,
    ) -> None:
        self.components = components
        self.as_of = as_of
        self.params = params
        self.memo: dict[str, Value] = {}
        #: the derived parts the caller handed in (``given``) and their declared bases
        self.given: frozenset[str] = frozenset()
        self.bases = bases or {}
        self._basis_memo: dict[str, frozenset[str]] = {}

    def basis(self, expr: Expr) -> frozenset[str]:
        """The đơn bases of the operands ``expr`` actually reads (module doc, D611)."""
        if isinstance(expr, str):
            if expr in self._basis_memo:
                return self._basis_memo[expr]
            if expr in self.given:
                declared = _FAMILY.get(self.bases.get(expr, OrderBasis.none))
                got = frozenset() if declared is None else frozenset({declared})
            elif expr in COMPONENTS:
                given = self.components.get(expr) is not None
                got = _component_basis(expr) if given else frozenset()
            else:
                got = self.basis(METRICS[expr].formula)
            self._basis_memo[expr] = got
            return got
        op, *args = expr
        if op in ("const", "param", "helper"):
            return frozenset()
        out: frozenset[str] = frozenset()
        for a in args:
            out |= self.basis(a)
        return out

    def ref(self, id: str) -> Value:
        if id in COMPONENTS:
            return self.components.get(id)
        if id in self.memo:
            return self.memo[id]
        metric = METRICS.get(id)
        if metric is None:
            raise KeyError(f"unknown component or metric id {id!r}")
        if isinstance(metric.formula, tuple) and metric.formula[0] == "helper":
            raise ValueError(f"{id} is computed by compute.{metric.formula[1]}, not evaluate()")
        self.memo[id] = self.eval(metric.formula)
        return self.memo[id]

    def eval(self, expr: Expr) -> Value:
        if isinstance(expr, str):
            return self.ref(expr)
        op, *args = expr
        if op == "const":
            return Decimal(args[0])
        if op == "param":
            return self.params.get(args[0], PARAMS[args[0]])
        if op == "date_offset":
            days = self.eval(args[0])
            if self.as_of is None or not isinstance(days, Decimal):
                return None
            return self.as_of + timedelta(
                days=int(_settle(days).to_integral_value(rounding=ROUND_FLOOR))
            )
        values = [self.eval(a) for a in args]
        if any(v is None for v in values):
            return None
        nums = [v for v in values if isinstance(v, Decimal)]
        if len(nums) != len(values):
            raise TypeError(f"{op} over a date")
        if op == "sum":
            return sum(nums, ZERO)
        if op == "sub":
            return nums[0] - sum(nums[1:], ZERO)
        if op == "mul":
            return nums[0] * nums[1]
        if op == "div":
            if {_PLACED, _CONFIRMED} <= self.basis(args[0]) | self.basis(args[1]):
                return None  # D326 / D611: a ratio of placed against confirmed đơn is withheld
            return safe_div(nums[0], nums[1])
        if op == "min":
            return min(nums)
        if op == "clamp0":
            return max(nums[0], ZERO)
        raise ValueError(f"unknown operator {op!r}")


def _quantize(value: Decimal, step: str, rounding: str = ROUND_HALF_UP) -> Decimal:
    return value.quantize(Decimal(step), rounding=rounding)


def _settle(value: Decimal) -> Decimal:
    """Drop division dust (10/7 × 21 = 30.000…01) before a ceiling or a floor."""
    return _quantize(value, "0.000001")


def round_value(rule: Rounding, value: Value) -> Value:
    """Apply one registry rounding rule (``money.py`` for đồng and percent points)."""
    if not isinstance(value, Decimal):
        return value
    if rule is Rounding.dong:
        return to_dong(value)
    if rule is Rounding.pct_0_1:
        return pct_points(value)
    if rule is Rounding.whole:
        return to_dong(value)
    if rule is Rounding.units_ceil:
        return _settle(value).to_integral_value(rounding=ROUND_CEILING)
    if rule is Rounding.days_floor:
        return _settle(value).to_integral_value(rounding=ROUND_FLOOR)
    if rule in (Rounding.x_0_1, Rounding.one_decimal):
        return _quantize(value, "0.1")
    if rule is Rounding.ratio_0_001:
        return _quantize(value, "0.001")
    return value


def evaluate(
    metric_id: str,
    components: Components,
    *,
    as_of: date | None = None,
    params: Mapping[str, Decimal] | None = None,
) -> MetricValue:
    """One metric over one scope's components, rounded by its registry rule."""
    metric = METRICS[metric_id]
    ctx = _Context(components, as_of, params or {})
    raw = ctx.ref(metric_id)
    coverage: Decimal | None = None
    if metric.coverage is not None:
        cov = ctx.ref(metric.coverage)
        coverage = cov if isinstance(cov, Decimal) else None
    return MetricValue(
        value=round_value(metric.rounding, raw),
        basis=metric.basis,
        coverage=coverage,
        as_of=as_of,
        derivation_version=DERIVATION_VERSION,
        partial=raw is not None and coverage is not None and coverage < ONE,
    )


def raw_value(
    metric_id: str,
    components: Components,
    *,
    as_of: date | None = None,
    given: Mapping[str, Decimal | None] | None = None,
    bases: Mapping[str, OrderBasis] | None = None,
) -> Value:
    """The unrounded value (for allocation sums that must add up before rounding).

    ``given`` hands in a derived metric a caller already holds as a sum (the covered
    ``contribution`` of a scope, the shown ``profit``); the registry formula of ``metric_id``
    then reads it instead of rebuilding it from every cost component. ``bases``: the order basis
    of a ``given`` part that counts đơn (D611; a ratio mixing placed and confirmed is None)."""
    ctx = _Context(components, as_of, {}, bases)
    ctx.memo.update(given or {})
    ctx.given = frozenset(given or ())
    return ctx.ref(metric_id)


def ratio_value(
    metric_id: str, *, bases: Mapping[str, OrderBasis] | None = None, **parts: Decimal | None
) -> Decimal | None:
    """The unrounded value of a ratio metric from its parts: a part named like a component is
    one, any other (``profit``, ``profit_per_order``, ...) is a derived metric the caller already
    holds (``raw_value``'s ``given``). ``None`` on an unknown part or a zero denominator. Callers
    must not divide the same operands themselves."""
    return ratio_of(metric_id, parts, bases=bases)


def ratio_of(
    metric_id: str,
    parts: Mapping[str, Decimal | None],
    *,
    bases: Mapping[str, OrderBasis] | None = None,
) -> Decimal | None:
    """:func:`ratio_value` with the parts as one mapping (callers that build them)."""
    components = {k: v for k, v in parts.items() if k in COMPONENTS}
    given = {k: v for k, v in parts.items() if k not in COMPONENTS}
    value = raw_value(metric_id, components, given=given, bases=bases)
    return value if isinstance(value, Decimal) else None


def ratio_float(metric_id: str, **parts: float | None) -> float | None:
    """:func:`ratio_value` for float callers (forecast / volatility / engine maths)."""
    value = ratio_of(
        metric_id, {k: None if v is None else Decimal(repr(v)) for k, v in parts.items()}
    )
    return None if value is None else float(value)


class RatioInvariantError(RuntimeError):
    """A ratio the caller's own guard promises is known came back ``None``: the guard and the
    registry disagree, which is a bug, never a figure to show (no 0 stands in)."""


def required_ratio(metric_id: str, invariant: str, **parts: Decimal | float | int) -> Decimal:
    """:func:`ratio_value` where an earlier guard of the caller already rules out a missing part
    and a zero denominator (``invariant`` names that guard); raises :class:`RatioInvariantError`
    instead of returning ``None``. ``float`` / ``int`` parts are read through ``repr``."""
    value = ratio_of(
        metric_id,
        {k: v if isinstance(v, Decimal) else Decimal(repr(v)) for k, v in parts.items()},
    )
    if value is None:
        raise RatioInvariantError(f"{metric_id} is unknown although {invariant}")
    return value


def change(value: Decimal | None, ref: Decimal | None) -> Decimal | None:
    """ "Thay đổi" = value ÷ ref − 1; ``None`` when either is missing or ref is 0."""
    if value is None or ref is None:
        return None
    ratio = safe_div(value, ref)
    return None if ratio is None else ratio - ONE


def per_day(metric_id: str, value: Decimal | None, days: int) -> Decimal | None:
    """ "/ ngày" of a summable metric; a ratio is the same per day and is refused."""
    if not METRICS[metric_id].summable:
        raise ValueError(f"{metric_id} is not summable: it has no per-day value")
    if value is None or days <= 0:
        return None
    return value / Decimal(days)


# -- kol_status (owner 2026-11-15: decided by the KOC's own data) ----------------------------


class KolState(StrEnum):
    effective = "Hiệu quả"
    not_effective = "Không hiệu quả"
    not_enough_data = "Chưa đủ dữ liệu"


@dataclass(frozen=True)
class KolStatus:
    state: KolState
    roi: Decimal | None
    low: Decimal | None
    high: Decimal | None


#: two-sided 90 % normal quantile
Z_90 = Decimal("1.6448536269514722")


def kol_status(
    order_net_profits: Sequence[Decimal], samples_cost: Decimal | None, commission: Decimal
) -> KolStatus:
    """The three states from a 90 % interval of ``roi_kol``.

    ``order_net_profits`` are the KOC's orders' net profits after commission over the period
    (n orders, sum P, mean m, sample standard deviation sd). With samples S and commission C,
    ``roi_kol = (P − S) ÷ (C + S) = (n·m − S) ÷ (C + S)``, which is increasing in m because
    C + S > 0. The interval of m is the closed-form normal approximation
    ``m ± z·sd ÷ √n`` (z = 1.645, two-sided 90 %); mapping both ends through the formula gives
    the interval of ``roi_kol``. No resampling, so the result is deterministic.

    **Hiệu quả** when the lower bound > 1, **Không hiệu quả** when the upper bound < 1, else
    **Chưa đủ dữ liệu** -- also when there are fewer than two orders (no spread) or C + S ≤ 0.
    """
    samples = samples_cost or ZERO
    denominator = commission + samples
    n = len(order_net_profits)
    total = sum(order_net_profits, ZERO)
    roi = safe_div(total - samples, denominator) if denominator > 0 else None
    if n < 2 or denominator <= 0:
        return KolStatus(KolState.not_enough_data, roi, None, None)
    mean = total / n
    var = sum(((p - mean) ** 2 for p in order_net_profits), ZERO) / (n - 1)
    half = Z_90 * var.sqrt() / Decimal(n).sqrt()
    low = (n * (mean - half) - samples) / denominator
    high = (n * (mean + half) - samples) / denominator
    if low > ONE:
        state = KolState.effective
    elif high < ONE:
        state = KolState.not_effective
    else:
        state = KolState.not_enough_data
    return KolStatus(state, roi, low, high)
