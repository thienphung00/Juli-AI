"""TikTok Shop OAuth — the seller-initiated start, and the public callback.

Two halves of one handshake, and they differ in exactly one respect that
matters: ``GET /start`` **requires the Supabase JWT**, because the user id it
seals into the signed state becomes the shop's owner; ``GET /callback`` is
public, because TikTok is the caller and carries no Juli session — the state
minted at ``/start`` is the only thing that identifies the seller there.

P4-isv-callback-return (Shopee ISV requirement 3, D448): the callback sends the
browser back to the seller web app with a 303 (success: Kết nối shop selects the
new shop and opens Tổng quan; failure: Kết nối shop with an error code). JSON is
kept for a caller that asks for it with ``Accept: application/json``.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.config.runtime import seller_app_base_url
from juli_backend.core.security import ShopClaimedByAnotherAccount, get_current_user
from juli_backend.core.security.exceptions import Unauthorized
from juli_backend.database import User, UsersRepo, get_session
from juli_backend.services import businesses
from juli_backend.services.tiktok.oauth import (
    TikTokOAuthInfrastructureService,
    TikTokOAuthNotConfiguredError,
    TikTokOAuthTokenExchangeFailed,
    begin_tiktok_oauth,
    build_tiktok_oauth_service,
    complete_tiktok_oauth_callback,
)
from juli_backend.services.tiktok.schemas import (
    TikTokOAuthCallbackResult,
    TikTokOAuthStartResult,
)

router = APIRouter(prefix="/auth/tiktok", tags=["auth"])


def get_tiktok_oauth_service() -> TikTokOAuthInfrastructureService:
    try:
        return build_tiktok_oauth_service()
    except TikTokOAuthNotConfiguredError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="TikTok OAuth is not configured",
        ) from exc


@router.get("/start", response_model=TikTokOAuthStartResult)
async def tiktok_oauth_start(
    staff_access_consent: bool = Query(default=False),
    business_id: uuid.UUID | None = Query(default=None),
    user: User = Depends(get_current_user),
    oauth_service: TikTokOAuthInfrastructureService = Depends(get_tiktok_oauth_service),
    session: AsyncSession = Depends(get_session),
) -> TikTokOAuthStartResult:
    """Begin connecting the authenticated seller's TikTok Shop (issue #1970).

    ``get_current_user`` is the security boundary: the connecting user is taken
    from the verified JWT and from nowhere else. There is deliberately no
    ``user_id`` parameter — accepting one would let any caller mint a state
    naming somebody else and bind their own TikTok shop to that person's
    account.

    Answers with the authorize URL rather than a 302 so the browser can call it
    with its bearer token (a top-level navigation cannot carry one) and then
    navigate itself.
    """
    if business_id is not None:
        # P101 W1: the switcher's business must be the caller's own.
        if await businesses.member_of(session, business_id, user.id) is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail={"code": "business_not_found"}
            )
    result = begin_tiktok_oauth(user.id, oauth_service=oauth_service, business_id=business_id)
    if staff_access_consent:
        # Fast track P16 (D25.6): the seller ticked "Juli staff may access my
        # shop data to support and operate the service" on the connect screen.
        await UsersRepo(session).record_staff_access_consent(user.id)
        await session.commit()
    return result


#: The seller web app's connect page; every callback outcome lands there (P4-isv-callback-return).
CONNECT_PAGE_PATH = "/auth/connect-shop"
MISSING_CODE_DETAIL = "Missing required query parameter: code"


def get_tiktok_oauth_service_or_none() -> TikTokOAuthInfrastructureService | None:
    """:func:`get_tiktok_oauth_service` for the callback, where "not configured" is a redirect."""
    try:
        return build_tiktok_oauth_service()
    except TikTokOAuthNotConfiguredError:
        return None


def _wants_json(request: Request) -> bool:
    """A caller that asks for JSON and not HTML (tests, scripts) keeps the JSON answer."""
    accept = request.headers.get("accept", "").lower()
    return "application/json" in accept and "text/html" not in accept


def _to_connect_page(
    *, error: str | None = None, shop_id: uuid.UUID | None = None
) -> RedirectResponse:
    """303 to the web app. The Location is the configured base, a fixed path and either an
    allowlisted error code or a server-provisioned shop UUID -- nothing from the request."""
    query = f"error={error}" if error else (f"connected={shop_id}" if shop_id else "")
    url = f"{seller_app_base_url()}{CONNECT_PAGE_PATH}"
    location = f"{url}?{query}" if query else url
    return RedirectResponse(location, status_code=status.HTTP_303_SEE_OTHER)


def _fail(request: Request, error: str, status_code: int, detail: str) -> RedirectResponse:
    if _wants_json(request):
        raise HTTPException(status_code=status_code, detail=detail)
    return _to_connect_page(error=error)


@router.get(
    "/callback",
    response_model=TikTokOAuthCallbackResult,
    responses={303: {"description": "Back to the seller web app's Kết nối shop page"}},
)
async def tiktok_oauth_callback(
    request: Request,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    app_key: str | None = Query(default=None),
    locale: str | None = Query(default=None),
    shop_region: str | None = Query(default=None),
    oauth_service: TikTokOAuthInfrastructureService | None = Depends(
        get_tiktok_oauth_service_or_none
    ),
    session: AsyncSession = Depends(get_session),
) -> TikTokOAuthCallbackResult | RedirectResponse:
    """Accept TikTok OAuth redirect, validate parameters, exchange the code, send the seller back.

    Any callback without ``code`` is ``missing_code`` (the seller cancelled), whatever
    ``error``/``error_description`` TikTok adds: that text is never echoed.
    """
    if oauth_service is None:
        return _fail(
            request,
            "unavailable",
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "TikTok OAuth is not configured",
        )
    if not code:
        return _fail(request, "missing_code", status.HTTP_400_BAD_REQUEST, MISSING_CODE_DETAIL)

    try:
        result = await complete_tiktok_oauth_callback(
            session,
            code=code,
            state=state,
            app_key=app_key,
            locale=locale,
            shop_region=shop_region,
            oauth_service=oauth_service,
        )
    except ShopClaimedByAnotherAccount as exc:
        # A subclass of Unauthorized: caught first so the seller is told the real reason.
        return _fail(request, "shop_claimed", status.HTTP_401_UNAUTHORIZED, str(exc))
    except Unauthorized as exc:
        return _fail(request, "state_invalid", status.HTTP_401_UNAUTHORIZED, str(exc))
    except TikTokOAuthTokenExchangeFailed:
        return _fail(
            request, "exchange_failed", status.HTTP_502_BAD_GATEWAY, "TikTok token exchange failed"
        )
    if _wants_json(request):
        return result
    return _to_connect_page(shop_id=result.shop_id)
