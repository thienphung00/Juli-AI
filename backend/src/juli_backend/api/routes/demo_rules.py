"""The shop's seller-set rules (fast track P8-C, AC-8.3, ADR-109 d.12).

- ``GET    /v1/demo/rules`` -- every rule with its value, ``set_by``,
  ``set_by_user_id`` and ``set_at``; defaults filled in where nothing is set
  (``set_by: null``).
- ``PUT    /v1/demo/rules/{rule_key}`` -- body ``{"scope_ref", "value",
  "set_by"}``; inserts or replaces one value. 422 with a plain message when the
  value is out of range for the rule.
- ``DELETE /v1/demo/rules/{rule_key}?scope_ref=`` -- unset one value; its
  default applies again. 404 when nothing was set.

Fast track P14-F adds the rule fields for what no TikTok API gives Juli (cost
per SKU, default margin and discount cap, programme fee, platform campaigns,
ROAS target / GMV Max budget, regular LIVE slots); they use the same GET / PUT /
DELETE, see ``services/shop_rules/rules.py``. D24.21 (5) adds ``content_tone``
("Giọng văn") and ``banned_terms`` ("Từ không được dùng"), the same way.

``set_by`` is ``team`` (the Juli team filling values in on the seller's behalf,
the operator phase) or ``seller``. The codebase has no team/staff role yet, so
the value is taken from the request and only checked against that allowlist;
``set_by_user_id`` is always the authenticated caller (DEBT: P8-C set_by).

Auth and tenant scope as every ``/v1/demo`` route: ``get_current_user`` +
``get_active_shop``. Rules are read and written for the caller's shop only.

ETL-R6 (D819): each handler here is also the Ops handler. ``api/routes/ops.py`` mounts it at
``/v1/ops/shops/{shop_id}/rules`` (GET, PUT, DELETE) and ``/view/rules`` (GET) through
``shop_scope.mount_ops``; the scope (``seller_or_ops``) decides who acts. A staff write is
``set_by: "team"`` and is audited in ``ops_audit_log`` in the rule's own transaction.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.api.dependencies import get_active_shop
from juli_backend.api.shop_scope import ShopScope, seller_or_ops
from juli_backend.database import get_session
from juli_backend.services import lever_flows, shop_inputs, shop_rules
from juli_backend.services.ops import audit

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/demo/rules", tags=["demo"])

#: The rules reads: seller ``get_active_shop``; Ops ``viewer``. No capability gate today.
RULES_READ = seller_or_ops(None, None)
#: The rules writes: seller ``get_active_shop`` (no read-only-shop check today); Ops ``operator``.
RULES_WRITE = seller_or_ops(None, None, write=True, seller_shop=get_active_shop)


class RuleValueItem(BaseModel):
    value: Any
    set_by: str | None
    set_by_user_id: uuid.UUID | None
    set_at: datetime | None


class ShopRulesData(BaseModel):
    #: metric key -> ± % band the seller set (wins over the default below).
    stability_band: dict[str, RuleValueItem]
    #: P23 (D29.9): metric -> the default ± % hold threshold (the window-mean
    #: band); keyed by band metric plus the aliases ``ctor`` / ``aov``.
    stability_band_defaults: dict[str, float] | None = None
    #: TikTok product id -> cost per unit (VND).
    product_cost: dict[str, RuleValueItem]
    #: TikTok SKU id -> max discount %.
    max_discount_pct: dict[str, RuleValueItem]
    min_margin_pct: RuleValueItem | None
    max_open_cards: RuleValueItem
    auto_levers: RuleValueItem
    protected_terms: RuleValueItem
    #: D24.21 (5): "Giọng văn" (≤ 300 characters) and "Từ không được dùng"
    #: (≤ 50 terms), read by the content runs.
    content_tone: RuleValueItem | None
    banned_terms: RuleValueItem
    #: ETL-B7: the bottleneck engine window in days, 7 / 30 / 90 (default 7).
    engine_window: RuleValueItem
    band_metrics: list[str]
    listing_levers: list[str]
    # P14-F: what no TikTok API gives Juli (contract p14-rules-and-cost.md §3).
    #: TikTok SKU id -> cost per unit (VND); wins over ``product_cost``.
    sku_cost: dict[str, RuleValueItem]
    default_gross_margin_pct: RuleValueItem | None
    default_max_discount_pct: RuleValueItem | None
    program_fee_pct: RuleValueItem | None
    joins_platform_campaigns: RuleValueItem | None
    platform_campaign_note: RuleValueItem | None
    target_roas: RuleValueItem | None
    gmv_max_daily_budget: RuleValueItem | None
    #: ``[{"days": ["mon", ...], "start": "HH:MM", "end": "HH:MM"}]``.
    live_schedule: RuleValueItem | None
    weekdays: list[str]


class ShopRulesResponse(BaseModel):
    success: bool = True
    data: ShopRulesData


class RuleWriteRequest(BaseModel):
    scope_ref: str | None = None
    value: Any
    set_by: Literal["team", "seller"]


class RuleWriteData(BaseModel):
    rule_key: str
    scope_ref: str
    value: Any
    set_by: str
    set_by_user_id: uuid.UUID | None
    set_at: datetime


class RuleWriteResponse(BaseModel):
    success: bool = True
    data: RuleWriteData


def _item(value: shop_rules.RuleValue) -> RuleValueItem:
    return RuleValueItem(
        value=value.value,
        set_by=value.set_by,
        set_by_user_id=value.set_by_user_id,
        set_at=value.set_at,
    )


def _optional(value: shop_rules.RuleValue | None) -> RuleValueItem | None:
    return _item(value) if value is not None else None


@router.get("", response_model=ShopRulesResponse)
async def get_shop_rules(
    scope: ShopScope = Depends(RULES_READ.seller),
    session: AsyncSession = Depends(get_session),
) -> ShopRulesResponse:
    """Every rule; the seller's Quy tắc page and Ops (Cài đặt shop, Xem như shop) read this."""
    shop = scope.shop
    rules = await shop_rules.get_rules(session, shop.id)
    return ShopRulesResponse(
        data=ShopRulesData(
            stability_band={k: _item(v) for k, v in rules.stability_band.items()},
            stability_band_defaults=await lever_flows.shop_band_defaults(session, shop.id),
            product_cost={k: _item(v) for k, v in rules.product_cost.items()},
            max_discount_pct={k: _item(v) for k, v in rules.max_discount_pct.items()},
            min_margin_pct=_item(rules.min_margin_pct) if rules.min_margin_pct else None,
            max_open_cards=_item(rules.max_open_cards),
            auto_levers=_item(rules.auto_levers),
            protected_terms=_item(rules.protected_terms),
            content_tone=_optional(rules.content_tone),
            banned_terms=_item(rules.banned_terms),
            engine_window=_item(rules.engine_window),
            band_metrics=list(shop_rules.BAND_METRICS),
            listing_levers=list(shop_rules.LISTING_LEVERS),
            sku_cost={k: _item(v) for k, v in rules.sku_cost.items()},
            default_gross_margin_pct=_optional(rules.default_gross_margin_pct),
            default_max_discount_pct=_optional(rules.default_max_discount_pct),
            program_fee_pct=_optional(rules.program_fee_pct),
            joins_platform_campaigns=_optional(rules.joins_platform_campaigns),
            platform_campaign_note=_optional(rules.platform_campaign_note),
            target_roas=_optional(rules.target_roas),
            gmv_max_daily_budget=_optional(rules.gmv_max_daily_budget),
            live_schedule=_optional(rules.live_schedule),
            weekdays=list(shop_rules.WEEKDAYS),
        )
    )


