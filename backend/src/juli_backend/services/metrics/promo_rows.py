"""Sums of the Connector 0.3.40 promotion datasets, one level / one funding per row (TD-22).

``flash_sale_product_daily`` carries a PRODUCT row (``model_id`` empty: the product's total, its
models included) and one row per MODEL of the same product and slot. Adding both counts the
sold units twice, so a sum reads one level per (day, slot, product): the product row when it
exists, else the sum of its model rows. ``voucher_daily`` carries the DVHT smart voucher
(ads-funded): it is ads, never a shop voucher figure. Both run before any registry id of
``flash_sale_product_*`` / ``voucher_*`` is read. Pure: no DB, no I/O.

A missing figure stays missing: a total is ``None`` when any row it adds has no value, never 0.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from juli_backend.services.metrics.components import Components

LEVEL_PRODUCT = "product"
LEVEL_MODEL = "model"

FLASH_FIELDS = ("gmv", "orders", "units", "impressions", "clicks")
VOUCHER_FIELDS = ("gmv", "orders", "units", "claims", "cost")


@dataclass(frozen=True)
class FlashProductRow:
    day: date
    flash_sale_id: str
    item_id: str
    level: str  # LEVEL_PRODUCT or LEVEL_MODEL
    model_id: str = ""
    values: Mapping[str, Decimal | None] = field(default_factory=dict)


@dataclass(frozen=True)
class VoucherRow:
    day: date
    promotion_id: str
    ads_funded: bool = False
    values: Mapping[str, Decimal | None] = field(default_factory=dict)


def _add(values: Iterable[Decimal | None]) -> Decimal | None:
    total = Decimal(0)
    for value in values:
        if value is None:
            return None
        total += value
    return total


def flash_product_rows(rows: Iterable[FlashProductRow]) -> list[FlashProductRow]:
    """One row per (day, slot, product): its product row, else its model rows folded into one.
    A repeated row (same key) counts once, the last one."""
    products: dict[tuple[date, str, str], FlashProductRow] = {}
    models: dict[tuple[date, str, str], dict[str, FlashProductRow]] = {}
    for row in rows:
        key = (row.day, row.flash_sale_id, row.item_id)
        if row.level == LEVEL_PRODUCT:
            products[key] = row
        else:
            models.setdefault(key, {})[row.model_id] = row
    out = list(products.values())
    for key, by_model in models.items():
        if key in products:
            continue  # the product row already holds its models
        values = {f: _add(r.values.get(f) for r in by_model.values()) for f in FLASH_FIELDS}
        out.append(FlashProductRow(key[0], key[1], key[2], LEVEL_PRODUCT, "", values))
    return out


def flash_product_totals(rows: Iterable[FlashProductRow]) -> Components:
    """Registry components ``flash_sale_product_<field>`` summed over the chosen level."""
    chosen = flash_product_rows(rows)
    if not chosen:
        return {f"flash_sale_product_{f}": None for f in FLASH_FIELDS}
    return {f"flash_sale_product_{f}": _add(r.values.get(f) for r in chosen) for f in FLASH_FIELDS}


def voucher_totals(rows: Iterable[VoucherRow], *, ads_funded: bool = False) -> Components:
    """Registry components ``voucher_<field>`` over the shop-funded vouchers (``ads_funded``
    selects the DVHT smart voucher instead); one row per (day, voucher)."""
    unique = {(r.day, r.promotion_id): r for r in rows if r.ads_funded is ads_funded}
    if not unique:
        return {f"voucher_{f}": None for f in VOUCHER_FIELDS}
    return {f"voucher_{f}": _add(r.values.get(f) for r in unique.values()) for f in VOUCHER_FIELDS}
