"""``market_upload_raw``: the raw (L0) market inputs' table and its constants (ETL-I1, D601).

Level L0 (w4-r4 GAP-market-upward-imports, D646 / D655). Only the table and its constants live
here, importing nothing but sqlalchemy and ``orm_base`` (as ``models/shopee_connector.py``), so
the model layer can load it without running ``services.ingest``'s package init. The intake
(repository and ``store_raw``) is ``services/ingest/market_raw.py``; ``features.market``
re-exports both under their old names.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import JSON, CheckConstraint, Date, Index, Integer, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from juli_backend.orm_base import Base

#: ``models.ingest.JSONBType``, written here (as ``models/shopee_connector.py`` does) so this L0
#: module imports nothing from L2
_JSONB = JSON().with_variant(JSONB(), "postgresql")

RAW_SOURCE_MARKET_TOOL = "shopeeanalytics_market"
RAW_SOURCE_KEYWORDS = "shopeeanalytics_keywords"
#: The Connector's read of the keyword page's summary card (ETL-I4 keyword half, Q249; its own
#: source, Q252), apart from the Ops keyword collection upload above.
RAW_SOURCE_KEYWORD_PAGE = "shopeeanalytics_keyword_page"
#: The sources ``raw_intake.store_raw`` accepts. ``source`` itself is open text in the table.
RAW_SOURCES: tuple[str, ...] = (
    RAW_SOURCE_MARKET_TOOL,
    RAW_SOURCE_KEYWORDS,
    RAW_SOURCE_KEYWORD_PAGE,
)
RAW_ORIGIN_UPLOAD = "upload"
RAW_ORIGIN_CONNECTOR = "connector"
RAW_ORIGINS: tuple[str, ...] = (RAW_ORIGIN_UPLOAD, RAW_ORIGIN_CONNECTOR)


class MarketUploadRaw(Base):
    """One market input as received and parsed (public lane, Ops-only, ETL-I1, D601).

    An Ops upload (``origin='upload'``) today; the Connector's ShopeeAnalytics reads later
    (``origin='connector'``, D601). ``source`` is open text.

    ``rows`` holds every parsed row; a cell the file lacks is ``null``, never 0 (ADR-119).
    The same file again (same ``source`` and ``file_sha256``) is the same row.
    """

    __tablename__ = "market_upload_raw"
    __table_args__ = (
        UniqueConstraint("source", "file_sha256", name="uq_market_upload_raw_file"),
        CheckConstraint("platform IN ('tiktok', 'shopee')", name="ck_market_upload_raw_platform"),
        CheckConstraint(
            "origin IS NULL OR origin IN ('upload', 'connector')",
            name="ck_market_upload_raw_origin",
        ),
        CheckConstraint("row_count >= 0", name="ck_market_upload_raw_row_count"),
        Index("ix_market_upload_raw_keyword", "keyword", "collected_on"),
        {
            "comment": "grain: one uploaded market file (source x file hash); raw L0, public "
            "lane, Ops-only; blank cells are null, never 0"
        },
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    platform: Mapped[str] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(32))
    #: ``upload`` (Ops file upload) or ``connector`` (D601); NULL only for a writer that
    #: predates the column's use.
    origin: Mapped[str | None] = mapped_column(String(16), nullable=True)
    collected_on: Mapped[date] = mapped_column(Date)
    keyword: Mapped[str | None] = mapped_column(String(200), nullable=True)
    #: The Ops staff member who uploaded (a plain staff uuid, as 111's ``created_by``).
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    file_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    file_sha256: Mapped[str] = mapped_column(String(64))
    row_count: Mapped[int] = mapped_column(Integer)
    rows: Mapped[list[dict[str, Any]]] = mapped_column(_JSONB, default=list)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