async def _rule_snapshot(
    session: AsyncSession, shop_id: uuid.UUID, rule_key: str, scope_ref: str | None
) -> Any:
    """The stored rule before a staff write, for the audit row (``None`` when unset)."""
    from sqlalchemy import select

    from juli_backend.models.run_changes import ShopRule

    row = (
        await session.execute(
            select(ShopRule).where(
                ShopRule.shop_id == shop_id,
                ShopRule.rule_key == rule_key,
                ShopRule.scope_ref == (scope_ref or "").strip(),
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    return {"value": row.value, "set_by": row.set_by}


@router.put("/{rule_key}", response_model=RuleWriteResponse)
async def put_shop_rule(
    rule_key: str,
    body: RuleWriteRequest,
    scope: ShopScope = Depends(RULES_WRITE.seller),
    session: AsyncSession = Depends(get_session),
) -> RuleWriteResponse:
    """Set one rule. A seller's ``set_by`` comes from the body; staff always write ``team``.

    A staff write and its audit row commit in ONE transaction: a failure between them rolls
    both back, so no rule change made by the team is ever left unaudited.
    """
    shop, staff = scope.shop, scope.staff
    set_by = "team" if staff is not None else body.set_by
    before = (
        await _rule_snapshot(session, shop.id, rule_key, body.scope_ref)
        if staff is not None
        else None
    )
    try:
        row = await shop_inputs.write_rule(
            session,
            shop.id,
            rule_key=rule_key,
            scope_ref=body.scope_ref,
            value=body.value,
            actor=shop_inputs.Actor(set_by=set_by, user_id=scope.actor.id),
        )
        if staff is not None:
            await audit.record(
                session,
                staff.staff.actor,
                "rule_set",
                shop_id=shop.id,
                field=f"{rule_key}:{(body.scope_ref or '').strip()}",
                before={"rule_key": rule_key, "scope_ref": body.scope_ref, "rule": before},
                after={
                    "rule_key": rule_key,
                    "scope_ref": body.scope_ref,
                    "rule": {"value": row.value, "set_by": "team"},
                },
            )
        await session.commit()
    except (shop_rules.RuleValidationError, shop_inputs.VersionError) as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from None
    except Exception:
        await session.rollback()
        raise
    if staff is not None:
        logger.info(
            "ops_shop_rule_set",
            extra={"shop_id": str(shop.id), "rule_key": rule_key, "staff_id": str(staff.staff.id)},
        )
    else:
        logger.info(
            "shop_rule_set",
            extra={
                "shop_id": str(shop.id),
                "rule_key": rule_key,
                "set_by": set_by,
                "user_id": str(scope.actor.id),
            },
        )
    return RuleWriteResponse(
        data=RuleWriteData(
            rule_key=row.rule_key,
            scope_ref=row.scope_ref,
            value=row.value,
            set_by=row.set_by,
            set_by_user_id=row.set_by_user_id,
            set_at=row.set_at,
        )
    )


@router.delete("/{rule_key}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_shop_rule(
    rule_key: str,
    scope_ref: str | None = Query(default=None),
    scope: ShopScope = Depends(RULES_WRITE.seller),
    session: AsyncSession = Depends(get_session),
) -> Response:
    """Unset one rule; its default applies again. 404 when nothing was set.

    A staff delete and its audit row commit together.
    """
    shop, staff = scope.shop, scope.staff
    before = (
        await _rule_snapshot(session, shop.id, rule_key, scope_ref) if staff is not None else None
    )
    try:
        existed = await shop_rules.delete_rule(
            session, shop.id, rule_key=rule_key, scope_ref=scope_ref
        )
        if not existed:
            # As at the tip: the Ops copy rolled back, the seller's committed (a no-op).
            await (session.rollback() if staff else session.commit())
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Rule not set")
        # P99c: the stored rows follow the rule (the default applies again)
        await shop_inputs.rules_changed(session, shop.id, [rule_key])
        if staff is not None:
            await audit.record(
                session,
                staff.staff.actor,
                "rule_unset",
                shop_id=shop.id,
                before={"rule_key": rule_key, "scope_ref": scope_ref, "rule": before},
                after=None,
            )
        await session.commit()
    except shop_rules.RuleValidationError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from None
    except HTTPException:
        raise
    except Exception:
        await session.rollback()
        raise
    if staff is not None:
        logger.info(
            "ops_shop_rule_unset",
            extra={"shop_id": str(shop.id), "rule_key": rule_key, "staff_id": str(staff.staff.id)},
        )
    else:
        logger.info("shop_rule_unset", extra={"shop_id": str(shop.id), "rule_key": rule_key})
    return Response(status_code=status.HTTP_204_NO_CONTENT)
