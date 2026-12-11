"""TD-22 (G2): product and model rows of a Flash Sale product sum once; vouchers by funding."""

from __future__ import annotations

from datetime import date
from decimal import Decimal as D

from juli_backend.services.metrics.compute import evaluate
from juli_backend.services.metrics.promo_rows import (
    FlashProductRow,
    VoucherRow,
    flash_product_totals,
    voucher_totals,
)
from juli_backend.services.metrics.registry import METRICS

DAY = date(2026, 1, 5)


def _row(level: str, model: str = "", **v: int | None) -> FlashProductRow:
    values = {k: None if x is None else D(x) for k, x in v.items()}
    return FlashProductRow(DAY, "s1", "i1", level, model, values)


def test_product_and_model_rows_present_sum_once() -> None:
    rows = [
        _row("product", gmv=300, orders=3, units=4, impressions=10, clicks=2),
        _row("model", "m1", gmv=100, orders=1, units=1, impressions=5, clicks=1),
        _row("model", "m2", gmv=200, orders=2, units=3, impressions=5, clicks=1),
    ]
    totals = flash_product_totals(rows)
    assert totals["flash_sale_product_gmv"] == D(300)
    assert totals["flash_sale_product_units"] == D(4)


def test_model_rows_alone_fold_into_the_product() -> None:
    rows = [
        _row("model", "m1", gmv=100, orders=1, units=1, impressions=5, clicks=1),
        _row("model", "m2", gmv=200, orders=2, units=3, impressions=5, clicks=1),
    ]
    assert flash_product_totals(rows)["flash_sale_product_gmv"] == D(300)


def test_a_missing_model_figure_is_unknown_not_zero() -> None:
    rows = [_row("model", "m1", gmv=100), _row("model", "m2", gmv=None)]
    assert flash_product_totals(rows)["flash_sale_product_gmv"] is None
    assert flash_product_totals([])["flash_sale_product_gmv"] is None


def test_a_repeated_model_row_counts_once() -> None:
    rows = [_row("model", "m1", gmv=100), _row("model", "m1", gmv=100)]
    assert flash_product_totals(rows)["flash_sale_product_gmv"] == D(100)


def test_registry_ids_read_the_totals() -> None:
    totals = flash_product_totals([_row("product", gmv=300, impressions=10, clicks=2)])
    assert evaluate("flash_sale_product_gmv", totals).value == D(300)
    assert METRICS["flash_sale_product_ctr"].components == (
        "flash_sale_product_clicks",
        "flash_sale_product_impressions",
    )


def test_vouchers_exclude_the_ads_funded_one_and_dedupe() -> None:
    def vrow(pid: str, ads: bool, cost: int) -> VoucherRow:
        return VoucherRow(
            DAY, pid, ads, {f: D(cost) for f in ("gmv", "orders", "units", "claims", "cost")}
        )

    rows = [vrow("a", False, 50), vrow("a", False, 50), vrow("dvht", True, 900)]
    assert voucher_totals(rows)["voucher_cost"] == D(50)
    assert voucher_totals(rows, ads_funded=True)["voucher_cost"] == D(900)
    assert voucher_totals([])["voucher_cost"] is None
    assert evaluate("voucher_cost", voucher_totals(rows)).value == D(50)
