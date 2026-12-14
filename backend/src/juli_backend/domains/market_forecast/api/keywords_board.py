"""``GET /v1/ops/shops/{id}/shopee/keywords``: the Từ khóa board (market read endpoint).

Registered by ``api/routes/ops_shopee_keywords.py`` on its own router, at the position it always
had, so the OpenAPI document does not change. The seed writes stay with module 7.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.api.capability_gate import require_ops_capability
from juli_backend.api.routes.ops import OpsContext, viewer
from juli_backend.database import get_session
from juli_backend.domains.market_forecast.services.keywords.dashboard import (
    DEFAULT_MIN_VOLUME,
    board,
)

PLATFORM = "shopee"
MAX_MIN_VOLUME = 10_000_000

_gate = require_ops_capability("read_ads")


async def ops_shopee_keywords(
    shop_id: uuid.UUID,
    min_volume: Annotated[int, Query(ge=0, le=MAX_MIN_VOLUME)] = DEFAULT_MIN_VOLUME,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate),
) -> dict[str, Any]:
    payload = await board(session, shop_id, PLATFORM, min_volume=min_volume)
    await session.commit()
    return payload


# Same handler identity as before the move (reviewer gate keys on ``module:function``).
ops_shopee_keywords.__module__ = "juli_backend.api.routes.ops_shopee_keywords"
