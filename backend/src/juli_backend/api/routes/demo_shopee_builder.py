"""Seller scope: "Tự tạo phương án" (P92) and Cài đặt › Loại trừ sản phẩm, under
``/v1/demo/shopee``.

Builder (``/builder``): the product picker, a product's variations (price and margin), "hay mua
cùng", the keyword table, the ads campaigns, ``/evaluate`` and ``/compare`` (1-4 / 2-4 versions of
mixed kinds, nothing saved), ``/choose`` (the chosen version becomes the seller's own manual card,
already sent) and the LLM drafts (titles, cover overlays, description first lines; 503 "LLM tắt"
when the model is off). Exclusions (``/exclusions``): list, add, undo, each a versioned shop-input
change. Only the seller of that shop. The logic is ``services/shopee_builder``.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.api import reviewer as reviewer_gate
from juli_backend.api.capability_gate import require_capability
from juli_backend.api.dependencies import require_writable_shop
from juli_backend.api.reviewer import reviewer_context
from juli_backend.api.routes import shopee_builder_common as common
from juli_backend.core.security import get_current_user
from juli_backend.database import Shop, User, get_session
from juli_backend.services import shop_inputs
from juli_backend.services.reviewer import draft_quota
from juli_backend.services.shop_inputs import cost_editor
from juli_backend.services.shopee_builder import banner, banner_store
from juli_backend.services.shopee_builder import service as builder_service
from juli_backend.services.shopee_recommendations import manual, seller_view

router = APIRouter(prefix="/demo/shopee", tags=["demo-shopee"])

_gate_r = require_capability(None)
_gate_w = require_capability(None, shop_dependency=require_writable_shop)

AsOf = Annotated[date | None, Query()]


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@router.get("/builder/products")
async def builder_products(
    q: Annotated[str | None, Query(max_length=100)] = None,
    include_excluded: bool = False,
    sort: Annotated[str, Query(pattern=common.SORT_PATTERN)] = "gmv_90d",
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
    as_of: AsOf = None,
    shop: Shop = Depends(_gate_r),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await common.h_products(
        session,
        shop.id,
        as_of=as_of,
        q=q,
        include_excluded=include_excluded,
        sort=sort,
        limit=limit,
        offset=offset,
    )


@router.get("/builder/products/{item_id}/variations")
async def builder_variations(
    item_id: common.ItemPath,
    as_of: AsOf = None,
    shop: Shop = Depends(_gate_r),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await common.h_variations(session, shop.id, item_id, as_of=as_of, now=_now())


class CostBody(BaseModel):
    """One unit cost for the named variations (``variation_ids``, at most 200), or for the whole
    product when it is null. No ``set_by``: the actor is the signed-in seller."""

    model_config = ConfigDict(extra="forbid")
    variation_ids: list[Annotated[str, Field(max_length=64)]] | None = Field(
        default=None, max_length=cost_editor.MAX_VARIATIONS
    )
    unit_cost: float | int | str | None = None
    #: D488: the TOTAL of one variation's pack instead of ``unit_cost``; the server divides it by
    #: that row's pack (refused where the pack is unknown) and saves the unit for that variation.
    total: float | int | str | None = None
    total_variation_id: Annotated[str, Field(max_length=64)] | None = None
    #: D488: the pack of one pack-unknown variation (the existing ``pack_count`` rule), saved
    #: through this same route instead of a cost.
    pack_variation_id: Annotated[str, Field(max_length=64)] | None = None
    pack_count: int | None = Field(default=None, ge=1, le=100)
    as_of: date | None = None


def _unit_of(
    body: CostBody, item_id: str, data: cost_editor.EditorData
) -> tuple[list[str] | None, Any]:
    """The (variation ids, unit) a cost body means; a total is divided by the row's pack."""
    if body.total is not None:
        if not body.total_variation_id:
            raise cost_editor.CostEditorError("Phân loại không hợp lệ, hãy lưu theo cả sản phẩm")
        unit = cost_editor.unit_from_total(
            data.rules, item_id, body.total_variation_id, body.total, data.rows
        )
        return [body.total_variation_id], unit
    if body.unit_cost is None:
        raise cost_editor.CostEditorError("Giá vốn phải là một số")
    return body.variation_ids, body.unit_cost


