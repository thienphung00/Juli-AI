"""``contracts/metric-registry.json``: every metric of services/metrics/registry.py."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from decimal import Decimal
from enum import Enum
from typing import Any

OUTPUT = "metric-registry.json"


def _plain(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Decimal):
        return str(value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: _plain(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, Mapping):
        return {str(_plain(k)): _plain(v) for k, v in value.items()}
    if isinstance(value, (set, frozenset)):
        return sorted((_plain(v) for v in value), key=str)
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def build() -> dict:
    from juli_backend.services.metrics.registry import DERIVATION_VERSION, METRICS

    return {
        "derivation_version": DERIVATION_VERSION,
        "metrics": {metric_id: _plain(metric) for metric_id, metric in METRICS.items()},
    }
