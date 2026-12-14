"""Parity producer: the Connector reader -> dataset map the backend keeps in step.

The Connector's ``READER_DATASETS`` (Shopee platform config) must equal this map; a vitest file
in the Connector package compares them (split Phase 2, a3).
"""

from __future__ import annotations

OUTPUT = "parity/connector_reader_datasets.json"


def build() -> dict | list:
    from juli_backend.services.shopee_recommendations import connector_state

    return {reader: list(datasets) for reader, datasets in connector_state.READER_DATASETS.items()}
