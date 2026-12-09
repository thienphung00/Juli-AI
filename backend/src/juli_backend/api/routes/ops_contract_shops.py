"""Juli Ops: contract-client shops (owner decisions 2026-11-02, ADR-118).

- ``POST /v1/ops/contract-shops`` (Vận hành) -- removed. Answers 410
  ``contract_shop_removed``. Shops are created by the seller connecting, not by Ops.
- ``GET  /v1/ops/shops/{id}/consent`` (Xem+) -- which Terms scopes are open.
- ``POST /v1/ops/shops/{id}/consent`` (Vận hành) -- "Bật" remains only for a shop
  whose owner has no sign-in (409 otherwise). The Ops screen no longer offers it.
- ``POST /v1/ops/shops/{id}/pairing-codes`` (Vận hành) -- "Tạo mã kết nối" for every
  shop: a 10-minute, single-use code for the Juli Connector or
  ``load_shopee_exports.py --api-url``; 409 ``consent_required`` until service
  consent is on. Audited ``pairing_code_create`` (never the code).
- ``GET /v1/ops/shops/{id}/ingest-tokens`` (Xem+) and ``DELETE
  /v1/ops/shops/{id}/ingest-tokens/{token_id}`` (Vận hành, "Thu hồi") -- the connected
  sources; never the token or its hash. Audited ``ingest_token_revoke``.
- ``POST /v1/ops/shops/{id}/ingest-tokens/revoke-inactive`` (Vận hành) -- "Gỡ tất cả máy cũ": only
  this shop's live tokens not seen for 14 days (F6.5). Audited ``ingest_tokens_revoke_inactive``.
- ``GET /v1/ops/shops/{id}/vat-rates`` (Xem+) -- the shop's ``vat_rate_default`` and every
  ``vat_rate`` row (the "Thuế VAT" section writes through the rules routes, F6.3).
- ``GET /v1/ops/shops/{id}/connector-problems`` (Xem+) -- the readers whose newest outcome is
  not done / fresh / skipped, with since when (F4.13), and ``orders_unread_hours`` ({reader: hours},
  the alert e-mail's own ``freshness.unread_orders``).

The service is ``services/ops/contract_shops.py``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.api.routes.ops import MaskedRoute, OpsContext, _shop, operator, viewer
from juli_backend.database import get_session
from juli_backend.services import ingest as ingest_service
from juli_backend.services.ingest import freshness
from juli_backend.services.ops import audit, contract_shops
from juli_backend.services.shopee_recommendations import reader_problems

router = APIRouter(prefix="/ops", tags=["ops"], route_class=MaskedRoute)

ACTION_CONSENT_ENABLE = "consent_enable"
ACTION_PAIRING_CODE_CREATE = "pairing_code_create"
ACTION_INGEST_TOKEN_REVOKE = "ingest_token_revoke"
ACTION_INGEST_TOKENS_REVOKE_INACTIVE = "ingest_tokens_revoke_inactive"

CONTRACT_SHOP_REMOVED = HTTPException(
    status_code=410,
    detail={
        "code": "contract_shop_removed",
        "message": "Thêm shop hợp đồng đã gỡ. Kết nối dữ liệu nằm trong trang của từng shop.",
    },
)

NOT_A_SHOPEE_SHOP = HTTPException(
    status_code=409,
    detail={"code": "not_a_shopee_shop", "message": "Juli Connector chỉ dùng cho shop Shopee."},
)

NOT_A_CONTRACT_SHOP = HTTPException(
    status_code=409,
    detail={
        "code": "not_a_contract_shop",
        "message": "this shop has a seller login; its consent comes from the seller",
    },
)


class ContractShopWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shop_name: str = Field(min_length=1, max_length=200)
    shopee_shop_id: str | None = Field(default=None, max_length=32)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _state_json(state: contract_shops.ConsentState) -> dict[str, Any]:
    return {
        "scopes": state.scopes,
        "enabled": state.enabled,
        "contract_client": state.contract_client,
    }


@router.post("/contract-shops", status_code=201)
async def ops_create_contract_shop(
    body: ContractShopWrite,
    ctx: OpsContext = Depends(operator),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Contract shops are removed. The route stays so old clients get a clear answer."""
    del body, ctx, session
    raise CONTRACT_SHOP_REMOVED


