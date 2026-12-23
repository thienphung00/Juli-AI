"""Juli Ops: Shopee keywords -- "Từ khóa" (ADR-119, owner grill D81.4-D81.8).

Mounted beside ``api/routes/ops.py`` under ``/v1/ops`` with the same auth dependencies
(Cloudflare Access → Supabase → active staff row → role) and PII-masking route class.

- ``GET  /v1/ops/shops/{id}/shopee/keywords[?min_volume=]`` (Xem+) -- the board: keyword
  combinations, latest metrics, weekly volume, related keywords, coverage, and products with
  no keyword above ``min_volume`` (title-proposal candidates).
- ``POST /v1/ops/shops/{id}/shopee/keywords/seeds/generate`` (Vận hành) -- "Tạo từ khóa từ
  tiêu đề": decompose the shop's item titles into ``shop_keyword_seeds`` and, when the shop's
  gated model is available, refine them with one call (P100-G; "từ gần nghĩa" come back in
  ``near_keywords`` and are stored disabled). Audited ``keyword_seeds_generate`` with a
  ``titles_hash``: the same titles after a model run are not sent again.
- ``PUT  /v1/ops/shops/{id}/shopee/keywords/seeds/{seed_id}`` (Vận hành) -- keep or drop one
  combination (``enabled``). Audited ``keyword_seed_toggle``.
- ``POST /v1/ops/market/keyword-metrics`` (Vận hành) -- the owner's weekly upload of
  shopeeanalytics.com lookups in the collection format (public lane, no shop). Audited
  ``keyword_metrics_upload`` with counts only. Its records also land once, raw, in
  ``market_upload_raw`` (ETL-I1, Q222); the ``market_keyword_metrics`` write is unchanged.
  This is the ONE market upload route (D600, v7 ETL-I1), for both kinds; each lands raw
  through :func:`_store_upload_raw`. The second kind is the ShopeeAnalytics market-tool CSV
  ("Nghiên cứu thị trường" → "Xuất CSV", decoded by the page): ``{"csv", "file_name",
  "keyword", "collected_on"}``, the date and keyword from the form with the file name as the
  fallback (no date anywhere answers 422 ``collected_on_missing``; a wrong header 422
  ``invalid_market_csv`` naming the columns). Audited ``market_csv_upload`` with counts only.
  The path keeps its name because the Ops page (apps/demo) calls it; a rename waits for it.

A shop that is not on Shopee answers 409 ``not_a_shopee_shop``. The service is
``services/shop_keywords``.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.api.capability_gate import require_ops_capability
from juli_backend.api.routes.ops import MaskedRoute, OpsContext, operator
from juli_backend.database import get_session
from juli_backend.database.tenant_context import with_shop_scope
from juli_backend.domains.market_forecast.api import ops_shopee_keywords as keywords_board
from juli_backend.features.market.models.market import (
    RAW_SOURCE_KEYWORDS,
    RAW_SOURCE_MARKET_TOOL,
)
from juli_backend.features.market.services import raw_intake
from juli_backend.features.market.services.market_tool import csv_export
from juli_backend.services import shop_keywords
from juli_backend.services.ops import audit
from juli_backend.services.privacy import payload_allowlist
from juli_backend.services.shop_keywords import llm_seeds
from juli_backend.services.shopee_builder import llm

router = APIRouter(prefix="/ops", tags=["ops"], route_class=MaskedRoute)

_gate = require_ops_capability("read_ads")

PLATFORM = "shopee"
ACTION_SEEDS_GENERATE = "keyword_seeds_generate"
ACTION_SEED_TOGGLE = "keyword_seed_toggle"
ACTION_METRICS_UPLOAD = "keyword_metrics_upload"
ACTION_MARKET_CSV_UPLOAD = "market_csv_upload"
#: The export is ~45 KB at its 200-row cap; this only bounds a wrong file.
MAX_CSV_CHARS = 2_000_000


class GenerateWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    brand: str | None = Field(default=None, max_length=shop_keywords.MAX_BRAND)


class SeedWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class MetricsUpload(BaseModel):
    """The collection file's lines, decoded by the page; each is checked by the format."""

    model_config = ConfigDict(extra="forbid")
    records: list[dict[str, Any]] = Field(min_length=1, max_length=500)


