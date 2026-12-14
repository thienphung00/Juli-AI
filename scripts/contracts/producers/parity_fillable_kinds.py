"""Parity producer: the change kinds the fill queue can queue.

The web's ``FILLABLE_CHANGE_KINDS`` (shopee-decisions model) must equal this list; the vitest
file next to that module compares them (split Phase 2, a3).
"""

from __future__ import annotations

OUTPUT = "parity/fillable_kinds.json"


def build() -> dict | list:
    from juli_backend.services.shopee_recommendations import fill_queue

    return sorted(fill_queue._KIND_OF)
