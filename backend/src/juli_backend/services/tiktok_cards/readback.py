"""The production read-back port (D418 (3), D420 F2/F3): did a failed write land on TikTok?

One read-only GetProduct through the shop's own guarded read resources. The write's title,
description, per-SKU price and cover URI (``tool_executions.payload_json``) are compared with
what TikTok shows (``compare``). A price row's opaque ``sku_ref`` is resolved through the
writing run's own closed map (``sku_ref_map`` over ``workflow_runs.state.product_detail``, the
same map the write used, B9). A refused or failed read, a missing credential, an unreadable
body or a write with no comparable field is ``undecidable``: the job never re-writes on it, it
reads again at the next tick (``jobs``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.models import ToolExecution, WorkflowRun
from juli_backend.services.tiktok_cards.compare import UNDECIDABLE, compare, wanted_of

logger = logging.getLogger(__name__)


def verdict_of(
    detail: Mapping[str, Any] | None,
    payload: Mapping[str, Any],
    sku_refs: Mapping[str, str] | None = None,
) -> str:
    """Pure: ``landed`` / ``not_landed`` / ``undecidable`` for one write against a GetProduct
    (``sku_refs``: the writing run's closed ``sku_ref`` map, when known)."""
    from juli_backend.services.product_history.normalize import ProductFields, normalize_detail

    wanted = wanted_of(payload, sku_refs)
    if not wanted or not isinstance(detail, Mapping):
        return UNDECIDABLE
    try:
        normalized = normalize_detail(detail, product_id=str(payload.get("product_id") or ""))
    except (ValueError, TypeError, KeyError):
        return UNDECIDABLE
    return compare(ProductFields.of(normalized), wanted, normalized.skus)


class TikTokReadBack:
    """``jobs.ReadBack`` over the shop's guarded read resources (read-only)."""

    async def verdict(
        self, session: AsyncSession, shop_id: uuid.UUID, execution: ToolExecution
    ) -> str:
        from juli_backend.services.agent import composition

        try:
            payload = json.loads(execution.payload_json or "{}")
        except (json.JSONDecodeError, TypeError):
            return UNDECIDABLE
        if not isinstance(payload, Mapping) or not payload.get("product_id"):
            return UNDECIDABLE
        try:
            resources = await composition.build_read_resources(session, shop_id)
            detail = await asyncio.to_thread(
                composition.read_listing_detail, resources, str(payload["product_id"])
            )
        except Exception as exc:  # no credential, a refused read: undecidable, read again later
            logger.warning("tiktok_card_read_back_failed", extra={"error_type": type(exc).__name__})
            return UNDECIDABLE
        return verdict_of(detail, payload, await run_sku_refs(session, execution.workflow_run_id))


async def run_sku_refs(session: AsyncSession, run_id: uuid.UUID | None) -> dict[str, str]:
    """The closed ``sku_ref`` map of the run that wrote (``{}`` when unknown): built, like the
    executor's, from the run's product read kept in its state."""
    from juli_backend.services.agent.tools.product import sku_ref_map

    if run_id is None:
        return {}
    state = await session.scalar(select(WorkflowRun.state).where(WorkflowRun.id == run_id))
    return sku_ref_map(state.get("product_detail") if isinstance(state, Mapping) else None)