class MarketCsvUpload(BaseModel):
    """The market-tool export as text (decoded by the page) and the upload form's fields."""

    model_config = ConfigDict(extra="forbid")
    csv: str = Field(min_length=1, max_length=MAX_CSV_CHARS)
    file_name: str | None = Field(default=None, max_length=255)
    keyword: str | None = Field(default=None, max_length=200)
    collected_on: date | None = None


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


router.get("/shops/{shop_id}/shopee/keywords")(keywords_board.ops_shopee_keywords)


@router.post("/shops/{shop_id}/shopee/keywords/seeds/generate")
async def ops_generate_keyword_seeds(
    shop_id: uuid.UUID,
    body: GenerateWrite | None = None,
    ctx: OpsContext = Depends(operator),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate),
) -> dict[str, Any]:
    brand = ((body.brand or "").strip() or None) if body else None
    async with with_shop_scope(session, shop_id):
        titles = await shop_keywords.seeds.shop_titles(session, shop_id, PLATFORM)
    digest = llm_seeds.titles_hash(titles, brand)
    if await _already_refined(session, shop_id, digest):
        return {"skipped": "titles_unchanged", "titles": len(titles), "titles_hash": digest}
    async with with_shop_scope(session, shop_id):
        client: llm.LLMClient | None = None
        reason: str | None = None
        try:
            client = await llm.gated_client(session, shop_id)
        except llm.LLMUnavailable as exc:
            reason = exc.reason
        result = await shop_keywords.generate(
            session,
            shop_id,
            PLATFORM,
            brand=brand,
            staff_id=ctx.staff.id,
            now=_now(),
            client=client,
            llm_reason=reason,
        )
    after = {
        "titles": result.titles,
        "candidates": result.candidates,
        "created": result.created,
        "updated": result.updated,
        "brand_given": brand is not None,
        "titles_hash": result.titles_hash,
        "llm_used": result.llm_used,
        "llm_reason": result.llm_reason,
        "near": len(result.near),
    }
    await audit.record(
        session, ctx.staff.actor, ACTION_SEEDS_GENERATE, shop_id=shop_id, after=after
    )
    await session.commit()
    return {**after, "near_keywords": list(result.near)}


async def _already_refined(session: AsyncSession, shop_id: uuid.UUID, digest: str) -> bool:
    """The last generation used the model on these very titles: nothing to ask again."""
    entries = await audit.list_entries(session, shop_id=shop_id, limit=50)
    for entry in entries:
        if entry.action == ACTION_SEEDS_GENERATE and isinstance(entry.after, dict):
            return bool(entry.after.get("llm_used")) and entry.after.get("titles_hash") == digest
    return False


@router.put("/shops/{shop_id}/shopee/keywords/seeds/{seed_id}")
async def ops_set_keyword_seed(
    shop_id: uuid.UUID,
    seed_id: uuid.UUID,
    body: SeedWrite,
    ctx: OpsContext = Depends(operator),
    session: AsyncSession = Depends(get_session),
    _shop_name: str = Depends(_gate),
) -> dict[str, Any]:
    try:
        async with with_shop_scope(session, shop_id):
            seed = await shop_keywords.set_enabled(
                session, shop_id, seed_id, body.enabled, now=_now()
            )
            after = shop_keywords.seed_json(seed)
    except shop_keywords.SeedNotFound:
        await session.rollback()
        raise HTTPException(status_code=404, detail={"code": "keyword_seed_not_found"}) from None
    await audit.record(
        session,
        ctx.staff.actor,
        ACTION_SEED_TOGGLE,
        shop_id=shop_id,
        after={"keyword": after["keyword"], "enabled": after["enabled"]},
    )
    await session.commit()
    return {"seed": after}


