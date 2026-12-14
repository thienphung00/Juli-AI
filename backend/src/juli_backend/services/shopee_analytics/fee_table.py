"""The fee formula a Shopee line is charged when its order export carries no actual fee.

Order of authority (contract 4 / 13): the order export's actual fees win; else a
``platform_fee_formulas`` row for the item's category; else the code-level seed below
(``shopee_vn_non_mall`` with the fixed-fee rate of the item's category, contract 10a); else the
shop default rate, flagged ``default_assumed``. Every choice reports where the rate came from.

The seed is shop B's categories from the 23/05/2026 non-Mall table (VAT incl.). It is a stop-gap
until ``platform_fee_formulas`` rows exist; a database row for the same category wins.

Learning (owner 2026-12-03): the DB holds no category for a shop's items, so the phí cố định rate
is learned PER ITEM from the shop's own settled single-item orders (newest rows weigh most), and
the order of authority for a rate is: DB row > learned > seed category > name hint > default. The
PiShip line is a per-shop flat amount per order from an effective date, learned from the shop's
settled orders (``fee_piship``); a shop with no such rows gets none. Every number (rates, minimum
rows, windows) lives in ``services/metrics/registry.py``.

Known open item: Shopee charges the fixed fee and the 6 % payment fee on the price after
round-amount shop vouchers but before irregular (percent-type) vouchers; the formula takes every
voucher off. That voucher-base rule is HELD (owner 2026-12-03) until the voucher type is
confirmed from raw order data, so it is not implemented here.

All fee constants are imported from the registry; none is defined here.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from statistics import median
from typing import Any

from juli_backend.services.metrics.registry import (
    FEE_DEFAULT_FIXED_RATE,
    FEE_ENROLLED_SHARE,
    FEE_INFRASTRUCTURE_VND,
    FEE_ITEM_HALF_LIFE_DAYS,
    FEE_ITEM_MIN_ORDERS,
    FEE_ITEM_RATE_STEP,
    FEE_LEARN_DAYS,
    FEE_LEARN_MIN_ROWS,
    FEE_NAME_HINTS,
    FEE_SEED_CATEGORY_RATES,
    FEE_SEED_EFFECTIVE_FROM,
    FEE_SEED_VERSION,
)
from juli_backend.services.shopee_profit.fees import (
    FeeBase,
    FeeComponent,
    FeeFormula,
    FeeKind,
    FeeSchedule,
    shopee_vn_non_mall,
)
from juli_backend.services.shopee_profit.income import FEE_PISHIP

SEED_EFFECTIVE_FROM = FEE_SEED_EFFECTIVE_FROM
SEED_VERSION = FEE_SEED_VERSION
#: Fixed-fee rate when neither a category nor a name hint is known (median of the seed).
DEFAULT_FIXED_FEE_RATE = FEE_DEFAULT_FIXED_RATE

SOURCE_DB = "platform_fee_formulas"
SOURCE_LEARNED_ITEM = "learned_item"
SOURCE_SEED_CATEGORY = "seed_category"
SOURCE_SEED_NAME_HINT = "seed_name_hint"
SOURCE_DEFAULT = "default_assumed"


@dataclass(frozen=True)
class CategoryRate:
    path: tuple[str, ...]
    rate: Decimal


# Contract 10a (values: registry ``FEE_SEED_CATEGORY_RATES`` / ``FEE_NAME_HINTS``).
SEED_CATEGORIES: tuple[CategoryRate, ...] = tuple(
    CategoryRate(path, rate) for path, rate in FEE_SEED_CATEGORY_RATES
)

#: Product-name hints for items whose category is not stored yet (contract 10a "likely" rows).
#: Matched on the accent-stripped lower-case name; first hit wins.
NAME_HINTS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = tuple(
    (words, SEED_CATEGORIES[i].path) for words, i in FEE_NAME_HINTS
)


def fold(text: str) -> str:
    """Lower-case, accent-stripped, for matching Vietnamese names and categories."""
    decomposed = unicodedata.normalize("NFD", text.replace("đ", "d").replace("Đ", "D"))
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower().strip()


@dataclass(frozen=True)
class RateChoice:
    rate: Decimal
    source: str
    category: tuple[str, ...] | None = None


def _path_key(path: Sequence[str]) -> tuple[str, ...]:
    return tuple(fold(p) for p in path)


_SEED_BY_PATH: dict[tuple[str, ...], Decimal] = {_path_key(c.path): c.rate for c in SEED_CATEGORIES}


def choose_fixed_fee_rate(
    category_path: Sequence[str] | None,
    name: str | None,
    *,
    default: Decimal = DEFAULT_FIXED_FEE_RATE,
    learned: Decimal | None = None,
) -> RateChoice:
    """The phí cố định rate for an item: the rate learned from the shop's own settled orders
    (``learned``) first, then the category path (longest match), then a name hint, then the shop
    default (flagged). A ``platform_fee_formulas`` row beats all of these (the caller's)."""
    if learned is not None:
        return RateChoice(learned, SOURCE_LEARNED_ITEM, None)
    if category_path:
        key = _path_key(category_path)
        for end in range(len(key), 0, -1):
            hit = _SEED_BY_PATH.get(key[:end])
            if hit is not None:
                return RateChoice(hit, SOURCE_SEED_CATEGORY, tuple(category_path[:end]))
    if name:
        folded = fold(name)
        for words, path in NAME_HINTS:
            if any(re.search(rf"\b{re.escape(w)}", folded) for w in words):
                return RateChoice(_SEED_BY_PATH[_path_key(path)], SOURCE_SEED_NAME_HINT, path)
    return RateChoice(default, SOURCE_DEFAULT, None)


def seed_schedule(rate: Decimal) -> FeeSchedule:
    return FeeSchedule((shopee_vn_non_mall(rate, SEED_EFFECTIVE_FROM),))


SERVICE_FEE_CODE = "phi_dich_vu"
#: Fewest income rows a shop's phí dịch vụ rate is learned from, and the share of them that
#: must carry the fee for the shop to count as enrolled (Voucher / Freeship Xtra).
SERVICE_MIN_ROWS = FEE_LEARN_MIN_ROWS
SERVICE_ENROLLED_SHARE = FEE_ENROLLED_SHARE


def learn_service_rate(
    rows: Iterable[tuple[Decimal | None, Decimal | None, Decimal | None, Decimal | None]],
) -> Decimal | None:
    """F4: the shop's phí dịch vụ rate (Voucher / Freeship Xtra) learned from income-file rows
    ``(product price, Phí Dịch Vụ, phí hạ tầng, Voucher Xtra)``. A row's service part is its
    Voucher Xtra when the file states it, else Phí Dịch Vụ minus the infrastructure fee (the
    stated one, else the 3.000đ the formula has as its own component), never below 0. The rate is
    the parts' total / the prices' total over the rows that carry one. None = the shop is not
    enrolled (too few rows, or under half of them carry the fee)."""
    parts: list[tuple[Decimal, Decimal]] = []
    for price, service, infra, xtra in rows:
        if price is None or price <= 0:
            continue
        if xtra is not None:
            part = xtra
        elif service is not None:
            part = max(
                service - (infra if infra is not None else FEE_INFRASTRUCTURE_VND), Decimal(0)
            )
        else:
            continue
        parts.append((price, part))
    if len(parts) < SERVICE_MIN_ROWS:
        return None
    charged = [(p, f) for p, f in parts if f > 0]
    if Decimal(len(charged)) / Decimal(len(parts)) < SERVICE_ENROLLED_SHARE:
        return None
    rate = sum((f for _, f in charged), Decimal(0)) / sum((p for p, _ in charged), Decimal(0))
    rate = rate.quantize(Decimal("0.0001"))
    return rate if Decimal(0) < rate < 1 else None


SERVICE_LEARN_DAYS = FEE_LEARN_DAYS


def _service_part(
    service: Decimal | None, infra: Decimal | None, xtra: Decimal | None
) -> Decimal | None:
    if xtra is not None:
        return xtra
    if service is None:
        return None
    return max(service - (infra if infra is not None else FEE_INFRASTRUCTURE_VND), Decimal(0))


def learn_service_rate_recent(
    rows: Iterable[
        tuple[date | None, Decimal | None, Decimal | None, Decimal | None, Decimal | None]
    ],
) -> Decimal | None:
    """F4: :func:`learn_service_rate` over the income rows ``(paid day, price, Phí Dịch Vụ, infra,
    Xtra)`` since the shop's first row that carries the fee, or the newest 90 days, whichever is
    shorter, so rows from before it joined the programme never dilute the rate."""
    dated = [r for r in rows if r[0] is not None]
    if not dated:
        return None
    newest = max(r[0] for r in dated if r[0] is not None)
    carrying = [
        r[0]
        for r in dated
        if r[0] is not None and (_service_part(r[2], r[3], r[4]) or Decimal(0)) > 0
    ]
    if not carrying:
        return None
    start = max(min(carrying), newest - timedelta(days=SERVICE_LEARN_DAYS))
    return learn_service_rate(
        (price, service, infra, xtra)
        for day, price, service, infra, xtra in dated
        if day is not None and day >= start
    )


def with_service_fee(schedule: FeeSchedule, rate: Decimal | None) -> FeeSchedule:
    """``schedule`` with the phí dịch vụ component added to every version (on the order value
    after discounts); unchanged when the shop is not enrolled or a version already has it."""
    if rate is None:
        return schedule
    service = FeeComponent(
        SERVICE_FEE_CODE, FeeKind.PCT, FeeBase.ITEM_AFTER_SELLER_PROMO, rate=rate
    )
    return FeeSchedule(
        tuple(
            v
            if any(c.code == SERVICE_FEE_CODE for c in v.components)
            else FeeFormula(v.effective_from, (*v.components, service))
            for v in schedule.versions
        )
    )


@dataclass(frozen=True)
class PiShipLine:
    """The shop's PiShip line: a flat amount per order for orders created from ``effective_from``
    (learned from its own settlements, ``order_settlements.fee_piship``)."""

    amount: Decimal
    effective_from: date


def learn_piship_line_recent(
    rows: Iterable[tuple[date | None, Decimal | None]],
) -> PiShipLine | None:
    """The shop's PiShip line from its settled orders ``(order day, fee_piship)``. The window
    starts at the shop's first order that carries the fee, or the newest 90 days, whichever is
    shorter. Enrolled only with enough orders in it, at least half of them carrying the fee; the
    amount is the median charge (a flat per-order line), the effective date the first order day
    charged that amount. None = not enrolled (the shop gets no PiShip component)."""
    dated = [(d, f) for d, f in rows if d is not None]
    carrying = [(d, f) for d, f in dated if f is not None and f > 0]
    if not carrying:
        return None
    newest = max(d for d, _ in dated)
    start = max(min(d for d, _ in carrying), newest - timedelta(days=FEE_LEARN_DAYS))
    window = [(d, f) for d, f in dated if d >= start]
    charged = [f for _, f in window if f is not None and f > 0]
    if len(window) < FEE_LEARN_MIN_ROWS or len(charged) < FEE_LEARN_MIN_ROWS:
        return None
    if Decimal(len(charged)) / Decimal(len(window)) < FEE_ENROLLED_SHARE:
        return None
    amount = Decimal(median(charged)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    if amount <= 0:
        return None
    first = min(d for d, f in carrying if f is not None and f.quantize(Decimal(1)) == amount)
    return PiShipLine(amount, first)


def with_piship_fee(schedule: FeeSchedule, line: PiShipLine | None) -> FeeSchedule:
    """``schedule`` with the learned PiShip amount added as a per-order fixed component from the
    line's effective date on (a version starts there, so earlier orders get none); unchanged when
    the shop has no line or any version already states PiShip (applied once)."""
    if line is None or any(c.code == FEE_PISHIP for v in schedule.versions for c in v.components):
        return schedule
    piship = FeeComponent(FEE_PISHIP, FeeKind.FIXED, amount=line.amount)
    out: list[FeeFormula] = []
    for day in sorted({v.effective_from for v in schedule.versions} | {line.effective_from}):
        base = schedule.formula_on(day)
        if base is None:
            continue
        out.append(
            FeeFormula(
                day, (*base.components, piship) if day >= line.effective_from else base.components
            )
        )
    return FeeSchedule(tuple(out))


@dataclass(frozen=True)
class ItemRateLearning:
    """Per-item phí cố định rates learned from settled orders; ``not_learned`` maps an item with
    too few orders (or no usable rate) to its order count: those fall back to the seed."""

    rates: Mapping[str, Decimal]
    not_learned: Mapping[str, int]


def learn_item_rates(
    rows: Iterable[tuple[date | None, str, Decimal | None, Decimal | None]],
) -> ItemRateLearning:
    """Each item's phí cố định rate from its settled SINGLE-item orders ``(order day, item id,
    fee_fixed, fee base = price after seller promotions)``: Σ w·fee ÷ Σ w·base over the newest 90
    days, an order's weight halving every 7 days of age, so a rate change shows quickly. An item
    with fewer than 10 orders in the window is not learned. The rate is rounded to half a point."""
    dated = [
        (d, item, f, b)
        for d, item, f, b in rows
        if d is not None and f is not None and f > 0 and b is not None and b > 0
    ]
    if not dated:
        return ItemRateLearning({}, {})
    start = max(d for d, *_ in dated) - timedelta(days=FEE_LEARN_DAYS)
    by_item: dict[str, list[tuple[date, Decimal, Decimal]]] = defaultdict(list)
    for d, item, f, b in dated:
        if d >= start and f is not None and b is not None:
            by_item[item].append((d, f, b))
    rates: dict[str, Decimal] = {}
    not_learned: dict[str, int] = {}
    for item, orders in by_item.items():
        rate = _weighted_rate(orders) if len(orders) >= FEE_ITEM_MIN_ORDERS else None
        if rate is None:
            not_learned[item] = len(orders)
        else:
            rates[item] = rate
    return ItemRateLearning(rates, not_learned)


def _weighted_rate(orders: Sequence[tuple[date, Decimal, Decimal]]) -> Decimal | None:
    newest = max(d for d, _, _ in orders)
    fee_sum = base_sum = Decimal(0)
    for d, fee, base in orders:
        weight = Decimal(repr(0.5 ** ((newest - d).days / FEE_ITEM_HALF_LIFE_DAYS)))
        fee_sum += weight * fee
        base_sum += weight * base
    if base_sum <= 0:
        return None
    steps = (fee_sum / base_sum / FEE_ITEM_RATE_STEP).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    rate = steps * FEE_ITEM_RATE_STEP
    return rate if Decimal(0) < rate < 1 else None


@dataclass(frozen=True)
class FeeLearning:
    """Everything learned from a shop's settlements that moves its fee estimate."""

    service_rate: Decimal | None = None
    piship: PiShipLine | None = None
    item_rates: Mapping[str, Decimal] = field(default_factory=dict)
    not_learned: Mapping[str, int] = field(default_factory=dict)

    @property
    def stamp(self) -> str:
        return fee_stamp(self.service_rate, self.piship, self.item_rates)


def fee_stamp(
    service_rate: Decimal | None, piship: PiShipLine | None, item_rates: Mapping[str, Decimal]
) -> str:
    """The text a stored day carries for the fee estimate it used; another stamp = stale day.
    ``"none"`` / the service rate alone when nothing else is learned (so shops without a PiShip
    line or learned items keep their old stamp and no day goes stale)."""
    parts = ["none" if service_rate is None else str(service_rate)]
    if piship is not None:
        parts.append(f"piship={piship.amount}@{piship.effective_from.isoformat()}")
    if item_rates:
        text = ",".join(f"{k}={v}" for k, v in sorted(item_rates.items()))
        parts.append("items=" + hashlib.sha256(text.encode()).hexdigest()[:8])
    return ";".join(parts)


def formula_from_components(
    effective_from: date, components: Sequence[Mapping[str, Any]]
) -> FeeFormula:
    """A ``platform_fee_formulas.components`` list -> :class:`FeeFormula`."""
    built: list[FeeComponent] = []
    for c in components:
        kind = FeeKind(c["kind"])
        built.append(
            FeeComponent(
                code=str(c["code"]),
                kind=kind,
                base=FeeBase(c.get("base", FeeBase.BUYER_PAID.value)),
                rate=Decimal(str(c["rate"])) if c.get("rate") is not None else None,
                amount=Decimal(str(c["amount"])) if c.get("amount") is not None else None,
                cap=Decimal(str(c["cap"])) if c.get("cap") is not None else None,
            )
        )
    return FeeFormula(effective_from, tuple(built))


@dataclass(frozen=True)
class FormulaRow:
    """One ``platform_fee_formulas`` row, detached from the ORM."""

    category_path: tuple[str, ...]
    effective_from: date
    components: tuple[Mapping[str, Any], ...]


def schedule_from_rows(
    rows: Sequence[FormulaRow], category_path: Sequence[str] | None
) -> FeeSchedule | None:
    """The versions of the longest-matching category (``[]`` = platform default); None if no
    row applies."""
    key = _path_key(category_path or ())
    best: tuple[int, list[FormulaRow]] | None = None
    for end in range(len(key), -1, -1):
        match = [r for r in rows if _path_key(r.category_path) == key[:end]]
        if match:
            best = (end, match)
            break
    if best is None:
        return None
    versions = {
        r.effective_from: formula_from_components(r.effective_from, r.components) for r in best[1]
    }
    return FeeSchedule(tuple(versions.values()))
