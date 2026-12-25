"""``shopeeanalytics_market`` (ETL-I4 phase 2, D601, Q236, Q240; ADR-126 "The post contract").

The Juli Connector reads page 1 of ShopeeAnalytics' public market tool for one of the shop's own
keywords, in the seller's browser, and posts the trimmed answer: ONE post per keyword
(``POST /v1/ingest/shopee/shopeeanalytics_market``, body :class:`schemas.SaMarketPost`, not the
gateway's ``IngestBody``). Juli's servers never fetch the site.

An ``ok`` post lands as ONE ``market_upload_raw`` row (source ``shopeeanalytics_market``, origin
``connector``) through ETL-I1's ``raw_intake.store_raw``, the CSV upload's own intake. The row is
keyed by a hash of the folded keyword and the collected day, so the same keyword's same-day read
posted twice (a retry, or a second computer of the shop) is the same row. The table is a shared
public lane, so the same safeguards as ``market_search`` (``market.py``) apply, in this order:

- the shop's ``service`` consent (``consent_required``, 403);
- the shop's market switch (``CONNECTOR_MARKET_SEARCH`` + ``CONNECTOR_MARKET_SHOP_IDS``) and this
  dataset's own switch ``CONNECTOR_SA_MARKET`` (on unless ``0`` / ``false`` / ``no`` / ``off``):
  ``sa_market_disabled`` (403);
- Connector 0.3.48 or newer, judged by the version that read the page (``sa_market_version``,
  403): an older or unnamed sender is refused;
- the keyword must be one of THAT shop's own kept seeds (``market_keyword_unknown``, 422);
- the collected day cannot be after the platform's today (``collected_in_future``, 422).

``blocked`` / ``drift`` / ``error`` posts pass the same guards, store no row and are answered
with their outcome (``stored: false``); one log line records them with metadata only (shop,
outcome, reason, version; never the keyword). The gateway has no non-ok post of its own to copy:
its drift row and its Connector-stop audit both describe the Shopee readers, which an SA wall
never stops (G-NOBLOCK).

Stored rows (G-REAL, the privacy cut): the CSV's keys for the columns both carry (``title``,
``shop``, ``link``, the two ids, ``price``, ``sold_30d``, ``revenue_30d``, ``rating``,
``days_tracked``) and the site's other row fields in snake_case; values are kept as posted, a
null stays null, and on an untracked row (``days_tracked`` 0) the history prices are null.
Nothing here commits.
"""

from __future__ import annotations

import hashlib
import logging
import os
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from juli_backend.ingest.market_raw_model import RAW_ORIGIN_CONNECTOR, RAW_SOURCE_MARKET_TOOL
from juli_backend.services.consent import ConsentRequired, require_consent
from juli_backend.services.ingest import market, min_version
from juli_backend.services.ingest import market_raw as raw_intake
from juli_backend.services.ingest.gateway import IngestRejected, platform_today
from juli_backend.services.ingest.schemas import (
    SA_MARKET_DATASET,
    SaMarketPost,
    SaMarketRow,
)
from juli_backend.services.privacy.payload_allowlist import (
    MARKET_SA_CONNECTOR,
    SHOPEE,
    allowlist_payload,
)

logger = logging.getLogger(__name__)

DATASET = SA_MARKET_DATASET
ENV_FLAG = "CONNECTOR_SA_MARKET"
OUTCOME_OK = "ok"
_OFF = frozenset({"0", "false", "no", "off"})

#: Stored key -> the row model's field (the wire's camelCase is the model's alias).
_STORED_FROM: dict[str, str] = {
    "title": "product_name",
    "shop": "shop_name",
    "link": "product_link",
    "platform_shop_id": "shop_id",
    "platform_item_id": "item_id",
    "price": "price",
    "sold_30d": "sold_30d",
    "revenue_30d": "revenue_30d",
    "rating": "rating",
    "days_tracked": "days_tracked",
    "cat_id": "cat_id",
    "cat_l1": "cat_l1",
    "image_url": "image_url",
    "price_min": "price_min",
    "price_max": "price_max",
    "price_cv": "price_cv",
    "sold_7d": "sold_7d",
    "historical_sold": "historical_sold",
    "revenue_all": "revenue_all",
    "sales": "sales",
    "sales_window": "sales_window",
    "commission_rate": "commission_rate",
    "growth": "growth",
}
STORED_ROW_KEYS: tuple[str, ...] = tuple(_STORED_FROM)
#: On an untracked row the site's 0 for these means "unknown" (ADR-126; the CSV's
#: ``untracked_history_is_null``). The Connector already sends null; applied here again.
_UNTRACKED_NULL = ("price_min", "price_max", "price_cv")


