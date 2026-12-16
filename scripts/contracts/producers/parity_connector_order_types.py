"""Parity producer: which Shopee datasets carry an order type (``DatasetSpec.has_order_type``).

The backend refuses an order type on a dataset without one (``order_type_not_allowed``); the
Connector's parity test posts every mapper output and checks it against this map (D485).
"""

from __future__ import annotations

OUTPUT = "parity/connector_order_types.json"


def build() -> dict | list:
    from juli_backend.services.ingest import mapping

    return {
        dataset: spec.has_order_type
        for (platform, dataset), spec in sorted(mapping.DATASETS.items())
        if platform == "shopee"
    }
