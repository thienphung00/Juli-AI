"""Seller Centre advisor tables (SCA-B1, spec G-1221-sc-advisor v1 §6.4, migration 165).

Shopee Seller Centre's Quân Sư Bán Hàng, read by the Connector (0.3.52+, D654) and posted as the
``sc_top_keywords`` / ``sc_competing_products`` datasets. One writer for all five tables:
``repositories/sc_advisor.py`` (called by ``services/ingest/sc_advisor.py`` and the sample shop).

- ``sc_keyword_snapshots`` (tenant-direct): one keyword of a Top Từ Khóa read per shop, L1
  category and read week (the ISO week of ``read_on``, Asia/Ho_Chi_Minh; ``read_week`` is its
  Monday). A same-week re-read updates the row. ``search_cnt`` / ``score`` as read, NULL if absent.
- ``sc_competitor_products`` (public lane, Ops-only, no ``shop_id``): one competitor listing,
  written once and rewritten only when ``detail_hash`` (title + image hash) changes (D565).
- ``sc_competitor_matches`` (tenant-direct): which competitor Shopee matched to an own product
  in a read week; at most 5 per own product per week (a same-week re-read replaces the set).
- ``sc_competitor_facts`` (public lane, Ops-only): a competitor listing's price (micro-units as
  read) and units sold (as read) on one read day; the first read of the day is kept.
- ``sc_read_log`` (tenant-direct, append-only): one row per read: ok / empty / drift /
  not_logged_in / refused, Shopee's ``code`` as read, rows stored. The due list reads it.

``read_on`` is the only date Juli claims (G-REAL); Shopee states no window.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from juli_backend.orm_base import Base

#: JSON on SQLite, JSONB on Postgres (as ``models/shopee_connector.py``)
JSONBType = JSON().with_variant(JSONB(), "postgresql")

#: The two advisor datasets (``sc_read_log.dataset``).
SC_DATASETS = ("sc_top_keywords", "sc_competing_products")
#: ``sc_read_log.outcome`` (spec §6.4).
SC_OUTCOMES = ("ok", "empty", "drift", "not_logged_in", "refused")


class ScKeywordSnapshot(Base):
    __tablename__ = "sc_keyword_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "shop_id", "l1_cat_id", "keyword", "read_week", name="uq_sc_keyword_snapshots_week"
        ),
        CheckConstraint(
            "score IS NULL OR score BETWEEN 0 AND 100", name="ck_sc_keyword_snapshots_score"
        ),
        CheckConstraint(
            "search_cnt IS NULL OR search_cnt >= 0", name="ck_sc_keyword_snapshots_search_cnt"
        ),
        Index("ix_sc_keyword_snapshots_read", "shop_id", "read_on"),
        {
            "comment": "grain: one shop x L1 category x keyword x read week (VN ISO"
            " week); search_cnt and"
            " score as read, null if absent"
        },
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"))
    l1_cat_id: Mapped[str] = mapped_column(String(32))
    l1_cat_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    rank: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    keyword: Mapped[str] = mapped_column(String(200))
    search_cnt: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    score: Mapped[Decimal | None] = mapped_column(Numeric(7, 4), nullable=True)
    read_on: Mapped[date] = mapped_column(Date)
    read_week: Mapped[date] = mapped_column(Date)
    collected_at: Mapped[datetime] = mapped_column()
    raw_extra: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    source_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ScCompetitorProduct(Base):
    __tablename__ = "sc_competitor_products"
    __table_args__ = (
        UniqueConstraint(
            "competitor_shop_id", "competitor_item_id", name="uq_sc_competitor_products_item"
        ),
        {
            "comment": "grain: one competitor listing; public lane, Ops-only; rewritten only on a"
            " detail_hash change"
        },
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    competitor_shop_id: Mapped[str] = mapped_column(String(32))
    competitor_item_id: Mapped[str] = mapped_column(String(32))
    title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    image_hash: Mapped[str | None] = mapped_column(String(100), nullable=True)
    first_seen_on: Mapped[date] = mapped_column(Date)
    last_changed_on: Mapped[date] = mapped_column(Date)
    detail_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ScCompetitorMatch(Base):
    __tablename__ = "sc_competitor_matches"
    __table_args__ = (
        UniqueConstraint(
            "shop_id",
            "own_item_id",
            "read_week",
            "competitor_shop_id",
            "competitor_item_id",
            name="uq_sc_competitor_matches_week",
        ),
        CheckConstraint("rank BETWEEN 1 AND 5", name="ck_sc_competitor_matches_rank"),
        Index("ix_sc_competitor_matches_own", "shop_id", "own_item_id", "collected_on"),
        {
            "comment": "grain: one shop x own item x read week x competitor"
            " listing; at most 5 per own"
            " item and week"
        },
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"))
    own_item_id: Mapped[str] = mapped_column(String(32))
    competitor_shop_id: Mapped[str] = mapped_column(String(32))
    competitor_item_id: Mapped[str] = mapped_column(String(32))
    rank: Mapped[int] = mapped_column(SmallInteger)
    collected_on: Mapped[date] = mapped_column(Date)
    read_week: Mapped[date] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ScCompetitorFact(Base):
    __tablename__ = "sc_competitor_facts"
    __table_args__ = (
        UniqueConstraint(
            "competitor_shop_id",
            "competitor_item_id",
            "collected_on",
            name="uq_sc_competitor_facts_day",
        ),
        CheckConstraint(
            "(price IS NULL OR price >= 0) AND (price_min IS NULL OR price_min >= 0) "
            "AND (price_max IS NULL OR price_max >= 0) AND (units_sold IS NULL OR units_sold >= 0)",
            name="ck_sc_competitor_facts_values",
        ),
        {
            "comment": "grain: one competitor listing x read day; micro-unit prices"
            " and units sold as"
            " read; public lane, Ops-only"
        },
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    competitor_shop_id: Mapped[str] = mapped_column(String(32))
    competitor_item_id: Mapped[str] = mapped_column(String(32))
    collected_on: Mapped[date] = mapped_column(Date)
    price: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    price_min: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    price_max: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    units_sold: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ScReadLog(Base):
    __tablename__ = "sc_read_log"
    __table_args__ = (
        CheckConstraint(
            "dataset IN ('sc_top_keywords', 'sc_competing_products')",
            name="ck_sc_read_log_dataset",
        ),
        CheckConstraint(
            "outcome IN ('ok', 'empty', 'drift', 'not_logged_in', 'refused')",
            name="ck_sc_read_log_outcome",
        ),
        CheckConstraint("n_rows >= 0", name="ck_sc_read_log_n_rows"),
        Index("ix_sc_read_log_due", "shop_id", "dataset", "own_item_id", "read_at"),
        {"comment": "grain: one advisor read; outcome and Shopee code as read; append-only"},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    shop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shops.id"))
    dataset: Mapped[str] = mapped_column(String(32))
    own_item_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    read_at: Mapped[datetime] = mapped_column()
    outcome: Mapped[str] = mapped_column(String(16))
    code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    n_rows: Mapped[int] = mapped_column(Integer, default=0)
    source_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


__all__ = [
    "SC_DATASETS",
    "SC_OUTCOMES",
    "ScCompetitorFact",
    "ScCompetitorMatch",
    "ScCompetitorProduct",
    "ScKeywordSnapshot",
    "ScReadLog",
]
