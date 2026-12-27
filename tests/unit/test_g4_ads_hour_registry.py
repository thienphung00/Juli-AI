"""G4-hourly-ads (D711, D722): the registry names Shopee's ads-by-hour sources and their ONE loader,
outside ``METRICS`` and the generated contract."""

from __future__ import annotations

import importlib

from juli_backend.facts import ads_hours
from juli_backend.services.ingest.mapping import dataset_spec
from juli_backend.services.metrics import registry
from juli_backend.services.metrics.registry import Platform


def test_the_sources_are_shopee_only_rows_of_a_real_dataset() -> None:
    rows = registry.ADS_HOUR_SOURCES
    assert set(rows) == {"ads_hour_orders", "ads_hour_gmv", "ads_hour_cost"}
    for metric_id, spec in rows.items():
        assert spec.dataset == ads_hours.ADS_HOURLY, metric_id
        assert dataset_spec("shopee", spec.dataset) is not None, metric_id
        assert spec.available_on == frozenset({Platform.shopee}), metric_id
        assert "one basis per shop-day" in spec.note and "ads_hour_00" in spec.note, metric_id


def test_the_registry_names_the_loader_and_it_exists() -> None:
    dotted = registry.ADS_HOUR_SOURCE["ads_by_hour"]
    assert dotted == "facts.ads_hours.load_ads_by_hour"
    module, name = dotted.rsplit(".", 1)
    assert getattr(importlib.import_module(f"juli_backend.{module}"), name) is (
        ads_hours.load_ads_by_hour
    )


def test_nothing_enters_metrics() -> None:
    for key in registry.ADS_HOUR_SOURCES:
        assert key not in registry.METRICS, f"{key} must stay outside METRICS"
