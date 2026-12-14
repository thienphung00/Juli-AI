"""Parity producer: the metric registry the web's generated contract must mirror.

The web's ``registry.generated.ts`` (written by ``scripts/gen_metric_contract.py``) is compared to
this by a vitest file in the demo app, so a registry change without a regeneration fails there
(split Phase 2, a3; metric-registry doc section 10).
"""

from __future__ import annotations

OUTPUT = "parity/metric_registry.json"


def _rendered_ts() -> str:
    import importlib.util
    from pathlib import Path

    script = Path(__file__).resolve().parents[2] / "gen_metric_contract.py"
    spec = importlib.util.spec_from_file_location("gen_metric_contract", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.render()


def build() -> dict | list:
    from juli_backend.services.capabilities import CAPABILITIES
    from juli_backend.services.metrics.registry import (
        DERIVATION_VERSION,
        METRICS,
        Comparison,
        Rounding,
        Unit,
    )

    return {
        "capability_ids": list(CAPABILITIES),
        "comparison_kinds": [c.value for c in Comparison],
        "derivation_version": DERIVATION_VERSION,
        "metrics": [
            {
                "id": m.id,
                "label_vi": m.label_vi,
                "unit": m.unit.value,
                "rounding": m.rounding.value,
                "summable": m.summable,
            }
            for m in METRICS.values()
        ],
        "rendered_ts": _rendered_ts(),
        "roundings": [r.value for r in Rounding],
        "units": [u.value for u in Unit],
    }
