"""``shopeeanalytics_keyword`` (ETL-I4 keyword half, Q249, Q236; ADR-126 "Keyword half").

The Juli Connector opens ShopeeAnalytics' keyword page for one of the shop's own keywords, in the
seller's browser and logged out, reads the page's server-rendered ``#keyword-summary`` card, and
posts it: ONE post per keyword (``POST /v1/ingest/shopee/shopeeanalytics_keyword``, body
:class:`schemas.SaKeywordPost`). Juli's servers never fetch the site. The page's own
``keyword_planner`` answer is empty when logged out: that is "no data", never volume 0, and only
the wall (the "hết 5 lượt" modal or a short planner answer) without a readable card is ``blocked``.

An ``ok`` post lands as ONE ``market_upload_raw`` row (source ``shopeeanalytics_keyword_page``,
its own, Q252; origin ``connector``) through ``raw_intake.store_raw``. A card read behind the
lookup wall (the 5 anonymous lookups spent) is still ``ok`` and is stored with ``walled: true``
(Q253). The row holds one record in the keyword collection's format (``features/market/services/
keywords/collection.py``), so one reader serves both routes: the seed's row carries the monthly
searches, CPC range and difficulty; each related keyword is a row with its volume;
``total_volume`` is the shown keywords' total; the card's other fields (``read_from:
keyword_page``, difficulty word, suggestions, shown count, peak month, the page's "Cập nhật"
date, ``walled``) sit beside them. The row is keyed by a hash of the folded keyword and the
collected day, so a repeat the same day is the same row.

Guards, as ``shopeeanalytics_market`` (in this order): the shop's ``service`` consent; the shop's
market switch and this dataset's own ``CONNECTOR_SA_KEYWORD`` (on unless ``0`` / ``false`` /
``no`` / ``off``; ``sa_keyword_disabled``); Connector 0.3.51 or newer (``sa_keyword_version``);
the keyword must be one of the shop's own kept seeds (``market_keyword_unknown``); the collected
day not after the platform's today. ``blocked`` / ``drift`` / ``error`` store nothing and are
answered with their outcome; one log line keeps metadata only (never the keyword). Nothing here
commits.
"""

from __future__ import annotations

import hashlib
import logging
import os
import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.ingest.market_raw_model import RAW_ORIGIN_CONNECTOR
from juli_backend.services.consent import ConsentRequired, require_consent
from juli_backend.services.ingest import market, min_version
from juli_backend.services.ingest import market_raw as raw_intake
from juli_backend.services.ingest.gateway import IngestRejected, platform_today
from juli_backend.services.ingest.schemas import SA_KEYWORD_DATASET, SaKeywordPost
from juli_backend.services.ingest.shopeeanalytics_market import SaIngestResult
from juli_backend.services.privacy.payload_allowlist import (
    MARKET_SA_KEYWORD_CONNECTOR,
    SHOPEE,
    allowlist_payload,
)

logger = logging.getLogger(__name__)

DATASET = SA_KEYWORD_DATASET
ENV_FLAG = "CONNECTOR_SA_KEYWORD"
OUTCOME_OK = "ok"
#: The record's ``source`` and ``status``, as the keyword collection format has them.
RECORD_SOURCE = "shopeeanalytics"
READ_FROM = "keyword_page"
_OFF = frozenset({"0", "false", "no", "off"})


def switched_on() -> bool:
    """``CONNECTOR_SA_KEYWORD``: on unless set to off (the read is automatic, D601)."""
    return os.environ.get(ENV_FLAG, "").strip().lower() not in _OFF


def reads_keyword_page(connector_version: str | None) -> bool:
    """True for a Connector with the keyword-page reader: 0.3.51 or newer; a missing or malformed
    version counts as older."""
    return min_version.at_least(connector_version, min_version.VERSION_0_3_51)


def enabled(shop_id: uuid.UUID | str | None, connector_version: str | None) -> bool:
    """``sa_keyword_enabled`` of the keyword answer: a 0.3.51+ Connector, the shop's market switch
    on and ``CONNECTOR_SA_KEYWORD`` not off. The SA market switch does not govern it."""
    return reads_keyword_page(connector_version) and market.enabled(shop_id) and switched_on()


