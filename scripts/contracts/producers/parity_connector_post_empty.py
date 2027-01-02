"""Parity producer: the datasets the Connector posts even when Shopee answers with no rows.

The freshness alert (``services/ingest/freshness.py``) calls such a dataset quiet on its post age
alone; the Connector's ``POST_EMPTY_DATASETS`` (Shopee platform config) must equal this list, and
a vitest file in the Connector package compares them (split Phase 2).
"""

from __future__ import annotations

OUTPUT = "parity/connector_post_empty.json"


def build() -> dict | list:
    from juli_backend.services.ingest import freshness

    return sorted(freshness.CONNECTOR_POST_EMPTY)
