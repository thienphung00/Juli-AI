"""Parity producer: every dataset the Connector posts, with the first Connector version posting it.

The freshness alert (``services/ingest/freshness.py``) expects these datasets from a shop's
Connector; the Connector's own dataset lists (Shopee platform config: the mydata ``DATASETS`` and
the readers' ``READER_DATASETS`` and the rest it posts) must name exactly these, and a vitest file
in the Connector package compares them (split Phase 2).
"""

from __future__ import annotations

OUTPUT = "parity/connector_datasets.json"


def build() -> dict | list:
    from juli_backend.services.ingest import freshness

    return dict(sorted(freshness.CONNECTOR_DATASETS_SINCE.items()))