def raw_key(keyword: str, collected_on: date) -> str:
    """The raw row's ``file_sha256``: one row per folded keyword and collected day."""
    canonical = f"connector:{DATASET}:{market.fold(keyword)}:{collected_on.isoformat()}"
    return hashlib.sha256(canonical.encode()).hexdigest()


def _row(keyword: str, volume: int, **metrics: Any) -> dict[str, Any]:
    out = {"keyword": keyword, "volume": volume}
    for key in ("cpc_min", "cpc_max", "difficulty", "competition", "opportunity"):
        out[key] = metrics.get(key)
    return out


def stored_record(post: SaKeywordPost) -> dict[str, Any]:
    """The ``ok`` post as ONE keyword-collection record (allowlisted)."""
    data = post.data
    if data is None:
        raise ValueError("only an ok post has a record")
    rows = [
        _row(
            post.keyword,
            data.volume,
            cpc_min=data.cpc_min,
            cpc_max=data.cpc_max,
            difficulty=data.difficulty,
        )
    ]
    rows += [_row(r.keyword, r.volume) for r in data.related]
    record = {
        "source": RECORD_SOURCE,
        "read_from": READ_FROM,
        "collected_on": post.collected_at.isoformat(),
        "seed": post.keyword,
        "status": OUTCOME_OK,
        "total_volume": data.shown_total,
        "difficulty_word": data.difficulty_word,
        "suggestions": data.suggestions,
        "shown_count": data.shown_count,
        "peak_month": data.peak_month,
        "updated_on": data.updated_on.isoformat(),
        "walled": data.walled,
        "rows": rows,
    }
    (kept,) = allowlist_payload(SHOPEE, MARKET_SA_KEYWORD_CONNECTOR, {"rows": [record]})["rows"]
    return dict(kept)


async def ingest(
    session: AsyncSession, *, shop_id: uuid.UUID, post: SaKeywordPost, now: datetime
) -> SaIngestResult:
    """Check one post and store an ``ok`` one (the caller holds the shop's tenant scope)."""
    try:
        await require_consent(session, shop_id, "service")
    except ConsentRequired:
        raise IngestRejected("consent_required", status=403) from None
    if not (market.enabled(shop_id) and switched_on()):
        raise IngestRejected("sa_keyword_disabled", status=403)
    if not reads_keyword_page(post.source_version):
        raise IngestRejected("sa_keyword_version", status=403)
    if market.fold(post.keyword) not in await market.allowed_keywords(session, shop_id):
        raise IngestRejected(
            "market_keyword_unknown",
            [{"loc": ["keyword"], "msg": "keyword is not one of the shop's seeds"}],
        )
    if post.collected_at > platform_today(now):
        raise IngestRejected("collected_in_future")
    if post.outcome != OUTCOME_OK:
        logger.info(
            "sa_keyword_not_stored",
            extra={
                "shop_id": str(shop_id),
                "outcome": post.outcome,
                "reason": post.reason,
                "source_version": post.source_version,
            },
        )
        return SaIngestResult(outcome=post.outcome, stored=False, rows=0, reason=post.reason)
    stored = await raw_intake.store_raw(
        session,
        source=market.SA_KEYWORD_RAW_SOURCE,
        origin=RAW_ORIGIN_CONNECTOR,
        collected_on=post.collected_at,
        keyword=post.keyword,
        uploaded_by=None,
        file_name=None,
        file_sha256=raw_key(post.keyword, post.collected_at),
        rows=[stored_record(post)],
        now=now,
    )
    logger.info(
        "sa_keyword_accepted",
        extra={
            "shop_id": str(shop_id),
            "source_version": post.source_version,
            "rows": stored.rows,
            "duplicate": stored.duplicate,
            "raw_id": str(stored.id),
        },
    )
    return SaIngestResult(
        outcome=OUTCOME_OK,
        stored=True,
        rows=stored.rows,
        raw_id=stored.id,
        duplicate=stored.duplicate,
    )


__all__ = [
    "DATASET",
    "ENV_FLAG",
    "enabled",
    "ingest",
    "raw_key",
    "reads_keyword_page",
    "stored_record",
    "switched_on",
]