@router.get("/shops/{shop_id}/consent")
async def ops_get_consent(
    shop_id: uuid.UUID,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    listing = await _shop(session, shop_id)
    state = await contract_shops.consent_state(session, shop_id, listing.owner_user_id)
    await session.commit()
    return _state_json(state)


@router.post("/shops/{shop_id}/consent")
async def ops_enable_consent(
    shop_id: uuid.UUID,
    ctx: OpsContext = Depends(operator),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    listing = await _shop(session, shop_id)
    try:
        granted = await contract_shops.enable_consent(
            session, shop_id, listing.owner_user_id, staff_id=ctx.staff.id, now=_now()
        )
    except contract_shops.NotAContractShop:
        await session.rollback()
        raise NOT_A_CONTRACT_SHOP from None
    if granted:
        await audit.record(
            session,
            ctx.staff.actor,
            ACTION_CONSENT_ENABLE,
            shop_id=shop_id,
            after={"scopes": granted},
        )
    await session.commit()
    state = await contract_shops.consent_state(session, shop_id, listing.owner_user_id)
    await session.commit()
    return {**_state_json(state), "granted": granted}


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() + "Z" if value else None


@router.post("/shops/{shop_id}/pairing-codes", status_code=201)
async def ops_create_pairing_code(
    shop_id: uuid.UUID,
    ctx: OpsContext = Depends(operator),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    listing = await _shop(session, shop_id)
    try:
        issued = await contract_shops.issue_pairing_code(
            session, shop_id, listing.owner_user_id, created_by=ctx.user.id, now=_now()
        )
    except contract_shops.NotAShopeeShop:
        await session.rollback()
        raise NOT_A_SHOPEE_SHOP from None
    except contract_shops.ConsentNotEnabled:
        await session.rollback()
        raise HTTPException(status_code=409, detail={"code": "consent_required"}) from None
    except ingest_service.PairingError as exc:
        await session.rollback()
        raise HTTPException(status_code=exc.status, detail={"code": exc.code}) from None
    await audit.record(
        session,
        ctx.staff.actor,
        ACTION_PAIRING_CODE_CREATE,
        shop_id=shop_id,
        after={"expires_at": _iso(issued.expires_at)},
    )
    await session.commit()
    return {
        "code": issued.code,
        "expires_at": _iso(issued.expires_at),
        "ttl_seconds": int(ingest_service.PAIRING_CODE_TTL.total_seconds()),
    }


async def _seen(session: AsyncSession, shop_id: uuid.UUID) -> dict[uuid.UUID, datetime | None]:
    from juli_backend.database.tenant_context import with_shop_scope

    async with with_shop_scope(session, shop_id):
        return await ingest_service.last_seen_by_token(session, shop_id)


@router.post("/shops/{shop_id}/ingest-tokens/revoke-inactive")
async def ops_revoke_inactive_tokens(
    shop_id: uuid.UUID,
    ctx: OpsContext = Depends(operator),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """F6.5: "Gỡ tất cả máy cũ": revoke only this shop's tokens not seen for 14 days."""
    from juli_backend.database.tenant_context import with_shop_scope

    await _shop(session, shop_id)
    async with with_shop_scope(session, shop_id):
        count = await ingest_service.revoke_inactive(
            session, shop_id=shop_id, reason="ops_inactive", now=_now()
        )
    await audit.record(
        session,
        ctx.staff.actor,
        ACTION_INGEST_TOKENS_REVOKE_INACTIVE,
        shop_id=shop_id,
        after={"revoked": count},
    )
    await session.commit()
    return {"revoked": count}


@router.get("/shops/{shop_id}/ingest-tokens")
async def ops_list_ingest_tokens(
    shop_id: uuid.UUID,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    listing = await _shop(session, shop_id)
    tokens = await contract_shops.list_tokens(session, shop_id, listing.owner_user_id)
    await session.commit()
    seen = await _seen(session, shop_id)
    now = _now()
    grace = ingest_service.ROTATION_GRACE
    return {
        "data": [
            {
                "id": str(t.id),
                "client_label": t.client_label,
                "created_at": _iso(t.created_at),
                "expires_at": _iso(t.expires_at),
                "last_used_at": _iso(t.last_used_at),
                "last_seen_at": _iso(seen.get(t.id)),
                "revoked_at": _iso(t.revoked_at),
                "active": t.revoked_at is None
                and t.expires_at > now
                and (t.superseded_at is None or now < t.superseded_at + grace),
            }
            for t in tokens
        ]
    }


@router.get("/shops/{shop_id}/vat-rates")
async def ops_vat_rates(
    shop_id: uuid.UUID,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """F6.3: ``{"default": 8 | null, "rates": [{"scope_ref", "value"}]}`` (percent)."""
    from sqlalchemy import select

    from juli_backend.database.tenant_context import with_shop_scope
    from juli_backend.models.run_changes import ShopRule
    from juli_backend.services.shop_rules import rules as shop_rules

    await _shop(session, shop_id)
    async with with_shop_scope(session, shop_id):
        rows = (
            (
                await session.execute(
                    select(ShopRule)
                    .where(
                        ShopRule.shop_id == shop_id,
                        ShopRule.rule_key.in_((shop_rules.VAT_RATE, shop_rules.VAT_RATE_DEFAULT)),
                    )
                    .order_by(ShopRule.scope_ref)
                )
            )
            .scalars()
            .all()
        )
    await session.commit()
    default = next(
        (r.value for r in rows if r.rule_key == shop_rules.VAT_RATE_DEFAULT and not r.scope_ref),
        None,
    )
    rates = [
        {"scope_ref": r.scope_ref, "value": r.value}
        for r in rows
        if r.rule_key == shop_rules.VAT_RATE
    ]
    return {"default": default, "rates": rates}


@router.get("/shops/{shop_id}/connector-problems")
async def ops_connector_problems(
    shop_id: uuid.UUID,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """F4.13: the Connector readers whose newest outcome is not done / fresh / skipped."""
    await _shop(session, shop_id)
    now = _now()
    data = await reader_problems.reader_problems(session, shop_id, now=now)
    # the figure the alert e-mail names: the same function, one source
    unread = await freshness.unread_orders(session, shop_id, now=now.replace(tzinfo=UTC))
    await session.commit()
    return {"data": data, "orders_unread_hours": unread}


@router.get("/shops/{shop_id}/soft-drift")
async def ops_soft_drift(
    shop_id: uuid.UUID,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Soft-drift RATE per dataset (soft drifts / ``api_read_count`` reads), not the raw count."""
    await _shop(session, shop_id)
    data = await ingest_service.status.soft_drift_rates(session, shop_id)
    await session.commit()
    return {"data": data}


@router.delete("/shops/{shop_id}/ingest-tokens/{token_id}", status_code=204)
async def ops_revoke_ingest_token(
    shop_id: uuid.UUID,
    token_id: uuid.UUID,
    ctx: OpsContext = Depends(operator),
    session: AsyncSession = Depends(get_session),
) -> Response:
    listing = await _shop(session, shop_id)
    found = await contract_shops.revoke_token(
        session, shop_id, listing.owner_user_id, token_id, now=_now()
    )
    if not found:
        await session.rollback()
        raise HTTPException(status_code=404, detail={"code": "token_not_found"})
    await audit.record(
        session,
        ctx.staff.actor,
        ACTION_INGEST_TOKEN_REVOKE,
        shop_id=shop_id,
        after={"token_id": str(token_id)},
    )
    await session.commit()
    return Response(status_code=204)
