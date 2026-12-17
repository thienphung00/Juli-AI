"""The per-variation stock history (Part S): the writer lives in the facts library.

``record`` / ``history_values`` are written by ingest (``juli_backend.facts.stock_history``,
R1.F7, D469 C3: the writer cannot sit in this domain, ingest is below it); the domain reads the
rows it wrote. The names below are the same objects, kept at this path.
"""

from __future__ import annotations

from juli_backend.facts.stock_history import (
    CHUNK,
    STATUS_ACTIVE,
    STATUS_UNLISTED,
    history_values,
    record,
)

__all__ = ["CHUNK", "STATUS_ACTIVE", "STATUS_UNLISTED", "history_values", "record"]
