"""In-transaction hooks of ingest (L0) that a level above it answers (ETL-R2).

Ingest never imports the levels above it. Where an ingest write must be answered INSIDE the same
transaction (not after the commit, like ``shop.ingested``), ingest calls a hook here and the level
above registers the answer at its composition root (``workers/tasks/shop_chain.py``, imported by
the worker's task package and by the API at startup).

* :func:`tokens_retired`: Connector tokens just died (revoked, superseded) or rotated; the fill
  queue frees (or moves) their job leases at once (batch-1124-a C3).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

TokensRetired = Callable[..., Awaitable[Any]]
_tokens_retired: list[TokensRetired] = []


def on_tokens_retired(listener: TokensRetired) -> None:
    """Register ``listener(session, *, shop_id, token_ids, to_token)`` (idempotent)."""
    if listener not in _tokens_retired:
        _tokens_retired.append(listener)


def tokens_retired_listeners() -> tuple[TokensRetired, ...]:
    return tuple(_tokens_retired)


async def tokens_retired(
    session: AsyncSession,
    shop_id: uuid.UUID,
    token_ids: Iterable[uuid.UUID],
    *,
    to_token: uuid.UUID | None = None,
) -> None:
    ids = set(token_ids)
    if not ids:
        return
    if not _tokens_retired:
        logger.warning("tokens_retired_no_listener", extra={"shop_id": str(shop_id)})
    for listener in tuple(_tokens_retired):
        await listener(session, shop_id=shop_id, token_ids=ids, to_token=to_token)


__all__ = ["on_tokens_retired", "tokens_retired", "tokens_retired_listeners"]
