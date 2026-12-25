"""ETL-B10 (D650): a product the day list omits answers explicit zeros on its traffic page.

Connector 0.3.52 reads ``traffic/details`` for every active product each day; for a product with no
product-card impression that day Shopee answers zeros (capture_cache shopee-item-traffic-zero-1225).
Its ``item_traffic_sources`` row must store a real 0 for views and clicks, and a count the row
does not carry must stay unknown (``None``), never 0. Made-up ids.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from juli_backend.services.ingest import mapping

DAY = date(2026, 12, 2)


def _row(**counts: Any) -> Any:
    spec = mapping.dataset_spec("shopee", "item_traffic_sources")
    assert spec is not None
    return spec, spec.row_model.model_validate(
        {"date": DAY.isoformat(), "item_id": "31", "l1": "product_card", "l2": "total", **counts}
    )


def test_an_explicit_zero_answer_stores_zero_views_and_clicks() -> None:
    spec, row = _row(
        sales=0,
        orders=0,
        units=0,
        buyers=0,
        product_impressions=0,
        unique_product_impressions=0,
        product_clicks=0,
        unique_product_clicks=0,
    )
    (normalized,) = mapping.normalize_rows(spec, [row])
    assert normalized.item_id == "31"
    assert normalized.day == DAY
    assert normalized.kpis["impressions"] == Decimal(0)
    assert normalized.kpis["clicks"] == Decimal(0)
    assert normalized.kpis["orders"] == Decimal(0)


def test_a_count_the_answer_did_not_carry_stays_unknown() -> None:
    # the Connector leaves out a count Shopee marked -1000000 (undefined)
    spec, row = _row(product_impressions=0, orders=0)
    (normalized,) = mapping.normalize_rows(spec, [row])
    assert normalized.kpis["impressions"] == Decimal(0)
    assert normalized.kpis.get("clicks") is None


@pytest.mark.parametrize("sentinel", [-1_000_000])
def test_the_sentinel_is_never_stored_as_a_number(sentinel: int) -> None:
    spec = mapping.dataset_spec("shopee", "item_traffic_sources")
    assert spec is not None
    with pytest.raises(ValueError) as excinfo:
        spec.row_model.model_validate(
            {
                "date": DAY.isoformat(),
                "item_id": "31",
                "l1": "product_card",
                "l2": "total",
                "product_clicks": sentinel,
            }
        )
    assert "product_clicks" in str(excinfo.value)
