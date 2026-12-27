"""The ingest gateway and Juli Connector pairing (fast track P24, D31.3 / D31.4).

Two kinds of caller:

- the SELLER, signed in on demo.app-juli.com (Supabase JWT + ``X-Shop-Id``):
  ``POST /v1/ingest/pairing-codes``, ``GET /v1/ingest/tokens``,
  ``DELETE /v1/ingest/tokens/{token_id}``;
- the EXTENSION (or another source) holding an ingest token
  (``Authorization: Bearer jci_...``): ``POST /v1/ingest/pair`` (no token yet:
  the pairing code), ``POST /v1/ingest/token/rotate``, ``GET`` / ``POST
  /v1/ingest/status``, ``POST /v1/ingest/connector-events`` (a stop that halted every
  reader: metadata for Ops, P97) and ``POST /v1/ingest/{platform}/{dataset}``.

An ingest token is accepted by these routes only; it is not a Supabase JWT, so
every other route refuses it. Errors carry a stable ``code`` for the client.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, TypeVar

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.api.dependencies import get_active_shop
from juli_backend.core.security import get_current_user
from juli_backend.database import Shop, User, get_session
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.models.ingest import PLATFORM_SHOPEE
from juli_backend.models.shopee_connector import ShopeeConnectorState, ShopeeConnectorTokenState
from juli_backend.repositories import utc_now_naive
from juli_backend.services import ingest as ingest_service
from juli_backend.services.capabilities import reads_seller_centre
from juli_backend.services.ingest import read_days
from juli_backend.services.ingest import shopeeanalytics_keyword as sa_keyword
from juli_backend.services.ingest import shopeeanalytics_market as sa_market
from juli_backend.services.ingest.schemas import SaKeywordPost, SaMarketPost
from juli_backend.services.ingest.shopeeanalytics_market import SaIngestResult
from juli_backend.services.shopee_recommendations import connector_state

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ingest", tags=["ingest"])

_PLATFORMS = ("shopee", "tiktok")
#: refused posts kept in the audit log: (how many, per how many seconds), per shop and dataset
_REFUSALS_KEPT = (10, 3600)


def _error(status_code: int, code: str, **more: Any) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, **more})


async def _rate_limited(key: str, limit: tuple[int, int]) -> None:
    decision = await ingest_service.get_ingest_rate_gate().hit(key, limit[0], limit[1])
    if not decision.allowed:
        logger.info("ingest_rate_limited", extra={"key": key})
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": "rate_limited", "retry_after_seconds": decision.retry_after_seconds},
            headers={"Retry-After": str(decision.retry_after_seconds)},
        )


async def _declared_version(request: Request, header: str | None) -> str | None:
    """The Connector's version: its header, else (POST) the body's ``source_version``."""
    if header and header.strip():
        return header.strip()
    if request.method != "POST":
        return None
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > ingest_service.MAX_BODY_BYTES:
        return None  # the route refuses an oversize body itself
    try:
        body = json.loads(await request.body())
    except (ValueError, UnicodeDecodeError):
        return None
    version = body.get("source_version") if isinstance(body, dict) else None
    return version if isinstance(version, str) else None


async def get_ingest_principal(
    request: Request,
    authorization: str | None = Header(default=None),
    x_connector_version: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> ingest_service.IngestPrincipal:
    """The live ingest token in ``Authorization: Bearer``, or 401. A Connector older than the
    minimum version gets 426 ``connector_upgrade_required`` before anything is written, and so
    does a Connector-paired token whose request names no version; a loader-script token that
    names none is let through (C5a)."""
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise _error(status.HTTP_401_UNAUTHORIZED, "missing_token")
    principal = await ingest_service.resolve_token(session, token.strip(), utc_now_naive())
    if principal is None:
        await session.rollback()
        raise _error(status.HTTP_401_UNAUTHORIZED, "invalid_token")
    await _rate_limited(f"shop:{principal.shop_id}", ingest_service.shop_limit())
    declared = await _declared_version(request, x_connector_version)
    if ingest_service.min_version.refuses(declared, from_connector=principal.from_connector):
        await session.rollback()
        raise _error(
            status.HTTP_426_UPGRADE_REQUIRED,
            ingest_service.min_version.UPGRADE_CODE,
            minimum=ingest_service.min_version.minimum(),
        )
    return principal


async def _json_body(request: Request) -> Any:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > ingest_service.MAX_BODY_BYTES:
        raise _error(status.HTTP_413_CONTENT_TOO_LARGE, "body_too_large")
    raw = await request.body()
    if len(raw) > ingest_service.MAX_BODY_BYTES:
        raise _error(status.HTTP_413_CONTENT_TOO_LARGE, "body_too_large")
    try:
        return json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise _error(status.HTTP_400_BAD_REQUEST, "invalid_json") from None


def _validation_error(exc: ValidationError) -> HTTPException:
    errors = [
        {"loc": list(e.get("loc", ())), "msg": e.get("msg", ""), "type": e.get("type", "")}
        for e in exc.errors(include_url=False, include_input=False)[:20]
    ]
    return _error(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_body", errors=errors)


def _client_key(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    host = forwarded or (request.client.host if request.client else "unknown")
    return host[:64]


def _iso_z(value: datetime | None) -> str | None:
    return value.isoformat() + "Z" if value else None


def _token_json(issued: ingest_service.IssuedToken) -> dict[str, Any]:
    return {
        "token": issued.token,
        "token_id": str(issued.token_id),
        "shop_id": str(issued.shop_id),
        "platform": issued.platform,
        "expires_at": issued.expires_at.isoformat() + "Z",
        "rotate_after": issued.rotate_after.isoformat() + "Z",
    }


# -- seller (Supabase JWT + X-Shop-Id) ---------------------------------------------------


@router.post("/pairing-codes", status_code=status.HTTP_201_CREATED)
async def create_pairing_code(
    user: User = Depends(get_current_user),
    shop: Shop = Depends(get_active_shop),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """A 10-minute, single-use code the seller types into the Juli Connector."""
    try:
        issued = await ingest_service.create_pairing_code(
            session, shop=shop, user_id=user.id, now=utc_now_naive()
        )
    except ingest_service.PairingError as exc:
        await session.rollback()
        raise _error(exc.status, exc.code) from None
    await session.commit()
    return {
        "code": issued.code,
        "expires_at": issued.expires_at.isoformat() + "Z",
        "ttl_seconds": int(ingest_service.PAIRING_CODE_TTL.total_seconds()),
    }


@router.get("/shop-status")
async def get_shop_ingest_status(
    shop: Shop = Depends(get_active_shop),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The seller's Cài đặt › Juli Connector page (Connector 0.3.17, owner 2026-11-13): what Juli
    has received per dataset (last upload, the day the numbers reach, stopped after a Seller
    Centre change), the same entries the extension's popup reads with its own token."""
    platform = getattr(shop, "platform", None) or PLATFORM_SHOPEE
    datasets = await ingest_service.dataset_status(session, shop_id=shop.id, platform=platform)
    if platform == PLATFORM_SHOPEE:
        # C2: the newest day held per daily dataset and, while behind, how far the read has got.
        held = await read_days.progress(session, shop.id, platform)
        state = await session.get(ShopeeConnectorState, shop.id)
        blocked = read_days.blocked_by_dataset(
            state.reader_blocks if state else None, connector_state.READER_DATASETS
        )
        for entry in datasets:
            entry.update(held.get(entry["dataset"], {}))
            entry["blocked"] = blocked.get(entry["dataset"])
    return {"platform": platform, "datasets": datasets}


