"""Juli Ops: the Shopee shop screens' read APIs for one shop (P90 step 7), for staff.

Mounted beside ``api/routes/ops.py`` under ``/v1/ops`` with the same auth dependencies
(Cloudflare Access → Supabase → active staff row → role ``viewer``) and the PII-masking route
class. The payloads are the seller's own (``api/routes/demo_shopee_analytics.py``): same service,
same numbers, read under the shop's own tenant scope. Read-only; nothing is audited because
nothing is written.

- ``GET /v1/ops/shops/{id}/shopee/analytics/overview``
- ``GET /v1/ops/shops/{id}/shopee/analytics/matrix``
- ``GET /v1/ops/shops/{id}/shopee/analytics/critical``
- ``GET /v1/ops/shops/{id}/shopee/analytics/ranking``
- ``GET /v1/ops/shops/{id}/shopee/analytics/products/{item_id}``
- ``GET /v1/ops/shops/{id}/shopee/analytics/kols`` and ``.../products/{item_id}/kols`` (P91 D-9)
- ``GET /v1/ops/shops/{id}/shopee/analytics/kols/compare?group=channel|campaign_type|kol`` (P100)
- ``GET /v1/ops/shops/{id}/shopee/exports/tong-quan.xlsx`` and ``.../ke-hoach.xlsx`` (P100)

W3/B5: the analytics reads (not the two exports) answer a TikTok shop too, with exactly the
seller's payload (same service call, ``stamped`` and the platform-aware refusals of
``demo_shopee_analytics``). The exports stay Shopee-only; a shop on neither platform, or a TikTok
shop asking for an export, answers 409 ``not_a_shopee_shop``. Staff view-as never writes.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.api.capability_gate import ANALYTICS_DATA_PLATFORMS, require_ops_capability
from juli_backend.api.routes.ops import (
    MaskedRoute,
    OpsContext,
    _shop,
    _view_shop,
    operator,
    viewer,
)
from juli_backend.api.routes.shopee_analytics_common import (
    DEFAULT_PERIOD,
    REFUSALS,
    DateQ,
    MonthQ,
    PeriodQ,
    PlanPeriodQ,
    ProductPeriodQ,
    export_ke_hoach,
    export_tong_quan,
    refusal,
    stamped,
    window_args,
)
from juli_backend.database import get_session
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.services import bottleneck_signals as signals
from juli_backend.services import shopee_recommendations as reco
from juli_backend.services.ops import audit
from juli_backend.services.shop_rules import rules as shop_rules
from juli_backend.services.shopee_analytics import channel_split, metric_view, queries

router = APIRouter(prefix="/ops", tags=["ops"], route_class=MaskedRoute)

_gate = require_ops_capability("read_shop_totals")
#: the analytics reads, open to TikTok like the seller routes; the exports keep ``_gate``
_gate_r = require_ops_capability("read_shop_totals", requires_data_on=ANALYTICS_DATA_PLATFORMS)


async def _platform(
    shop_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    _open: str = Depends(_gate_r),
) -> str:
    """The shop's platform, read from the Ops listing (as the gate does) once the gate is open."""
    listing = await _shop(session, shop_id)
    await session.commit()
    return str(listing.platform)


BASE = "/shops/{shop_id}/shopee/analytics"
FromQ = Annotated[date | None, Query(alias="from")]
ToQ = Annotated[date | None, Query(alias="to")]


@router.get(f"{BASE}/overview")
async def ops_shopee_overview(
    shop_id: uuid.UUID,
    period: PeriodQ = DEFAULT_PERIOD,
    month: MonthQ = None,
    start: FromQ = None,
    end: ToQ = None,
    as_of: DateQ = None,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate_r),
    platform: str = Depends(_platform),
) -> dict[str, Any]:
    try:
        async with with_shop_scope(session, shop_id, transaction_ends_after=True):
            return stamped(
                await queries.overview(
                    session,
                    shop_id,
                    platform=platform,
                    **window_args(period, month, start, end, as_of),
                ),
                platform,
                "overview",
            )
    except REFUSALS as exc:
        raise refusal(exc, platform) from None


