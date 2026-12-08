"""Batch 7 track D (b6-gap-drift-unwatched): TikTok returns, inventory and the analytics stage
are watched for drift like orders and products. Synthetic payloads only."""

from __future__ import annotations

import pytest

from juli_backend.integrations.tiktok import schema_expectations as sx
from juli_backend.integrations.tiktok.constants import (
    ANALYTICS_SHOP_SKUS_PERFORMANCE_PATH,
    INVENTORY_SEARCH_PATH,
    RETURN_SEARCH_PATH,
)


def _returns_page(**over):
    row = {
        "return_id": "r1",
        "order_id": "o1",
        "return_status": "RETURN_OR_REFUND_REQUEST_COMPLETE",
        "update_time": 1,
        "create_time": 1,
        "return_line_items": [{"order_line_item_id": "l1", "sku_id": "s1"}],
    }
    row.update(over)
    return {"return_orders": [{k: v for k, v in row.items() if v is not None}]}


def _inventory_page(**over):
    sku = {"id": "s1", "total_available_quantity": 3, "seller_sku": "X"}
    sku.update(over)
    sku = {k: v for k, v in sku.items() if v is not None}
    return {"inventory": [{"product_id": "p1", "skus": [sku]}]}


def test_a_clean_returns_and_inventory_answer_is_no_drift():
    assert sx.check_response_drift("POST", RETURN_SEARCH_PATH, _returns_page()) is None
    assert sx.check_response_drift("POST", INVENTORY_SEARCH_PATH, _inventory_page()) is None


@pytest.mark.parametrize(
    ("path", "page", "field"),
    [
        (RETURN_SEARCH_PATH, _returns_page(return_id=None), "return_orders[].return_id"),
        (RETURN_SEARCH_PATH, _returns_page(return_status=None), "return_orders[].return_status"),
        (INVENTORY_SEARCH_PATH, _inventory_page(id=None), "inventory[].skus[].id"),
    ],
)
def test_a_missing_required_field_is_a_hard_drift(path, page, field):
    check = sx.check_response_drift("POST", path, page)
    assert check is not None and check.hard
    assert field in check.hard_missing


def test_a_new_field_is_soft_for_returns_and_inventory():
    returns = sx.check_response_drift("POST", RETURN_SEARCH_PATH, _returns_page(brand_new=1))
    assert returns is not None and returns.soft and returns.dataset == "returns"
    stock = sx.check_response_drift("POST", INVENTORY_SEARCH_PATH, _inventory_page(brand_new=1))
    assert stock is not None and stock.soft and stock.dataset == "inventory"


def test_the_analytics_endpoints_feed_the_analytics_watch_and_never_stop_it():
    analytics = [e for e in sx.EXPECTATIONS if e.endpoint.split("/")[1] == "analytics"]
    assert analytics and {e.dataset for e in analytics} == {"analytics"}
    assert all(not e.required for e in analytics)
    watch = sx.DriftWatch("analytics")
    with sx.watching_drift(watch):
        sx.check_response_drift(
            "GET",
            ANALYTICS_SHOP_SKUS_PERFORMANCE_PATH,
            {
                "skus": [
                    {
                        "id": "1",
                        "product_id": "2",
                        "gmv": 1,
                        "sku_orders": 1,
                        "units_sold": 1,
                        "brand_new": 1,
                    }
                ]
            },
        )
    assert watch.responses == 1 and len(watch.soft) == 1 and watch.hard is None


def test_the_orchestrator_records_the_analytics_stage():
    import inspect

    from juli_backend.workers.services.polling import orchestrate

    src = inspect.getsource(orchestrate._poll)
    assert "DriftWatch(analytics_step.resource_attr)" in src
    assert "_record_poll_drift(" in src