@router.post("/market/keyword-metrics")
async def ops_upload_keyword_metrics(
    body: MetricsUpload | MarketCsvUpload,
    ctx: OpsContext = Depends(operator),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The one market upload (D600): the keyword collection or the market-tool CSV."""
    if isinstance(body, MarketCsvUpload):
        return await _upload_market_tool_csv(body, ctx, session)
    return await _upload_keyword_collection(body, ctx, session)


async def _upload_keyword_collection(
    body: MetricsUpload, ctx: OpsContext, session: AsyncSession
) -> dict[str, Any]:
    try:
        records = shop_keywords.parse_records(body.records)
    except shop_keywords.CollectionError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "invalid_keyword_collection",
                "message": str(exc),
                "errors": exc.errors[:20],
            },
        ) from None
    now = _now()
    result = await shop_keywords.store_records(session, records, now=now)
    raw = await _store_upload_raw(
        session,
        ctx,
        source=RAW_SOURCE_KEYWORDS,
        endpoint=payload_allowlist.MARKET_KEYWORD_COLLECTION,
        collected_on=min(r.collected_on for r in records),
        keyword=None,
        file_name=None,
        file_sha256=raw_intake.content_sha256(
            json.dumps(body.records, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        ),
        rows=body.records,
        now=now,
    )
    after = {
        "records": result.records,
        "rows_written": result.rows_written,
        "rows_kept": result.rows_kept,
        "by_status": result.by_status,
        "collected_on": result.collected_on,
        "raw_upload_id": str(raw.id),
        "raw_duplicate": raw.duplicate,
    }
    await audit.record(session, ctx.staff.actor, ACTION_METRICS_UPLOAD, after=after)
    await session.commit()
    return after


async def _upload_market_tool_csv(
    body: MarketCsvUpload, ctx: OpsContext, session: AsyncSession
) -> dict[str, Any]:
    try:
        meta = csv_export.resolve_meta(
            body.file_name, keyword=body.keyword, collected_on=body.collected_on
        )
    except csv_export.MissingCollectedOn as exc:
        raise HTTPException(
            status_code=422, detail={"code": "collected_on_missing", "message": str(exc)}
        ) from None
    try:
        rows = csv_export.parse_csv(body.csv)
    except csv_export.MarketCsvError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "invalid_market_csv",
                "message": str(exc),
                "missing": exc.missing,
                "unexpected": exc.unexpected,
                "errors": exc.errors[:20],
            },
        ) from None
    raw = await _store_upload_raw(
        session,
        ctx,
        source=RAW_SOURCE_MARKET_TOOL,
        endpoint=payload_allowlist.MARKET_TOOL_CSV,
        collected_on=meta.collected_on,
        keyword=meta.keyword,
        file_name=body.file_name,
        file_sha256=raw_intake.content_sha256(body.csv),
        rows=rows,
        now=_now(),
    )
    after = {
        "upload_id": str(raw.id),
        "duplicate": raw.duplicate,
        "rows": raw.rows,
        "collected_on": meta.collected_on.isoformat(),
        "keyword": meta.keyword,
        "blank_cells": csv_export.blank_cells(rows),
    }
    await audit.record(session, ctx.staff.actor, ACTION_MARKET_CSV_UPLOAD, after=after)
    await session.commit()
    return after


async def _store_upload_raw(
    session: AsyncSession,
    ctx: OpsContext,
    *,
    source: str,
    endpoint: str,
    collected_on: date,
    keyword: str | None,
    file_name: str | None,
    file_sha256: str,
    rows: list[dict[str, Any]],
    now: datetime,
) -> raw_intake.RawStored:
    """The one raw intake of every market upload kind (D600): allowlist, then store once.

    The privacy allowlist runs here, in the API layer, because the market module may not
    import ``services.privacy`` (``[forbidden.market_forecast]``)."""
    kept = payload_allowlist.allowlist_payload(payload_allowlist.SHOPEE, endpoint, {"rows": rows})
    return await raw_intake.store_raw(
        session,
        source=source,
        collected_on=collected_on,
        keyword=keyword,
        uploaded_by=ctx.staff.id,
        file_name=file_name,
        file_sha256=file_sha256,
        rows=list(kept.get("rows", [])),
        now=now,
    )