def switched_on() -> bool:
    """``CONNECTOR_SA_MARKET``: on unless set to off (D601 wants the reads automatic)."""
    return os.environ.get(ENV_FLAG, "").strip().lower() not in _OFF


def reads_sa(connector_version: str | None) -> bool:
    """True for a Connector with the SA market reader: 0.3.48 or newer; a missing or malformed
    version counts as older."""
    return min_version.at_least(connector_version, min_version.VERSION_0_3_48)


def enabled(shop_id: uuid.UUID | str | None, connector_version: str | None) -> bool:
    """``sa_enabled`` of the keyword answer: a 0.3.48+ Connector, the shop's market switch on and
    ``CONNECTOR_SA_MARKET`` not off."""
    return reads_sa(connector_version) and market.enabled(shop_id) and switched_on()


def raw_key(keyword: str, collected_on: date) -> str:
    """The raw row's ``file_sha256``: one row per folded keyword and collected day."""
    canonical = f"connector:{DATASET}:{market.fold(keyword)}:{collected_on.isoformat()}"
    return hashlib.sha256(canonical.encode()).hexdigest()


def _stored_row(row: SaMarketRow) -> dict[str, Any]:
    values = row.model_dump()
    out = {key: values[field] for key, field in _STORED_FROM.items()}
    if out["days_tracked"] == 0:
        for key in _UNTRACKED_NULL:
            out[key] = None
    return out


def stored_rows(post: SaMarketPost) -> list[dict[str, Any]]:
    """The ``ok`` post's rows as ``market_upload_raw.rows`` keeps them (allowlisted)."""
    rows = [_stored_row(r) for r in post.data.san_pham] if post.data else []
    return list(allowlist_payload(SHOPEE, MARKET_SA_CONNECTOR, {"rows": rows})["rows"])


@dataclass(frozen=True)
class SaIngestResult:
    outcome: str
    stored: bool
    rows: int
    reason: str | None = None
    raw_id: uuid.UUID | None = None
    duplicate: bool = False

    def to_json(self) -> dict[str, Any]:
        if not self.stored:
            return {"outcome": self.outcome, "reason": self.reason, "stored": False, "rows": 0}
        return {
            "outcome": self.outcome,
            "stored": True,
            "raw_payload_id": str(self.raw_id),
            "duplicate": self.duplicate,
            "rows": self.rows,
        }


async def ingest(
    session: AsyncSession, *, shop_id: uuid.UUID, post: SaMarketPost, now: datetime
) -> SaIngestResult:
    """Check one post and store an ``ok`` one (the caller holds the shop's tenant scope)."""
    try:
        await require_consent(session, shop_id, "service")
    except ConsentRequired:
        raise IngestRejected("consent_required", status=403) from None
    if not (market.enabled(shop_id) and switched_on()):
        raise IngestRejected("sa_market_disabled", status=403)
    if not reads_sa(post.source_version):
        raise IngestRejected("sa_market_version", status=403)
    if market.fold(post.keyword) not in await market.allowed_keywords(session, shop_id):
        raise IngestRejected(
            "market_keyword_unknown",
            [{"loc": ["keyword"], "msg": "keyword is not one of the shop's seeds"}],
        )
    if post.collected_at > platform_today(now):
        raise IngestRejected("collected_in_future")
    if post.outcome != OUTCOME_OK:
        logger.info(
            "sa_market_not_stored",
            extra={
                "shop_id": str(shop_id),
                "outcome": post.outcome,
                "reason": post.reason,
                "source_version": post.source_version,
            },
        )
        return SaIngestResult(outcome=post.outcome, stored=False, rows=0, reason=post.reason)
    rows = stored_rows(post)
    stored = await raw_intake.store_raw(
        session,
        source=RAW_SOURCE_MARKET_TOOL,
        origin=RAW_ORIGIN_CONNECTOR,
        collected_on=post.collected_at,
        keyword=post.keyword,
        uploaded_by=None,
        file_name=None,
        file_sha256=raw_key(post.keyword, post.collected_at),
        rows=rows,
        now=now,
    )
    logger.info(
        "sa_market_accepted",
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
    "STORED_ROW_KEYS",
    "SaIngestResult",
    "enabled",
    "ingest",
    "raw_key",
    "reads_sa",
    "stored_rows",
    "switched_on",
]
