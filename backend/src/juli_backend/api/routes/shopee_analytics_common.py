"""What the Demo (seller) and Ops (viewer) Shopee analytics routes share: the query model, the
error mapping and the ``Shopee only`` check. The two route modules are thin skins over
``services/shopee_analytics/queries.py``; neither builds a number.

Responses never carry buyer data: the service reads ``shopee_order_lines``, which has no buyer
column, and the payloads aggregate (``order_ref`` never leaves the service). Ads figures carry
their placed-order label; every profit figure carries its assumed-cost share.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse, Response

from juli_backend.services.metrics import Platform
from juli_backend.services.shopee_analytics import (
    InvalidWindow,
    NoShopeeData,
    ProductNotFound,
    RowsNotMaterialized,
)

#: ``auto`` (also what a request without ``period`` gets): the screen's default period, the newest
#: 30 days whose known-cost share passes the profit gate (``shopee_analytics.default_period``);
#: the payload names its dates in ``default_period``. Any other value is the seller's choice.
PeriodQ = Annotated[
    str,
    Query(
        pattern="^(auto|7d|30d|90d|month|custom)$",
        description="auto | 7d | 30d | 90d | month | custom",
    ),
]
#: Tổng quan's "Cả kế hoạch" adds ``plan``: the running cards' span (channel-split only)
PlanPeriodQ = Annotated[
    str,
    Query(
        pattern="^(auto|7d|30d|90d|month|custom|plan)$",
        description="auto | 7d | 30d | 90d | month | custom | plan",
    ),
]
#: the product page: its three periods, or ``auto`` (the default 30 days)
ProductPeriodQ = Annotated[str, Query(pattern="^(auto|7d|30d|90d)$")]
#: the period a request without ``period`` opens on
DEFAULT_PERIOD = "auto"
MonthQ = Annotated[
    str | None, Query(pattern=r"^\d{4}-\d{2}$", description="YYYY-MM with period=month")
]
DateQ = Annotated[date | None, Query()]


NO_DATA_BY_PLATFORM: dict[str, dict[str, str]] = {
    "shopee": {"code": "no_shopee_data", "message": "Shop chưa có dữ liệu Shopee."},
    "tiktok": {"code": "no_tiktok_data", "message": "Shop chưa có dữ liệu TikTok Shop."},
}


def stamped(body: dict[str, Any], platform: str, kind: str | None = None) -> dict[str, Any]:
    """Sets the ``platform`` key of a page payload for a non-Shopee shop (the builders write the
    platform's name themselves) and, given the payload ``kind``, applies ``ads_gate`` (profit needs
    ads). A Shopee payload is returned as it is."""
    from juli_backend.services.shopee_analytics import ads_gate

    if platform == Platform.shopee:
        return body
    if "platform" in body:
        body["platform"] = platform
    return body if kind is None else ads_gate.apply(body, kind, platform)


def refusal(exc: Exception, platform: str = "shopee") -> HTTPException:
    if isinstance(exc, RowsNotMaterialized):
        # P99b: a window without stored daily rows shows this state, never numbers
        return HTTPException(status.HTTP_409_CONFLICT, detail=exc.json())
    if isinstance(exc, NoShopeeData):
        return HTTPException(
            status.HTTP_409_CONFLICT,
            detail=dict(NO_DATA_BY_PLATFORM.get(platform, NO_DATA_BY_PLATFORM["shopee"])),
        )
    if isinstance(exc, ProductNotFound):
        return HTTPException(
            status.HTTP_404_NOT_FOUND, detail={"code": "product_not_found", "message": str(exc)}
        )
    if isinstance(exc, InvalidWindow):
        return HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "invalid_period", "message": str(exc)},
        )
    return HTTPException(
        status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail={"code": "invalid_request", "message": str(exc)},
    )


async def rows_missing_response(request: Request, exc: Exception) -> JSONResponse:
    """P99b: any Shopee screen (Tổng quan, Sản phẩm, xếp hạng, Luồng, Tự tạo, Kế hoạch) whose
    window has data days without stored daily rows answers 409 ``rows_not_materialized`` with the
    Vietnamese message -- never figures from the raw tables."""
    body = exc.json() if isinstance(exc, RowsNotMaterialized) else {"code": "rows_not_materialized"}
    return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"detail": body})


def install_rows_missing_handler(app: FastAPI) -> None:
    app.add_exception_handler(RowsNotMaterialized, rows_missing_response)


REFUSALS = (RowsNotMaterialized, NoShopeeData, ProductNotFound, InvalidWindow, ValueError)


def window_args(
    period: str, month: str | None, start: date | None, end: date | None, as_of: date | None
) -> dict[str, Any]:
    return {"period": period, "month": month, "start": start, "end": end, "as_of": as_of}


XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def xlsx_response(name: str, data: bytes) -> Response:
    """A workbook as a download (the file name is URL-encoded, RFC 5987)."""
    return Response(
        data,
        media_type=XLSX_TYPE,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"},
    )


async def export_tong_quan(session: Any, shop_id: Any, shop_name: str, **args: Any) -> Response:
    """The Tổng quan workbook of the period / level the screen shows (a pure read)."""
    from juli_backend.services.exports import collect, tong_quan_xlsx
    from juli_backend.services.shop_rules import rules as shop_rules

    data = await collect.collect_tong_quan(
        session,
        shop_id,
        shop_name=shop_name,
        now=datetime.now(UTC),
        signals_switch=shop_rules.bottleneck_engine_on,  # ETL-B5 D853: per-shop switch
        **args,
    )
    return xlsx_response(tong_quan_xlsx.file_name(data), tong_quan_xlsx.build_bytes(data))


async def export_ke_hoach(
    session: Any,
    shop_id: Any,
    shop_name: str,
    start: date | None = None,
    end: date | None = None,
) -> Response:
    """The Kế hoạch workbook of ``start..end`` (default: the newest data month to date; a pure
    read)."""
    from juli_backend.services.exports import collect, ke_hoach_xlsx

    data = await collect.collect_ke_hoach(
        session, shop_id, shop_name=shop_name, now=datetime.now(UTC), start=start, end=end
    )
    return xlsx_response(ke_hoach_xlsx.file_name(data), ke_hoach_xlsx.build_bytes(data))


async def shop_refs(session: Any, user_id: Any) -> list[Any]:
    """The shops of the "Tất cả shop" gate: every shop the user can access (the membership-aware
    read ``GET /v1/shops`` and ``get_active_shop`` use), oldest first."""
    from juli_backend.database import ShopsRepo
    from juli_backend.services.exports import collect

    shops = await ShopsRepo(session).list_for_authorization(user_id)
    shops.sort(key=lambda s: (s.created_at, str(s.id)))
    return [collect.ShopRef(s.id, s.shop_name, s.platform) for s in shops]


async def export_tong_quan_all(session: Any, user_id: Any, **args: Any) -> Response:
    """The Tổng quan workbook of every shop the user can access: a column per shop and a Tổng."""
    from juli_backend.services.exports import collect, tong_quan_xlsx
    from juli_backend.services.shop_rules import rules as shop_rules

    datas = await collect.collect_tong_quan_shops(
        session,
        await shop_refs(session, user_id),
        user_id=user_id,
        now=datetime.now(UTC),
        signals_switch=shop_rules.bottleneck_engine_on,  # ETL-B5 D853: per-shop switch
        **args,
    )
    return xlsx_response(
        tong_quan_xlsx.file_name_multi(datas), tong_quan_xlsx.build_multi_bytes(datas)
    )


async def export_ke_hoach_all(
    session: Any, user_id: Any, start: date | None, end: date | None
) -> Response:
    """The Kế hoạch workbook of every shop the user can access (one date range)."""
    from juli_backend.services.exports import collect, ke_hoach_xlsx
    from juli_backend.services.shopee_analytics import service

    shops = await shop_refs(session, user_id)
    if start is None or end is None:
        first = next((s for s in shops if s.platform == "shopee"), None)
        window = None if first is None else await service.resolve(session, first.id)
        if window is None:
            raise ValueError("no data")
        end = end or window.end
        start = start or end.replace(day=1)
    data = await collect.collect_ke_hoach_shops(
        session, shops, user_id=user_id, now=datetime.now(UTC), start=start, end=end
    )
    return xlsx_response(ke_hoach_xlsx.file_name(data), ke_hoach_xlsx.build_bytes(data))
