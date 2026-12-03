"""batch-1203 slice 2 part C: a price card whose variation the catalogue has not read."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

from juli_backend.services.shopee_recommendations import fill_queue

NOW = datetime(2026, 12, 3, 3, 0, tzinfo=UTC)


def test_the_not_read_error_fits_the_error_column_and_differs_from_the_generic_one():
    assert len(fill_queue.ERR_PRICE_NOT_READ) <= 64
    assert fill_queue.ERR_PRICE_NOT_READ != fill_queue.ERR_PRICE


def test_empty_catalogue_with_a_percent_change_gives_the_specific_error():
    spec = {"variations": [{"variation_id": "v1", "change_pct": 5}]}
    payload, error = fill_queue.price_payload("1", spec, {}, {})
    assert payload == {}
    assert error == fill_queue.ERR_PRICE_NOT_READ


def test_a_missing_change_and_price_keeps_the_generic_error():
    spec = {"variations": [{"variation_id": "v1"}]}
    assert fill_queue.price_payload("1", spec, {}, {}) == ({}, fill_queue.ERR_PRICE)


def test_empty_catalogue_with_final_price_fills_with_no_old_price_and_a_marker():
    spec = {"variations": [{"variation_id": "v1", "final_price": 95_000}]}
    payload, error = fill_queue.price_payload("1", spec, {}, {})
    assert error is None
    assert payload["variations"] == [{"variation_id": "v1", "price": 95_000}]
    assert payload["old_prices"] == []
    assert payload["old_prices_known"] is False


def test_a_populated_catalogue_is_unchanged():
    catalog = {"v1": {"name": "Hộp 1", "selling": 100_000, "listed": 120_000}}
    spec = {"variations": [{"variation_id": "v1", "change_pct": 10}]}
    payload, error = fill_queue.price_payload("1", spec, {}, catalog)
    assert error is None
    assert payload["variations"] == [{"variation_id": "v1", "price": 110_000, "name": "Hộp 1"}]
    assert payload["old_prices"] == [{"variation_id": "v1", "price": 100_000, "name": "Hộp 1"}]
    assert payload["old_prices_known"] is True


async def test_the_enqueue_path_stores_the_specific_error_on_a_failed_job(monkeypatch):
    async def empty(session, shop_id, item_id):
        return {}

    monkeypatch.setattr(fill_queue, "catalog_variations", empty)
    card = {
        "change_kind": "price",
        "scope": {"level": "product", "product_ids": ["1001"]},
        "inputs": {},
        "versions": [
            {"version": 1, "spec": {"variations": [{"variation_id": "v1", "change_pct": 5}]}}
        ],
    }
    jobs = await fill_queue.build_jobs(
        None, uuid.uuid4(), SimpleNamespace(code="JC-0001"), card, 1, None, NOW
    )
    assert len(jobs) == 1
    assert jobs[0]["status"] == "failed"
    assert jobs[0]["error"] == fill_queue.ERR_PRICE_NOT_READ
