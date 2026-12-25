"""Raw (L0) market intake: one ``market_upload_raw`` row per uploaded file (ETL-I1, D493).

Both Ops uploads land here as received and parsed -- the market-tool CSV and the keyword
collection file -- with the source, the collected day, the keyword, the uploader and the
file hash. The same file again is a no-op that answers the earlier upload's id. Nothing is
computed from the rows here (ETL-I3). The table is Ops-only: every statement runs under
:func:`ops_role`. Nothing here commits.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.core.ops_access import ops_role
from juli_backend.features.market.models.market import (
    RAW_ORIGIN_UPLOAD,
    RAW_ORIGINS,
    RAW_SOURCES,
    MarketUploadRaw,
)
from juli_backend.features.market.repositories.raw_uploads import MarketUploadRawRepo

PLATFORM = "shopee"


@dataclass(frozen=True)
class RawStored:
    id: uuid.UUID
    duplicate: bool
    rows: int


def content_sha256(text: str) -> str:
    """The file's hash, BOM dropped, so the page's decoding does not change it."""
    return hashlib.sha256(text.lstrip("﻿").encode("utf-8")).hexdigest()


async def store_raw(
    session: AsyncSession,
    *,
    source: str,
    collected_on: date,
    keyword: str | None,
    uploaded_by: uuid.UUID | None,
    file_name: str | None,
    file_sha256: str,
    rows: Sequence[dict[str, Any]],
    now: datetime,
    origin: str = RAW_ORIGIN_UPLOAD,
) -> RawStored:
    """Store one market input once (no commit). ``rows`` arrive already allowlisted. An Ops
    upload is ``origin='upload'``; the Connector's ShopeeAnalytics read (ETL-I4, D601) lands
    through this same function with ``origin='connector'`` and a hash of its keyword and day."""
    if source not in RAW_SOURCES:
        raise ValueError(f"unknown raw market source {source!r}")
    if origin not in RAW_ORIGINS:
        raise ValueError(f"unknown raw market origin {origin!r}")
    async with ops_role(session):
        repo = MarketUploadRawRepo(session)
        earlier = await repo.find_by_hash(source, file_sha256)
        if earlier is not None:
            return RawStored(id=earlier.id, duplicate=True, rows=earlier.row_count)
        row = MarketUploadRaw(
            platform=PLATFORM,
            source=source,
            origin=origin,
            collected_on=collected_on,
            keyword=keyword,
            uploaded_by=uploaded_by,
            file_name=file_name,
            file_sha256=file_sha256,
            row_count=len(rows),
            rows=[dict(r) for r in rows],
            created_at=now,
        )
        try:
            async with session.begin_nested():
                await repo.add(row)
        except IntegrityError:
            # A concurrent upload of the same file landed first: answer with its row.
            raced = await repo.find_by_hash(source, file_sha256)
            if raced is None:
                raise
            return RawStored(id=raced.id, duplicate=True, rows=raced.row_count)
        return RawStored(id=row.id, duplicate=False, rows=row.row_count)
