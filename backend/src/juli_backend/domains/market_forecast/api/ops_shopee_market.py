"""Juli Ops: "Giá thị trường" of one product (P92 B-10) -- the Ops mirror of
``demo_shopee_market``, Xem+, under ``/v1/ops/shops/{id}/shopee``."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.api.capability_gate import require_ops_capability
from juli_backend.api.routes import shopee_builder_common as common
from juli_backend.api.routes.ops import MaskedRoute, OpsContext, viewer
from juli_backend.database import get_session
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.domains.market_forecast.api import shopee_market_common as market

router = APIRouter(prefix="/ops", tags=["ops"], route_class=MaskedRoute)

_gate = require_ops_capability("read_shop_totals")
BASE = "/shops/{shop_id}/shopee"
AsOf = Annotated[date | None, Query()]


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _read(
    session: AsyncSession,
    shop_id: uuid.UUID,
    item_id: str,
    *,
    variation_id: str | None,
    price: float | None,
    as_of: date | None,
    closest: bool,
) -> dict[str, Any]:
    async with with_shop_scope(session, shop_id):
        return await market.h_market_price(
            session,
            shop_id,
            item_id,
            variation_id=variation_id,
            price=price,
            as_of=as_of,
            now=_now(),
            closest=closest,
        )


@router.get(BASE + "/products/{item_id}/market-price")
async def ops_market_price(
    shop_id: uuid.UUID,
    item_id: common.ItemPath,
    variation_id: market.VariationQuery = None,
    price: market.PriceQuery = None,
    as_of: AsOf = None,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate),
) -> dict[str, Any]:
    return await _read(
        session, shop_id, item_id, variation_id=variation_id, price=price, as_of=as_of, closest=True
    )


@router.get(BASE + "/builder/products/{item_id}/market-range")
async def ops_market_range(
    shop_id: uuid.UUID,
    item_id: common.ItemPath,
    variation_id: market.VariationQuery = None,
    price: market.PriceQuery = None,
    as_of: AsOf = None,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate),
) -> dict[str, Any]:
    return await _read(
        session,
        shop_id,
        item_id,
        variation_id=variation_id,
        price=price,
        as_of=as_of,
        closest=False,
    )


# The reviewer gate keys endpoints by ``module:function`` (api/reviewer.py). Keep the pre-move
# module name on the handlers until Phase 5, so the gate table and OpenAPI stay as they were.
for _route in router.routes:
    if isinstance(_route, APIRoute):
        _route.endpoint.__module__ = "juli_backend.api.routes.ops_shopee_market"