async def _cost_data(
    session: AsyncSession, shop_id: uuid.UUID, item_id: str, as_of: date | None
) -> cost_editor.EditorData:
    try:
        return await cost_editor.load_editor_data(
            session, shop_id, item_id, as_of=as_of, now=_now()
        )
    except builder_service.NoShopeeData:
        raise common.no_data() from None
    except LookupError:
        raise common.not_found(item_id) from None


@router.get("/builder/products/{item_id}/cost")
async def builder_cost_rows(
    item_id: common.ItemPath,
    as_of: AsOf = None,
    shop: Shop = Depends(_gate_r),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The cost editor of one product: per variation the stored unit cost, its pack factor,
    ``unit x pack`` and who / when."""
    data = await _cost_data(session, shop.id, item_id, as_of)
    return {
        "name": data.name,
        **cost_editor.editor_rows(item_id, data.rows, data.rules, data.stored),
    }


@router.post("/builder/products/{item_id}/cost/preview")
async def builder_cost_preview(
    item_id: common.ItemPath,
    body: CostBody,
    shop: Shop = Depends(_gate_r),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """``unit x pack`` per variation of a cost, nothing written."""
    data = await _cost_data(session, shop.id, item_id, body.as_of)
    try:
        ids, unit = _unit_of(body, item_id, data)
        previews = cost_editor.preview(data.rules, item_id, ids, unit, data.rows)
    except cost_editor.CostEditorError as exc:
        raise HTTPException(422, detail=str(exc)) from None
    return {"previews": previews}


@router.put("/builder/products/{item_id}/cost")
async def builder_cost_save(
    item_id: common.ItemPath,
    body: CostBody,
    shop: Shop = Depends(_gate_w),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Save one unit cost for the named variations or the product, as one change set with the
    reason ``cost editor``; every id is validated before the first write."""
    shop_id, user_id = shop.id, user.id
    data = await _cost_data(session, shop_id, item_id, body.as_of)
    try:
        if body.pack_count is not None:
            out = await cost_editor.save_pack(
                session,
                shop_id,
                item_id=item_id,
                variation_id=body.pack_variation_id or "",
                pack=body.pack_count,
                rows=data.rows,
                user_id=user_id,
            )
            await session.commit()
            return out
        ids, unit = _unit_of(body, item_id, data)
        out = await cost_editor.save_cost(
            session,
            shop_id,
            item_id=item_id,
            variation_ids=ids,
            unit=unit,
            rows=data.rows,
            rules=data.rules,
            user_id=user_id,
        )
        await session.commit()
    except (cost_editor.CostEditorError, shop_inputs.VersionError) as exc:
        await session.rollback()
        raise HTTPException(422, detail=str(exc)) from None
    return out


@router.delete("/builder/products/{item_id}/cost", status_code=204)
async def builder_cost_clear(
    item_id: common.ItemPath,
    variation_ids: Annotated[
        list[Annotated[str, Field(max_length=64)]] | None,
        Query(max_length=cost_editor.MAX_VARIATIONS),
    ] = None,
    shop: Shop = Depends(_gate_w),
    session: AsyncSession = Depends(get_session),
) -> Response:
    """Delete the cost of the named variations (or the product): the lines fall back to the next
    rule, else the assumed 1/3 of the price."""
    shop_id = shop.id
    data = await _cost_data(session, shop_id, item_id, None)
    try:
        removed = await cost_editor.clear_cost(
            session, shop_id, item_id=item_id, variation_ids=variation_ids, rows=data.rows
        )
        await session.commit()
    except cost_editor.CostEditorError as exc:
        await session.rollback()
        raise HTTPException(422, detail=str(exc)) from None
    except Exception:
        await session.rollback()
        raise
    if not removed:
        raise HTTPException(404, detail="Chưa có giá vốn")
    return Response(status_code=204)


@router.get("/builder/products/{item_id}/co-purchase")
async def builder_co_purchase(
    item_id: common.ItemPath,
    as_of: AsOf = None,
    shop: Shop = Depends(_gate_r),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await common.h_co_purchase(session, shop.id, item_id, as_of=as_of)


@router.get("/builder/products/{item_id}/keywords")
async def builder_keywords(
    item_id: common.ItemPath,
    as_of: AsOf = None,
    shop: Shop = Depends(_gate_r),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await common.h_keywords(session, shop.id, item_id, as_of=as_of, now=_now())


@router.get("/builder/ads/campaigns")
async def builder_campaigns(
    as_of: AsOf = None,
    shop: Shop = Depends(_gate_r),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await common.h_campaigns(session, shop.id, as_of=as_of, now=_now())


@router.post("/builder/evaluate")
async def builder_evaluate(
    body: common.EvaluateBody,
    shop: Shop = Depends(_gate_r),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await common.h_evaluate(session, shop.id, body, now=_now())


@router.post("/builder/compare")
async def builder_compare(
    body: common.CompareBody,
    shop: Shop = Depends(_gate_r),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await common.h_evaluate(session, shop.id, body, now=_now())


@router.post("/builder/choose", status_code=201)
async def builder_choose(
    body: common.ChooseBody,
    shop: Shop = Depends(_gate_w),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    shop_id = shop.id
    try:
        out = await common.h_choose(
            session, shop_id, body, manual.Actor("seller", user.id), now=_now()
        )
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    versions = [{k: v for k, v in row.items() if k != "card"} for row in out["versions"]]
    return {**out, "card": seller_view(out["card"]), "versions": versions}


@router.post("/builder/group", status_code=201)
async def builder_group(
    body: common.GroupBody,
    shop: Shop = Depends(_gate_w),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """ "Chạy cùng nhau": the ticked versions become one group (Nhóm) of the draft plan."""
    shop_id = shop.id
    try:
        out = await common.h_group(
            session, shop_id, body, manual.Actor("seller", user.id), now=_now(), audience="seller"
        )
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    return out


@router.post("/builder/drafts/title")
async def builder_title_drafts(
    body: common.TitleDraftBody,
    request: Request,
    shop: Shop = Depends(_gate_w),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    shop_id = shop.id
    context = reviewer_context(request)
    if context is not None and context.pin is not None and context.pin.sample:
        # P100 S2-D: seeded titles first, then one live draft per product. (A reviewer on the
        # TikTok sandbox gets the route's 409; a masked pin is refused before it.)

        async def refuse_quota() -> HTTPException:
            return await reviewer_gate.refuse_llm_quota(session, context)

        try:
            return await common.h_sample_title_drafts(
                session, shop_id, body, user_id=user.id, now=_now(), refuse_quota=refuse_quota
            )
        finally:
            await session.commit()  # the sample-write audit, the live row, the gate's log row
    client = await common.get_client(session, shop_id)
    try:
        out = await common.h_title_drafts(session, shop_id, body, client, now=_now())
    finally:
        await session.commit()  # keeps the gate's llm_call_log row
    return out


async def _sample_drafts(
    session: AsyncSession,
    context: reviewer_gate.ReviewerContext,
    shop_id: uuid.UUID,
    body: common.DraftBody,
    kind: str,
    draft: Callable[..., Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    """#181: a reviewer's cover / description draft on the sample shop (capped per product)."""

    async def refuse_quota() -> HTTPException:
        return await reviewer_gate.refuse_llm_quota(session, context)

    try:
        return await common.h_sample_drafts(
            session,
            shop_id,
            body,
            kind=kind,
            draft=draft,
            user_id=context.account.user_id,
            now=_now(),
            refuse_quota=refuse_quota,
        )
    finally:
        await session.commit()  # the sample-write audit, the used draft, the gate's log row


@router.post("/builder/drafts/cover")
async def builder_cover_drafts(
    body: common.DraftBody,
    request: Request,
    shop: Shop = Depends(_gate_w),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    shop_id = shop.id
    context = reviewer_context(request)
    if context is not None and context.pin is not None and context.pin.sample:
        return await _sample_drafts(
            session, context, shop_id, body, draft_quota.COVER, common.h_cover_drafts
        )
    client = await common.get_client(session, shop_id)
    try:
        out = await common.h_cover_drafts(session, shop_id, body, client, now=_now())
    finally:
        await session.commit()  # keeps the gate's llm_call_log row
    return out


@router.get("/builder/products/{item_id}/banner")
async def builder_banner(
    item_id: common.ItemPath,
    card_id: uuid.UUID | None = None,
    as_of: AsOf = None,
    shop: Shop = Depends(_gate_r),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Ảnh bìa banner editor: the product, the shop's colours, the card's stored banner and the
    values Juli can fill (each with its source). Reads only."""
    try:
        return await banner_store.banner_context(
            session, shop.id, item_id=item_id, card_id=card_id, as_of=as_of, now=_now()
        )
    except banner_store.BannerRefused as exc:
        raise HTTPException(404, detail=common.detail(exc.code, exc.message)) from None
    except builder_service.NoShopeeData:
        raise common.no_data() from None
    except LookupError:
        raise common.not_found(item_id) from None


class BannerSaveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: common.ItemPath
    card_id: uuid.UUID | None = None
    spec: banner.BannerSpec


@router.post("/builder/banner")
async def builder_banner_save(
    body: BannerSaveBody,
    shop: Shop = Depends(_gate_w),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Save the seller's banner (a new ``card_content_specs`` row; the rule checks filled in)."""
    try:
        out = await banner_store.save_banner(
            session,
            shop.id,
            item_id=body.item_id,
            card_id=body.card_id,
            spec=body.spec,
            user_id=user.id,
            now=_now(),
        )
        await session.commit()
    except banner_store.BannerRefused as exc:
        await session.rollback()
        status = 404 if exc.code == "card_not_found" else 422
        raise HTTPException(status, detail=common.detail(exc.code, exc.message)) from None
    return out


@router.post("/builder/drafts/description")
async def builder_description_drafts(
    body: common.DraftBody,
    request: Request,
    shop: Shop = Depends(_gate_w),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    shop_id = shop.id
    context = reviewer_context(request)
    if context is not None and context.pin is not None and context.pin.sample:
        return await _sample_drafts(
            session,
            context,
            shop_id,
            body,
            draft_quota.DESCRIPTION,
            common.h_description_drafts,
        )
    client = await common.get_client(session, shop_id)
    try:
        out = await common.h_description_drafts(session, shop_id, body, client, now=_now())
    finally:
        await session.commit()  # keeps the gate's llm_call_log row
    return out


# ----------------------------------------------------------------------------- exclusions


@router.get("/exclusions")
async def list_exclusions(
    shop: Shop = Depends(_gate_r),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await common.h_exclusions(session, shop.id)


@router.put("/exclusions/{item_id}")
async def add_exclusion(
    item_id: common.ItemPath,
    body: common.ExclusionBody,
    shop: Shop = Depends(_gate_w),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    shop_id = shop.id
    try:
        row = await shop_inputs.add_exclusion(
            session,
            shop_id,
            item_id,
            body.reason,
            actor=shop_inputs.Actor("seller", user.id),
            note=body.note,
        )
        await session.commit()
    except shop_inputs.ExclusionError as exc:
        await session.rollback()
        raise common.exclusion_error(exc) from None
    return row.json()


@router.delete("/exclusions/{item_id}", status_code=204)
async def undo_exclusion(
    item_id: common.ItemPath,
    note: Annotated[str | None, Query(max_length=500)] = None,
    shop: Shop = Depends(_gate_w),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> Response:
    shop_id = shop.id
    existed = await shop_inputs.undo_exclusion(
        session, shop_id, item_id, actor=shop_inputs.Actor("seller", user.id), note=note
    )
    if not existed:
        await session.rollback()
        raise common.HTTPException(
            404, detail=common.detail("exclusion_not_found", "Sản phẩm này chưa bị loại trừ")
        )
    await session.commit()
    return Response(status_code=204)
