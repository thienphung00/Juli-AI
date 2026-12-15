"""Parity producer: the one item-performance alias list (R0, D468, G32).

The Connector's Data Center item list names its traffic fields differently from the canonical
item-performance row; both sides read this one list (a vitest file in the Connector package
compares it, the backend test pins it).
"""

from __future__ import annotations

OUTPUT = "parity/connector_item_aliases.json"


def build() -> dict | list:
    from juli_backend.services.ingest.schemas import ITEM_PERFORMANCE_ALIASES

    return dict(ITEM_PERFORMANCE_ALIASES)
