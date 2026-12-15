"""Parity producer: the lowest Connector release the server's skip_readers answer needs.

The Connector's ``package.json`` and ``manifest.json`` versions must not be below it; a vitest file
in the Connector package checks that (split Phase 2, a3).
"""

from __future__ import annotations

OUTPUT = "parity/connector_min_version.json"


def build() -> dict | list:
    from juli_backend.services.ingest import min_version

    # R0 (D468): ``dataset_floors`` is additive; the Connector's package-version check reads only
    # ``min_version``.
    return {
        "min_version": list(min_version.VERSION_0_3_39),
        "dataset_floors": {
            dataset: list(floor) for dataset, floor in sorted(min_version.DATASET_FLOORS.items())
        },
    }
