"""Juli Ops: a shop's competitor pins and removals (ETL-I2, D494, Q223).

Mounted beside ``api/routes/ops_shopee_keywords.py`` under ``/v1/ops`` with the same auth
dependencies (Cloudflare Access -> Supabase -> active staff row -> role) and PII-masking route
class. INTERIM (D599): in W4 the pins are set through Ops; seller pins come later.

- ``GET /v1/ops/shops/{id}/competitor-pins`` (Xem+) -- the shop's pins and removals, the same
  ``competitor_overrides`` read t3's competitor list takes.
- ``PUT /v1/ops/shops/{id}/competitor-pins`` (Vận hành) -- pin or remove one competitor shop
  (``platform_item_id`` null) or one of its items. Setting the same competitor again changes
  its action in place, so a pin is undone by setting it back (pin <-> remove). Audited
  ``competitor_pin_set`` with the competitor's public Shopee ids and the action before / after.

The write runs in the shop's scope as ``juli_app`` (``with_shop_scope``): tenant-direct RLS
(161 SELECT / INSERT, 163 UPDATE). A shop that is not on Shopee answers 409
``not_a_shopee_shop``; an unknown shop 404.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.api.capability_gate import require_ops_capability
from juli_backend.api.routes.ops import MaskedRoute, OpsContext, operator, viewer
from juli_backend.database import get_session
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.features.market.repositories.competitor_pins import CompetitorPinsRepo
from juli_backend.services.ops import audit

router = APIRouter(prefix="/ops", tags=["ops"], route_class=MaskedRoute)

_gate = require_ops_capability(None)

PLATFORM = "shopee"
ACTION_PIN_SET = "competitor_pin_set"
#: Shopee's shop and item ids are digit strings (the 161 columns are varchar(32)).
_ID = r"^[0-9]{1,32}$"


class PinWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    platform_shop_id: str = Field(pattern=_ID)
    platform_item_id: str | None = Field(default=None, pattern=_ID)
    action: Literal["pin", "remove"]


def _pin_json(pin: Any) -> dict[str, Any]:
    return {
        "id": str(pin.id),
        "platform": pin.platform,
        "platform_shop_id": pin.platform_shop_id,
        "platform_item_id": pin.platform_item_id,
        "action": pin.action,
        "updated_at": pin.updated_at.isoformat() if pin.updated_at else None,
    }


@router.get("/shops/{shop_id}/competitor-pins")
async def ops_competitor_pins(
    shop_id: uuid.UUID,
    _ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate),
) -> dict[str, Any]:
    async with with_shop_scope(session, shop_id):
        overrides = await CompetitorPinsRepo(session).competitor_overrides(shop_id, PLATFORM)
        out = {
            "pins": [_pin_json(p) for p in overrides.pins],
            "removals": [_pin_json(p) for p in overrides.removals],
        }
    await session.commit()
    return out


@router.put("/shops/{shop_id}/competitor-pins")
async def ops_set_competitor_pin(
    shop_id: uuid.UUID,
    body: PinWrite,
    ctx: OpsContext = Depends(operator),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate),
) -> dict[str, Any]:
    repo = CompetitorPinsRepo(session)
    async with with_shop_scope(session, shop_id):
        before = await repo.find(
            shop_id,
            platform=PLATFORM,
            platform_shop_id=body.platform_shop_id,
            platform_item_id=body.platform_item_id,
        )
        before_action = before.action if before is not None else None
        pin = await repo.set_action(
            shop_id=shop_id,
            platform=PLATFORM,
            platform_shop_id=body.platform_shop_id,
            platform_item_id=body.platform_item_id,
            action=body.action,
            set_by=ctx.staff.id,
        )
        after = _pin_json(pin)
    await audit.record(
        session,
        ctx.staff.actor,
        ACTION_PIN_SET,
        shop_id=shop_id,
        before={"action": before_action},
        after={
            "platform_shop_id": body.platform_shop_id,
            "platform_item_id": body.platform_item_id,
            "action": body.action,
        },
    )
    await session.commit()
    return {"pin": after, "before": before_action}