@router.get("/tokens")
async def list_ingest_tokens(
    shop: Shop = Depends(get_active_shop),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The shop's connector tokens (never the token or its hash)."""
    tokens = await ingest_service.list_tokens(session, shop.id)
    states = {
        s.token_id: s
        for s in (
            await session.execute(
                select(ShopeeConnectorTokenState).where(
                    ShopeeConnectorTokenState.shop_id == shop.id
                )
            )
        ).scalars()
    }
    now = utc_now_naive()
    return {
        "data": [
            {
                "id": str(t.id),
                "platform": t.platform,
                "client_label": t.client_label,
                "install_id": t.install_id,
                # Per-computer state (migration 135) when this token has reported; else the
                # token's own last use.
                "connector_version": states[t.id].connector_version if t.id in states else None,
                "last_seen_at": _iso_z(
                    (states[t.id].heartbeat_at if t.id in states else None) or t.last_used_at
                ),
                "created_at": t.created_at.isoformat() + "Z",
                "expires_at": t.expires_at.isoformat() + "Z",
                "last_used_at": t.last_used_at.isoformat() + "Z" if t.last_used_at else None,
                "revoked_at": t.revoked_at.isoformat() + "Z" if t.revoked_at else None,
                "superseded_at": t.superseded_at.isoformat() + "Z" if t.superseded_at else None,
                "active": t.revoked_at is None
                and t.expires_at > now
                and (
                    t.superseded_at is None or now < t.superseded_at + ingest_service.ROTATION_GRACE
                ),
            }
            for t in tokens
        ]
    }


@router.post("/tokens/revoke-inactive")
async def revoke_inactive_ingest_tokens(
    user: User = Depends(get_current_user),
    shop: Shop = Depends(get_active_shop),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """F6.5 "Gỡ tất cả máy cũ": revoke this shop's tokens not seen for 14 days (no other shop's)."""
    shop_id, user_id = shop.id, user.id
    count = await ingest_service.revoke_inactive(
        session, shop_id=shop_id, reason="seller_inactive", now=utc_now_naive()
    )
    await session.commit()
    logger.info(
        "ingest_inactive_tokens_revoked_by_seller",
        extra={"shop_id": str(shop_id), "user_id": str(user_id), "count": count},
    )
    return {"revoked": count}


@router.delete("/tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_ingest_token(
    token_id: uuid.UUID,
    user: User = Depends(get_current_user),
    shop: Shop = Depends(get_active_shop),
    session: AsyncSession = Depends(get_session),
) -> Response:
    """The seller disconnects a browser: the token (and its rotations) stop at once."""
    shop_id, user_id = shop.id, user.id
    found = await ingest_service.revoke_token(
        session, shop_id=shop_id, token_id=token_id, reason="seller", now=utc_now_naive()
    )
    if not found:
        await session.rollback()
        raise _error(status.HTTP_404_NOT_FOUND, "token_not_found")
    await session.commit()
    logger.info(
        "ingest_token_revoked_by_seller",
        extra={"shop_id": str(shop_id), "user_id": str(user_id), "token_id": str(token_id)},
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# -- extension ------------------------------------------------------------------------


@router.post("/pair")
async def pair(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Exchange a pairing code for an ingest token (no Juli session involved)."""
    await _rate_limited(f"pair:{_client_key(request)}", ingest_service.pair_limit())
    limit, window = ingest_service.pair_limit()
    await _rate_limited("pair:all", (limit * 30, window))
    try:
        body = ingest_service.PairRequest.model_validate(await _json_body(request))
    except ValidationError as exc:
        raise _validation_error(exc) from None
    try:
        issued = await ingest_service.redeem_pairing_code(
            session,
            code=body.code,
            platform=body.platform,
            platform_shop_id=body.platform_shop_id,
            client_label=body.client_label,
            install_id=body.install_id,
            now=utc_now_naive(),
        )
    except ingest_service.PairingError as exc:
        await session.rollback()
        raise _error(exc.status, exc.code) from None
    await session.commit()
    return _token_json(issued)


@router.post("/token/rotate")
async def rotate(
    principal: ingest_service.IngestPrincipal = Depends(get_ingest_principal),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    try:
        issued = await ingest_service.rotate_token(session, principal, now=utc_now_naive())
    except ingest_service.PairingError as exc:
        await session.rollback()
        raise _error(exc.status, exc.code) from None
    await session.commit()
    return _token_json(issued)


@router.get("/status")
async def get_status(
    principal: ingest_service.IngestPrincipal = Depends(get_ingest_principal),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """For the extension popup: last ingest and drift per dataset, token expiry."""
    async with with_shop_scope(session, principal.shop_id):
        datasets = await ingest_service.dataset_status(
            session, shop_id=principal.shop_id, platform=principal.platform
        )
    await session.commit()
    return {
        "shop_id": str(principal.shop_id),
        "platform": principal.platform,
        "token": {
            "expires_at": principal.expires_at.isoformat() + "Z",
            "rotate_after": principal.rotate_after.isoformat() + "Z",
        },
        "datasets": datasets,
    }


@router.post("/status")
async def post_status(
    request: Request,
    principal: ingest_service.IngestPrincipal = Depends(get_ingest_principal),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The extension reports schema drift (or its end) for one dataset."""
    try:
        report = ingest_service.DriftReport.model_validate(await _json_body(request))
    except ValidationError as exc:
        raise _validation_error(exc) from None
    if report.platform != principal.platform:
        raise _error(status.HTTP_403_FORBIDDEN, "platform_not_allowed")
    try:
        async with with_shop_scope(session, principal.shop_id):
            await ingest_service.report_drift(
                session, shop_id=principal.shop_id, report=report, now=utc_now_naive()
            )
    except LookupError:
        await session.rollback()
        raise _error(status.HTTP_404_NOT_FOUND, "unknown_dataset") from None
    await session.commit()
    return {"dataset": report.dataset, "drift": report.state}


@router.post("/connector-events", status_code=status.HTTP_202_ACCEPTED)
async def post_connector_event(
    request: Request,
    principal: ingest_service.IngestPrincipal = Depends(get_ingest_principal),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The Connector stopped every reader (CAPTCHA, login wall, 429 / 403): metadata for Ops."""
    try:
        event = ingest_service.ConnectorEvent.model_validate(await _json_body(request))
    except ValidationError as exc:
        raise _validation_error(exc) from None
    if event.platform != principal.platform:
        raise _error(status.HTTP_403_FORBIDDEN, "platform_not_allowed")
    # A stuck client must not flood the audit log: a few stops an hour are all a real one makes.
    await _rate_limited(f"connector-event:{principal.shop_id}", (10, 3600))
    async with with_shop_scope(session, principal.shop_id):
        now = utc_now_naive()
        await ingest_service.record_connector_event(
            session, shop_id=principal.shop_id, event=event, now=now
        )
        # 0.3.55: a per-page wall (password re-check, login, CAPTCHA, no permission on ONE page)
        # also joins the computer's reader_blocks like a non-daily run report, so it shows while
        # the run that met it still goes (here, not in services.ingest: it may not import
        # shopee_recommendations)
        outcomes = (
            connector_state.block_outcomes_of_event(event.reader, event.status, event.code)
            if reads_seller_centre(event.platform)
            else {}
        )
        if outcomes:
            await connector_state.record_reader_blocks(
                session,
                principal.shop_id,
                outcomes,
                now=now,
                daily=False,
                token_id=principal.token_id,
            )
    await session.commit()
    return {"recorded": True}


@router.post("/{platform}/{dataset}")
async def post_dataset(
    platform: str,
    dataset: str,
    request: Request,
    principal: ingest_service.IngestPrincipal = Depends(get_ingest_principal),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """One dataset for the token's shop: raw kept, normalized days upserted.

    Every refusal of an authenticated post is kept in the audit log (batch 10, TD-11), not only
    the gateway's own: a wrong platform, an unknown dataset, an unreadable or invalid body and a
    shop mismatch too. An unknown platform (not a Juli route) and an oversized body are not."""
    if platform not in _PLATFORMS:
        raise _error(status.HTTP_404_NOT_FOUND, "unknown_platform")
    if platform != principal.platform:
        await _keep_refusal(session, principal, platform, dataset, None, "platform_not_allowed")
        raise _error(status.HTTP_403_FORBIDDEN, "platform_not_allowed")
    if platform == PLATFORM_SHOPEE and dataset == sa_market.DATASET:
        return await _post_sa(
            request, principal, session, sa_market.DATASET, SaMarketPost, sa_market.ingest
        )
    if platform == PLATFORM_SHOPEE and dataset == sa_keyword.DATASET:
        return await _post_sa(
            request, principal, session, sa_keyword.DATASET, SaKeywordPost, sa_keyword.ingest
        )
    if ingest_service.dataset_spec(platform, dataset) is None:
        await _keep_refusal(session, principal, platform, dataset, None, "unknown_dataset")
        raise _error(status.HTTP_404_NOT_FOUND, "unknown_dataset")
    try:
        raw_body = await _json_body(request)
    except HTTPException as exc:
        code = exc.detail.get("code") if isinstance(exc.detail, dict) else None
        if code == "invalid_json":
            await _keep_refusal(session, principal, platform, dataset, None, "invalid_json")
        raise
    try:
        body = ingest_service.IngestBody.model_validate(raw_body)
    except ValidationError as exc:
        await _keep_refusal(session, principal, platform, dataset, None, "invalid_body")
        raise _validation_error(exc) from None
    if (
        principal.platform_shop_id
        and body.platform_shop_id
        and principal.platform_shop_id != body.platform_shop_id
    ):
        logger.warning(
            "ingest_shop_mismatch",
            extra={"shop_id": str(principal.shop_id), "token_id": str(principal.token_id)},
        )
        await _keep_refusal(session, principal, platform, dataset, body, "shop_mismatch")
        raise _error(status.HTTP_409_CONFLICT, "shop_mismatch")
    try:
        async with with_shop_scope(session, principal.shop_id):
            result = await ingest_service.ingest(
                session,
                shop_id=principal.shop_id,
                platform=platform,
                dataset=dataset,
                body=body,
                token_id=principal.token_id,
                now=utc_now_naive(),
            )
    except ingest_service.IngestRejected as exc:
        await session.rollback()
        logger.info(
            "ingest_rejected",
            extra={
                "shop_id": str(principal.shop_id),
                "platform": platform,
                "dataset": dataset,
                "code": exc.code,
                "errors": len(exc.errors),
            },
        )
        await _keep_refusal(session, principal, platform, dataset, body, exc.code, exc.errors)
        raise _error(exc.status, exc.code, errors=exc.errors) from None
    await session.commit()
    return result.to_json()


_SaPost = TypeVar("_SaPost", SaMarketPost, SaKeywordPost)


async def _post_sa(
    request: Request,
    principal: ingest_service.IngestPrincipal,
    session: AsyncSession,
    dataset: str,
    model: type[_SaPost],
    run: Callable[..., Awaitable[SaIngestResult]],
) -> dict[str, Any]:
    """ETL-I4 (ADR-126): the Connector's ShopeeAnalytics reads, one keyword per post, in their
    own bodies: the market tool (``SaMarketPost``, ``services/ingest/shopeeanalytics_market.py``)
    and the keyword page (``SaKeywordPost``, ``services/ingest/shopeeanalytics_keyword.py``),
    whose ``ingest`` checks and stores it. Refusals are kept in the audit log like the gateway's."""
    platform = PLATFORM_SHOPEE
    try:
        raw_body = await _json_body(request)
    except HTTPException as exc:
        code = exc.detail.get("code") if isinstance(exc.detail, dict) else None
        if code == "invalid_json":
            await _keep_refusal(session, principal, platform, dataset, None, "invalid_json")
        raise
    try:
        post = model.model_validate(raw_body)
    except ValidationError as exc:
        await _keep_refusal(session, principal, platform, dataset, None, "invalid_body")
        raise _validation_error(exc) from None
    try:
        async with with_shop_scope(session, principal.shop_id):
            result = await run(session, shop_id=principal.shop_id, post=post, now=utc_now_naive())
    except ingest_service.IngestRejected as exc:
        await session.rollback()
        logger.info(
            "ingest_rejected",
            extra={
                "shop_id": str(principal.shop_id),
                "platform": platform,
                "dataset": dataset,
                "code": exc.code,
                "source_version": post.source_version,
            },
        )
        await _keep_refusal(session, principal, platform, dataset, None, exc.code, exc.errors)
        raise _error(exc.status, exc.code, errors=exc.errors) from None
    await session.commit()
    return result.to_json()


async def _keep_refusal(
    session: AsyncSession,
    principal: ingest_service.IngestPrincipal,
    platform: str,
    dataset: str,
    body: ingest_service.IngestBody | None,
    code: str,
    problems: list[dict[str, Any]] | None = None,
) -> None:
    """The refused post where Ops looks (C14). A few an hour per shop and dataset, so a client
    that keeps retrying cannot flood the audit log; a failed write never changes the answer
    (fix1 F6: whatever the failure, the gate or the write: logged by type, no PII).

    ``body`` is None when the post was refused before its body was read or validated (no
    sender to name). A dataset the gateway does not know shares one budget per shop, so random
    names cannot open a fresh budget each, and only its first 64 characters are kept."""
    known = ingest_service.dataset_spec(platform, dataset) is not None
    bucket = dataset if known else "(unknown)"
    try:
        decision = await ingest_service.get_ingest_rate_gate().hit(
            f"ingest-refused:{principal.shop_id}:{bucket}", *_REFUSALS_KEPT
        )
        if not decision.allowed:
            return
        async with with_shop_scope(session, principal.shop_id):
            await ingest_service.record_refusal(
                session,
                shop_id=principal.shop_id,
                platform=platform,
                dataset=dataset if known else dataset[:64],
                code=code,
                source=body.source if body is not None else None,
                source_version=body.source_version if body is not None else None,
                token_id=principal.token_id,
                now=utc_now_naive(),
                problems=problems,
            )
        await session.commit()
    except Exception as exc:  # the audit copy is best effort: the refusal answer stands
        try:
            await session.rollback()
        except Exception as rollback_exc:
            logger.warning(
                "ingest_refusal_rollback_failed",
                extra={"error_type": type(rollback_exc).__name__},
            )
        logger.warning(
            "ingest_refusal_not_kept",
            extra={
                "shop_id": str(principal.shop_id),
                "dataset": dataset,
                "code": code,
                "error_type": type(exc).__name__,
            },
        )
