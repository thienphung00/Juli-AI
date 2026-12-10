"""The production read-back port (D418 (3)): is a failed write's change already on TikTok?

One read-only GetProduct through the shop's own guarded read resources. The write's title /
description (``tool_executions.payload_json``) are compared, as hashes, with what TikTok shows.
A write with neither field, an unreadable product or a refused read is "not landed": the retry
then runs (the ledger's idempotency keeps a retried write from writing twice).
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Mapping

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.models.models import ToolExecution
from juli_backend.services.tiktok_cards.match import MATCHED_FIELDS

logger = logging.getLogger(__name__)


def landed_in(detail: Mapping[str, object] | None, payload: Mapping[str, object]) -> bool:
    """Pure: every title / description the write carried is what TikTok now shows."""
    from juli_backend.services.product_history.normalize import (
        ProductFields,
        field_value_hash,
        normalize_detail,
    )

    wanted = {f: payload[f] for f in MATCHED_FIELDS if payload.get(f) is not None}
    if not wanted or detail is None:
        return False
    state = ProductFields.of(
        normalize_detail(detail, product_id=str(payload.get("product_id") or ""))
    )
    return all(field_value_hash(f, v) == state.field_hash(f) for f, v in wanted.items())


class TikTokReadBack:
    """``jobs.ReadBack`` over the shop's guarded read resources (read-only)."""

    async def landed(
        self, session: AsyncSession, shop_id: uuid.UUID, execution: ToolExecution
    ) -> bool:
        from juli_backend.services.agent import composition

        try:
            payload = json.loads(execution.payload_json or "{}")
        except json.JSONDecodeError:
            return False
        product_id = str(payload.get("product_id") or "") if isinstance(payload, Mapping) else ""
        if not product_id:
            return False
        try:
            resources = await composition.build_read_resources(session, shop_id)
            detail = await asyncio.to_thread(composition.read_listing_detail, resources, product_id)
            return landed_in(detail, payload)
        except Exception as exc:  # no credential, a malformed body: not landed, the retry runs
            logger.warning("tiktok_card_read_back_failed", extra={"error_type": type(exc).__name__})
            return False