@router.get(f"{BASE}/matrix")
async def ops_shopee_matrix(
    shop_id: uuid.UUID,
    period: PeriodQ = DEFAULT_PERIOD,
    month: MonthQ = None,
    start: FromQ = None,
    end: ToQ = None,
    as_of: DateQ = None,
    sort: Annotated[str, Query(pattern="^(gmv|bien|orders|profit)$")] = "gmv",
    limit: Annotated[int | None, Query(ge=1, le=500)] = None,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate_r),
    platform: str = Depends(_platform),
) -> dict[str, Any]:
    try:
        async with with_shop_scope(session, shop_id, transaction_ends_after=True):
            body = await queries.matrix(
                session,
                shop_id,
                platform=platform,
                sort=sort,
                limit=limit,
                **window_args(period, month, start, end, as_of),
            )
            body = await reco.attach_card_refs(session, shop_id, "matrix", body, audience="ops")
            return stamped(body, platform, "matrix")
    except REFUSALS as exc:
        raise refusal(exc, platform) from None


@router.get(f"{BASE}/critical")
async def ops_shopee_critical(
    shop_id: uuid.UUID,
    period: PeriodQ = DEFAULT_PERIOD,
    month: MonthQ = None,
    start: FromQ = None,
    end: ToQ = None,
    as_of: DateQ = None,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate_r),
    platform: str = Depends(_platform),
) -> dict[str, Any]:
    try:
        async with with_shop_scope(session, shop_id, transaction_ends_after=True):
            body = await queries.critical(
                session, shop_id, platform=platform, **window_args(period, month, start, end, as_of)
            )
            body = await reco.attach_card_refs(session, shop_id, "critical", body, audience="ops")
            return stamped(body, platform, "critical")
    except REFUSALS as exc:
        raise refusal(exc, platform) from None


@router.get(f"{BASE}/ranking")
async def ops_shopee_ranking(
    shop_id: uuid.UUID,
    kind: Annotated[
        str, Query(pattern="^(products|campaigns|kols|vouchers|keywords)$")
    ] = "products",
    source: str = "all",
    sub: str | None = None,
    xep_theo: str = "gmv_per_day",
    period: PeriodQ = DEFAULT_PERIOD,
    month: MonthQ = None,
    start: FromQ = None,
    end: ToQ = None,
    as_of: DateQ = None,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate_r),
    platform: str = Depends(_platform),
) -> dict[str, Any]:
    try:
        async with with_shop_scope(session, shop_id, transaction_ends_after=True):
            body = await queries.ranking(
                session,
                shop_id,
                kind=kind,
                source=source,
                sub=sub,
                xep_theo=xep_theo,
                platform=platform,
                **window_args(period, month, start, end, as_of),
            )
            body = await reco.attach_card_refs(session, shop_id, "ranking", body, audience="ops")
            return stamped(body, platform, "ranking")
    except REFUSALS as exc:
        raise refusal(exc, platform) from None


@router.get(f"{BASE}/products/{{item_id}}")
async def ops_shopee_product(
    shop_id: uuid.UUID,
    item_id: Annotated[str, Path(pattern=r"^[0-9A-Za-z:_\-]{1,64}$")],
    period: ProductPeriodQ = DEFAULT_PERIOD,
    as_of: DateQ = None,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate_r),
    platform: str = Depends(_platform),
) -> dict[str, Any]:
    try:
        async with with_shop_scope(session, shop_id, transaction_ends_after=True):
            body = await queries.product_page(
                session, shop_id, item_id, period=period, as_of=as_of, platform=platform
            )
            body = await reco.attach_card_refs(session, shop_id, "product", body, audience="ops")
            return stamped(body, platform, "product")
    except REFUSALS as exc:
        raise refusal(exc, platform) from None


KolSortQ = Annotated[str, Query(pattern="^(net_profit|orders|gmv|roi_incl_samples|commission)$")]


@router.get(f"{BASE}/kols")
async def ops_shopee_kols(
    shop_id: uuid.UUID,
    period: PeriodQ = DEFAULT_PERIOD,
    month: MonthQ = None,
    start: FromQ = None,
    end: ToQ = None,
    as_of: DateQ = None,
    channel: Annotated[str | None, Query(max_length=64)] = None,
    item_id: Annotated[str | None, Query(pattern=r"^[0-9A-Za-z:_\-]{1,64}$")] = None,
    kol: Annotated[str | None, Query(max_length=120)] = None,
    sort: KolSortQ = "net_profit",
    limit: Annotated[int | None, Query(ge=1, le=1000)] = None,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate_r),
    platform: str = Depends(_platform),
) -> dict[str, Any]:
    """Phân tích › KOL (P91 D-9)."""
    try:
        async with with_shop_scope(session, shop_id, transaction_ends_after=True):
            body = await queries.kol_table(
                session,
                shop_id,
                channel=channel,
                item_id=item_id,
                kol_key=kol,
                sort=sort,
                limit=limit,
                **window_args(period, month, start, end, as_of),
            )
            body = await reco.attach_kol_cards(session, shop_id, body, audience="ops")
            return stamped(body, platform, "kols")
    except REFUSALS as exc:
        raise refusal(exc, platform) from None


KolGroupQ = Annotated[str, Query(pattern="^(channel|campaign_type|kol)$")]


@router.get(f"{BASE}/kols/compare")
async def ops_shopee_kols_compare(
    shop_id: uuid.UUID,
    group: KolGroupQ = "channel",
    period: PeriodQ = DEFAULT_PERIOD,
    month: MonthQ = None,
    start: FromQ = None,
    end: ToQ = None,
    as_of: DateQ = None,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate_r),
    platform: str = Depends(_platform),
) -> dict[str, Any]:
    """Phân tích › KOL › So sánh: by kênh / loại chiến dịch / KOL, and Affiliate vs Ads vs
    the shop's own flows (P100)."""
    try:
        async with with_shop_scope(session, shop_id, transaction_ends_after=True):
            return stamped(
                await queries.kol_compare(
                    session, shop_id, group=group, **window_args(period, month, start, end, as_of)
                ),
                platform,
                "kols_compare",
            )
    except REFUSALS as exc:
        raise refusal(exc, platform) from None


@router.get(f"{BASE}/products/{{item_id}}/kols")
async def ops_shopee_product_kols(
    shop_id: uuid.UUID,
    item_id: Annotated[str, Path(pattern=r"^[0-9A-Za-z:_\-]{1,64}$")],
    period: PeriodQ = DEFAULT_PERIOD,
    month: MonthQ = None,
    start: FromQ = None,
    end: ToQ = None,
    as_of: DateQ = None,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate_r),
    platform: str = Depends(_platform),
) -> dict[str, Any]:
    """Sản phẩm › Tiếp thị liên kết (P91 D-9)."""
    try:
        async with with_shop_scope(session, shop_id, transaction_ends_after=True):
            body = await queries.kol_product_tab(
                session, shop_id, item_id, **window_args(period, month, start, end, as_of)
            )
            body = await reco.attach_kol_cards(session, shop_id, body, audience="ops")
            return stamped(body, platform, "product_kols")
    except REFUSALS as exc:
        raise refusal(exc, platform) from None


@router.get(f"{BASE}/channel-split")
async def ops_shopee_channel_split(
    shop_id: uuid.UUID,
    period: PlanPeriodQ = DEFAULT_PERIOD,
    month: MonthQ = None,
    start: FromQ = None,
    end: ToQ = None,
    as_of: DateQ = None,
    product_id: Annotated[str | None, Query(max_length=64)] = None,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate_r),
    platform: str = Depends(_platform),
) -> dict[str, Any]:
    try:
        async with with_shop_scope(session, shop_id, transaction_ends_after=True):
            return stamped(
                await channel_split.channel_split(
                    session,
                    shop_id,
                    product_id=product_id,
                    platform=platform,
                    **window_args(period, month, start, end, as_of),
                ),
                platform,
                "channel_split",
            )
    except REFUSALS as exc:
        raise refusal(exc, platform) from None


@router.get(f"{BASE}/channel-split/products")
async def ops_shopee_channel_split_products(
    shop_id: uuid.UUID,
    period: PeriodQ = DEFAULT_PERIOD,
    month: MonthQ = None,
    start: FromQ = None,
    end: ToQ = None,
    as_of: DateQ = None,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate_r),
    platform: str = Depends(_platform),
) -> dict[str, Any]:
    try:
        async with with_shop_scope(session, shop_id, transaction_ends_after=True):
            body = stamped(
                await channel_split.channel_split_products(
                    session,
                    shop_id,
                    platform=platform,
                    **window_args(period, month, start, end, as_of),
                ),
                platform,
                "channel_split_products",
            )
            return await signals.with_weakest_metric(  # ETL-B5, D690
                session, shop_id, body, switch=shop_rules.bottleneck_engine_on
            )
    except REFUSALS as exc:
        raise refusal(exc, platform) from None


MetricQ = Annotated[str, Query(pattern="^(views|ctr|ctor|aov|orders|gmv|margin)$")]


@router.get(f"{BASE}/metric-view")
async def ops_shopee_metric_view(
    shop_id: uuid.UUID,
    metric: MetricQ = "gmv",
    period: PeriodQ = DEFAULT_PERIOD,
    month: MonthQ = None,
    start: FromQ = None,
    end: ToQ = None,
    as_of: DateQ = None,
    channel: Annotated[str | None, Query(max_length=32)] = None,
    product_id: Annotated[str | None, Query(max_length=64)] = None,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate_r),
    platform: str = Depends(_platform),
) -> dict[str, Any]:
    try:
        async with with_shop_scope(session, shop_id, transaction_ends_after=True):
            body = stamped(
                await metric_view.metric_view(
                    session,
                    shop_id,
                    metric=metric,
                    audience="ops",
                    channel=channel,
                    product_id=product_id,
                    platform=platform,
                    **window_args(period, month, start, end, as_of),
                ),
                platform,
                "metric_view",
            )
            return await signals.with_signals(
                session, shop_id, body, switch=shop_rules.bottleneck_engine_on, item_id=product_id
            )
    except REFUSALS as exc:
        raise refusal(exc, platform) from None


@router.get(f"{BASE}/kol-section")
async def ops_shopee_kol_section(
    shop_id: uuid.UUID,
    period: PeriodQ = DEFAULT_PERIOD,
    month: MonthQ = None,
    start: FromQ = None,
    end: ToQ = None,
    as_of: DateQ = None,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate_r),
    platform: str = Depends(_platform),
) -> dict[str, Any]:
    try:
        async with with_shop_scope(session, shop_id, transaction_ends_after=True):
            return stamped(
                await metric_view.kol_section(
                    session,
                    shop_id,
                    audience="ops",
                    **window_args(period, month, start, end, as_of),
                ),
                platform,
                "kol_section",
            )
    except REFUSALS as exc:
        raise refusal(exc, platform) from None


EXPORTS = "/shops/{shop_id}/shopee/exports"


@router.get(f"{EXPORTS}/tong-quan.xlsx")
async def ops_shopee_export_tong_quan(
    shop_id: uuid.UUID,
    period: PlanPeriodQ = DEFAULT_PERIOD,
    month: MonthQ = None,
    start: FromQ = None,
    end: ToQ = None,
    as_of: DateQ = None,
    product_id: Annotated[str | None, Query(max_length=64)] = None,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
    name: str = Depends(_gate),
) -> Response:
    try:
        async with with_shop_scope(session, shop_id, transaction_ends_after=True):
            return await export_tong_quan(
                session, shop_id, name, product_id=product_id,
                **window_args(period, month, start, end, as_of),
            )  # fmt: skip
    except REFUSALS as exc:
        raise refusal(exc) from None


@router.get(f"{EXPORTS}/ke-hoach.xlsx")
async def ops_shopee_export_ke_hoach(
    shop_id: uuid.UUID,
    start: FromQ = None,
    end: ToQ = None,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
    name: str = Depends(_gate),
) -> Response:
    try:
        async with with_shop_scope(session, shop_id, transaction_ends_after=True):
            return await export_ke_hoach(session, shop_id, name, start, end)
    except REFUSALS as exc:
        raise refusal(exc) from None


# -- the bottleneck engine switch (D853, D690 (B)): Ops only, every change audited --------------

ENGINE = "/shops/{shop_id}/bottleneck-engine"
#: the audit action of a switch change; config kind (365-day retention), one row per change
ACTION_ENGINE_SET = "bottleneck_engine_set"


class EngineSwitchWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    on: StrictBool


@router.get(ENGINE)
async def ops_get_bottleneck_engine(
    shop_id: uuid.UUID,
    ctx: OpsContext = Depends(viewer),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Whether the shop's bottleneck engine screens and cards are on (default off)."""
    shop = await _view_shop(session, shop_id)
    return {"data": {"on": await shop_rules.bottleneck_engine_on(session, shop.id)}}


@router.put(ENGINE)
async def ops_set_bottleneck_engine(
    shop_id: uuid.UUID,
    body: EngineSwitchWrite,
    ctx: OpsContext = Depends(operator),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Turn the switch on or off (an operator, checked here and again by the writer). The
    switch and its audit row (actor, before ->
    after, time; ``field`` unset, so a change is never merged or undone away) commit together;
    an unchanged value writes neither."""
    shop = await _view_shop(session, shop_id)
    try:
        before, after = await shop_rules.set_bottleneck_engine(
            session, shop.id, on=body.on, by=ctx.staff, user_id=ctx.user.id
        )
        if before != after:
            await audit.record(
                session,
                ctx.staff.actor,
                ACTION_ENGINE_SET,
                shop_id=shop_id,
                before={"on": before},
                after={"on": after},
            )
        await session.commit()
    except shop_rules.SwitchForbidden:  # the service's own check (the router's is operator)
        await session.rollback()
        raise HTTPException(status_code=403, detail="Role too low") from None
    except shop_rules.RuleValidationError as exc:
        await session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except Exception:
        await session.rollback()
        raise
    return {"data": {"on": after, "changed": before != after}}
